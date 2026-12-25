"""一条龙运行控制器：负责启停、心跳日志与线程交接。"""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from .contracts import Event
from .pause import PAUSE
from .paths import ROOT

CONTROL = ROOT / 'runtime' / 'control.txt'
DEBUG = os.environ.get('DRAGON_DEBUG') == '1'       # 只有调试启动器会设


class Controller(QObject):
    event = Signal(object)
    finished = Signal(object)
    pause_key = Signal()    # 运行中按了 F10
    _started = Signal(object, object)
    _start_failed = Signal(str)

    HEARTBEAT_MS = 60_000
    AUTOSTART_DELAY_MS = 1500
    SHUTDOWN_TIMEOUT_S = 5.0

    def __init__(self, panel, make_toolbox=None):
        super().__init__(panel)
        self.panel = panel
        self.make_toolbox = make_toolbox or self.default_toolbox
        self.thread_ = None
        self.engine = None
        self.box = None
        self.cfg = None
        self.options = None
        self.log = None
        self.outcome = None
        self._stop_requested = False
        self._shutting_down = False
        self.on_shutdown = []   # 主窗口关闭时要一起收掉的东西（游戏画面上的进度）
        self._last_outcome = None

        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(self.HEARTBEAT_MS)
        self._heartbeat.timeout.connect(self._beat)

        self._autostart_timer = QTimer(self)
        self._autostart_timer.setSingleShot(True)
        self._pending_options = None
        self._autostart_timer.timeout.connect(self._run_autostart)

        self.finished.connect(self._done)

    @property
    def active(self) -> bool:
        return self.thread_ is not None

    def build_env(self, cfg):
        from .contracts import Env
        prefs = self.panel.prefs
        return Env(launcher_path=prefs.launcher, guard=prefs.guard, dodge=prefs.dodge, monthly_prompt=prefs.monthly)

    def default_toolbox(self, cfg):
        fake_flag = os.environ.get('DRAGON_FAKE', '')
        if fake_flag:
            from .contracts import Status, StepResult
            from .fake import FakeToolbox

            fail_env = os.environ.get('DRAGON_FAKE_FAIL', '')
            if not fail_env and fake_flag.startswith('fail:'):
                fail_env = fake_flag[5:]
            fails = {
                sid.strip(): StepResult(Status.FAILED, '模拟失败：界面未识别，请查看日志')
                for sid in fail_env.split(',')
                if sid.strip()
            }
            return FakeToolbox(1.0, **fails)
        from . import toolbox

        return toolbox.build(self.build_env(cfg))

    def start(self, cfg, options) -> str:
        if self.active:
            return '一条龙正在运行'
        if options is None:
            from .cli import Options
            options = Options()
        self._autostart_timer.stop()
        self._pending_options = None

        from dataclasses import replace
        from . import engine as engine_mod
        from . import paths, runlog, store

        # 命令行覆盖 --close-game/--no-close-game 时不改原 cfg，免得中途编辑顺手写回 dragon.json
        run_cfg = replace(cfg, close_game=options.close_game) if options.close_game is not None else cfg

        try:
            box = self.make_toolbox(run_cfg)
            prepare = getattr(box, 'prepare', None)
            if callable(prepare):
                prepare(run_cfg)
        except Exception as exc:
            return str(exc) or f'初始化任务失败：{type(exc).__name__}'

        # 暂停时，工作线程停住前先松开按住的键
        PAUSE.resume()
        PAUSE.before[:] = [box.release]

        try:
            log = runlog.RunLog(paths.LOGS)
            progress = store.Progress(paths.STATE, run_cfg.reset_hour)
        except Exception as exc:
            return str(exc) or f'初始化日志或进度失败：{type(exc).__name__}'

        self.panel.helpers.shutdown()       # 帮手和一条龙不能同时动鼠标

        self.cfg = run_cfg
        self.box = box
        self.options = options
        self.log = log
        self.outcome = None
        self._last_outcome = None
        self._stop_requested = False
        self._shutting_down = False

        def emit(e):
            # 窗口关闭或日志已封口后，滞留的后台线程不能再在结尾标记后追加日志
            if self._shutting_down or self.log is not log:
                return
            try:
                log(e)
            except Exception:
                pass
            self.event.emit(e)

        eng = engine_mod.Engine(box, progress, emit)
        self.engine = eng
        self.thread_ = threading.Thread(
            target=self._run,
            args=(eng, box, run_cfg, options),
            name='dragon',
            daemon=True,
        )
        self._heartbeat.start()
        self._started.emit(cfg, options)
        self.panel.refresh()
        self.thread_.start()
        return ''

    def _run(self, eng, box, cfg, options):
        from .contracts import QueueOutcome, Status

        try:
            outcome = eng.run(cfg, only=options.only, force=options.force)
        except Exception as exc:
            try:
                box.release()
            except Exception:
                pass
            detail = f'{type(exc).__name__}: {exc}' if str(exc) else type(exc).__name__
            outcome = QueueOutcome(Status.FAILED, f'编排运行出错：{detail}')
        self._last_outcome = outcome
        self.finished.emit(outcome)

    def autostart(self, options):
        self._pending_options = options
        self._autostart_timer.start(self.AUTOSTART_DELAY_MS)

    def _run_autostart(self):
        options, self._pending_options = self._pending_options, None
        if self._shutting_down or options is None or self.active:
            return
        from . import paths, refuse, store
        from .contracts import QueueOutcome, Status

        why = getattr(options, 'error', '') or ''
        if not why:
            try:
                cfg = store.load_config(paths.CONFIG)
            except Exception as exc:
                why = f'读取设置失败：{exc}'
            else:
                why = self.start(cfg, options)
        if why:
            code = refuse(why)
            self.outcome = QueueOutcome(Status.FAILED, why)
            self._start_failed.emit(why)
            if options.exit_after:
                self.panel.close()
                QApplication.exit(code)

    def stop(self):
        self._stop_requested = True
        eng = self.engine
        if eng is not None:
            eng.stop()
        # 暂停中被叫停：放行停住的工作线程，让它看到停止标记后安全退出
        PAUSE.resume()

    @property
    def paused(self) -> bool:
        return self.thread_ is not None and PAUSE.paused

    def remote(self):
        """实机调试用：放一个写着 pause / resume 的文件，效果和按 F10 一样。"""
        if self.thread_ is None or not DEBUG:
            return
        try:
            want = CONTROL.read_text(encoding='utf-8').strip()
            CONTROL.unlink()
        except OSError:
            return
        if want in ('pause', 'resume') and self.paused != (want == 'pause'):
            self._tell('调试 · 已暂停' if want == 'pause' else '调试 · 继续运行')
            self.pause_key.emit()

    def _record(self, text):
        """只写进日志文件：事后好知道是什么时候暂停、什么时候继续的。"""
        if self.log is not None:
            self.log(Event('note', '', text))

    def _tell(self, text):
        """界面和日志文件都写一行。"""
        note = Event('note', '', text)
        if self.log is not None:
            self.log(note)
        self.event.emit(note)

    def pause(self) -> bool:
        """暂停：脚本在下一次截图时停住，停住前松开按住的键；点「继续」从原处接着做。"""
        if self.thread_ is None:
            return False
        PAUSE.pause()
        self._record('已暂停')
        self.panel.refresh()
        return True

    def resume(self) -> bool:
        if not PAUSE.paused:
            return False
        PAUSE.resume()
        self._record('继续运行')
        self.panel.refresh()
        self._front_game()
        return True

    @staticmethod
    def _front_game():
        """点「继续」时一条龙面板在最前面，顺手把游戏切回最前面（前台运行要求游戏在最前）。"""
        try:
            from sph import window
            if hwnd := window.find_game():
                window.bring_front(hwnd)
        except Exception:
            pass

    def watch(self):
        # 每 28ms 被界面定时器调用，保持最轻开销
        box = self.box
        if self.thread_ is not None and box is not None:
            box.watch()

    def _beat(self):
        log = self.log
        if self.thread_ is None or log is None:
            return
        beat = getattr(log, 'beat', None)
        if callable(beat):
            try:
                beat()
            except Exception:
                pass

    def _finish_log(self, outcome):
        log, self.log = self.log, None
        if log is not None:
            try:
                log.finish(outcome)
            except Exception:
                pass

    def _done(self, outcome):
        if self._shutting_down:
            self._finish_log(outcome)
            return

        from .contracts import Status

        self._heartbeat.stop()
        options = self.options
        manual = self._stop_requested or outcome.status == Status.STOPPED
        PAUSE.before.clear()
        PAUSE.resume()

        self.thread_ = None
        self.engine = None
        self.box = None
        self.cfg = None
        self.outcome = outcome

        # R13：先写结尾标记，再恢复界面，最后在需要时退出
        self._finish_log(outcome)
        self.panel.refresh()

        # 用户手动停止（F8 或「停止任务」）时不自动关闭窗口，可以点「开始一条龙」接着做没做完的。
        # AUTO-MAS 看到结尾标记会自己结束程序，不受影响。
        exit_after = bool(options and options.exit_after) and not manual
        if not exit_after and not manual:
            self.panel.nudge()              # 做完了，任务栏上闪一下
        if exit_after:
            self.panel.close()
            QApplication.exit(outcome.exit_code)

    def shutdown(self):
        self._shutting_down = True
        for close in tuple(self.on_shutdown):
            try:
                close()
            except Exception:
                pass
        self._autostart_timer.stop()
        self._heartbeat.stop()

        t = self.thread_
        box = self.box
        PAUSE.before.clear()
        PAUSE.resume()
        if t is not None:
            self.stop()
            t.join(self.SHUTDOWN_TIMEOUT_S)
            if box is not None:
                try:
                    box.release()
                except Exception:
                    pass
            from .contracts import QueueOutcome, Status

            outcome = self._last_outcome or QueueOutcome(Status.STOPPED, '窗口关闭，已停止')
            self.thread_ = None
            self.engine = None
            self.box = None
            self.cfg = None
            self.outcome = outcome
            self._finish_log(outcome)
            self.panel.refresh()
