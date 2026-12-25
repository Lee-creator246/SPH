"""一条龙控制器测试：启动互斥、Env 提取、心跳、异常恢复、F8 与关闭。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from dragon import paths, runlog
from dragon.catalog import STEPS, defaults
from dragon.cli import Options
from dragon.contracts import Env, QueueConfig, QueueItem, QueueOutcome, Status, StepResult
from dragon.fake import FakeToolbox
from dragon.window import F8, Hotkeys, MainWindow


def make_cfg(*, close_game=False, enabled=('launch', 'training', 'estate')):
    enabled_set = set(enabled)
    items = [QueueItem(s.id, s.id in enabled_set or s.locked, defaults(s.id)) for s in STEPS]
    return QueueConfig(items=items, close_game=close_game)


class GateRunner:
    """可控暂停的步骤，用于稳定测试运行中状态、停止与关闭。"""

    def __init__(self, result=None, ignore_stop=False):
        self.started = threading.Event()
        self.release = threading.Event()
        self.result = result or StepResult(Status.OK, '完成')
        self.ignore_stop = ignore_stop
        self.aborted = False

    def run(self, ctx, params):
        self.started.set()
        ctx.note('阻塞等待中')
        if self.ignore_stop:
            self.release.wait(10)
            return self.result
        while not self.release.is_set():
            if ctx.wait(0.02):
                return StepResult(Status.STOPPED, '已停止')
        return self.result

    def abort(self):
        self.aborted = True


class ControllerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, 'CONFIG', self.root / 'cfg'))
        self.enterContext(patch.object(paths, 'STATE', self.root / 'state'))
        self.enterContext(patch.object(paths, 'LOGS', self.root / 'logs'))
        self.enterContext(patch('dragon.controller.Controller.AUTOSTART_DELAY_MS', 10))

        self.p = p = MainWindow()
        p.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.throw_away, p)
        p.show()
        p.keys.stop()
        self.qt.processEvents()

    def throw_away(self, p):
        """关掉还不够：留着的窗口会让后面每次换主题都变慢，测试越跑越久。"""
        p.close()
        p.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait_until(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.qt.processEvents()
        return predicate()

    def read_log_lines(self):
        files = sorted((self.root / 'logs').glob('*.log'))
        self.assertEqual(len(files), 1, '应当生成一个日志文件')
        return files[0].read_text(encoding='utf-8').splitlines()

    def test_constructor_is_lightweight_and_creates_no_files(self):
        self.assertFalse(self.p.dragon.active)
        self.assertFalse((self.root / 'cfg').exists())
        self.assertFalse((self.root / 'state').exists())
        self.assertFalse((self.root / 'logs').exists())
        self.assertFalse(self.p.dragon._heartbeat.isActive())

    def test_build_env_reads_the_settings(self):
        p = self.p
        p.set_pref('launcher', r'C:\Game\Launcher.exe')
        p.set_pref('guard', False)
        p.set_pref('monthly', False)
        self.assertEqual(p.dragon.build_env(make_cfg()),
                         Env(launcher_path=r'C:\Game\Launcher.exe', guard=False, dodge=True, monthly_prompt=False))

    def test_rejects_start_when_already_running(self):
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box

        # 启动后再次启动被拒绝
        self.assertEqual(p.dragon.start(make_cfg(), Options()), '')
        self.assertTrue(gate.started.wait(2))
        self.assertTrue(p.dragon.active)
        self.assertTrue(p.dragon.start(make_cfg(), Options()))

        gate.release.set()
        self.assertTrue(self.wait_until(lambda: not p.dragon.active))

    def test_state_follows_start_and_end(self):
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box
        self.assertEqual((p.state.text(), p.sidebar.power.isHidden()), ('空闲', True))
        self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options()), '')
        self.assertTrue(gate.started.wait(2))
        self.assertEqual((p.state.text(), p.sidebar.power.toolTip()), ('正在运行', '停止 F8'))
        gate.release.set()
        self.assertTrue(self.wait_until(lambda: not p.dragon.active))
        self.assertEqual((p.state.text(), p.sidebar.power.isHidden()), ('空闲', True))
        self.assertIn('[SP_DONE]', self.read_log_lines()[-1])

    def test_failed_and_stopped_outcomes_write_markers(self):
        p = self.p
        # 失败路径
        box_fail = FakeToolbox(0.0, training=StepResult(Status.FAILED, '体力识别失败'))
        p.dragon.make_toolbox = lambda cfg: box_fail
        self.assertEqual(p.dragon.start(make_cfg(enabled=('launch', 'training')), Options()), '')
        self.assertTrue(self.wait_until(lambda: not p.dragon.active))
        self.assertEqual(p.dragon.outcome.status, Status.FAILED)
        self.assertIn('[SP_FAIL]', self.read_log_lines()[-1])

        # 停止路径
        gate = GateRunner()
        box_stop = FakeToolbox(0.0)
        box_stop.runners['training'] = gate
        p.dragon.make_toolbox = lambda cfg: box_stop
        self.assertEqual(p.dragon.start(make_cfg(enabled=('launch', 'training')), Options()), '')
        self.assertTrue(gate.started.wait(2))
        p.dragon.stop()
        self.assertTrue(self.wait_until(lambda: not p.dragon.active))
        self.assertEqual(p.dragon.outcome.status, Status.STOPPED)
        self.assertIn('[SP_STOP]', self.read_log_lines()[-1])

    def test_f8_stops_once_and_never_starts_anything(self):
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box
        self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options()), '')
        self.assertTrue(gate.started.wait(2))
        with patch.object(Hotkeys, 'down', side_effect=lambda key: key == F8):
            p.keys.look()
            self.assertTrue(self.wait_until(lambda: not p.dragon.active))
            p.keys.look()                   # 还按着
        p.keys.look()
        with patch.object(Hotkeys, 'down', side_effect=lambda key: key == F8):
            p.keys.look()                   # 停下以后再按一次
        self.assertFalse(p.dragon.active or p.helpers.active)
        self.assertEqual(p.dragon.outcome.status, Status.STOPPED)

    def test_engine_exception_recovers_ui_releases_keys_and_reports_reason(self):
        p = self.p
        box = FakeToolbox(0.0)
        p.dragon.make_toolbox = lambda cfg: box
        outcomes = []
        p.dragon.finished.connect(outcomes.append)

        with patch('dragon.engine.Engine.run', side_effect=RuntimeError('意外崩溃')):
            self.assertEqual(p.dragon.start(make_cfg(), Options()), '')
            self.assertTrue(self.wait_until(lambda: not p.dragon.active))
        # 结束信号先通知控制器、再通知这里，电脑忙时两步之间会隔一拍
        self.assertTrue(self.wait_until(lambda: len(outcomes) == 1))

        self.assertGreaterEqual(box.released, 1)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].status, Status.FAILED)
        self.assertIn('意外崩溃', outcomes[0].message)
        self.assertIn('[SP_FAIL]', self.read_log_lines()[-1])

    def test_make_toolbox_failure_leaves_helpers_running(self):
        p = self.p
        p.helpers._run = lambda ctx, params: (ctx.stop.wait(), StepResult(Status.STOPPED, ''))[1]
        p.helpers.start('talk')
        p.dragon.make_toolbox = Mock(side_effect=RuntimeError('任务封装还没完成'))
        self.assertIn('任务封装还没完成', p.dragon.start(make_cfg(), Options()))
        self.assertFalse(p.dragon.active)
        self.assertTrue(p.helpers.active)

    def test_heartbeat_and_watch_only_fire_while_active(self):
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        box.watch = Mock()
        p.dragon.make_toolbox = lambda cfg: box

        # 空闲时 watch 和 beat 不生效
        p.dragon.watch()
        box.watch.assert_not_called()

        beats = []

        class BeatLog(runlog.RunLog):
            def beat(self):
                beats.append('beat')

        with patch.object(runlog, 'RunLog', BeatLog):
            self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options()), '')
            self.assertTrue(gate.started.wait(2))
            self.assertTrue(p.dragon._heartbeat.isActive())
            p.dragon.watch()
            box.watch.assert_called_once()
            p.dragon._beat()
            self.assertEqual(len(beats), 1)

            gate.release.set()
            self.assertTrue(self.wait_until(lambda: not p.dragon.active))

        self.assertFalse(p.dragon._heartbeat.isActive())
        p.dragon.watch()
        box.watch.assert_called_once()
        p.dragon._beat()
        self.assertEqual(len(beats), 1)

    def test_shutdown_stops_running_queue_within_5_seconds(self):
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box

        self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options()), '')
        self.assertTrue(gate.started.wait(2))

        t0 = time.monotonic()
        p.close()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 5.0)
        self.assertFalse(p.dragon.active)
        self.assertGreaterEqual(box.released, 1)
        self.assertIn('[SP_STOP]', self.read_log_lines()[-1])

    def test_shutdown_with_unresponsive_step_does_not_hang(self):
        p = self.p
        gate = GateRunner(ignore_stop=True)
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box
        # 将超时调小以加速测试，验证 join 确实受上限约束
        with patch.object(p.dragon, 'SHUTDOWN_TIMEOUT_S', 0.2):
            self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options()), '')
            self.assertTrue(gate.started.wait(2))
            worker_thread = p.dragon.thread_
            t0 = time.monotonic()
            p.dragon.shutdown()
            elapsed = time.monotonic() - t0
        gate.release.set()
        worker_thread.join(2)
        self.assertLess(elapsed, 1.0)
        self.assertFalse(p.dragon.active)
        self.assertGreaterEqual(box.released, 1)
        self.assertIn('[SP_STOP]', self.read_log_lines()[-1])

    def test_autostart_failure_writes_log_and_exits_without_popup(self):
        p = self.p
        p.dragon.make_toolbox = Mock(side_effect=RuntimeError('缺少启动器'))

        with patch('dragon.controller.QApplication.exit') as qt_exit, \
             patch('PySide6.QtWidgets.QMessageBox.information') as msg_info, \
             patch('PySide6.QtWidgets.QMessageBox.warning') as msg_warn, \
             patch('PySide6.QtWidgets.QMessageBox.critical') as msg_crit:
            p.dragon.autostart(Options(run=True, exit_after=True))
            self.assertTrue(self.wait_until(lambda: qt_exit.called, timeout=2.0))

        qt_exit.assert_called_once_with(1)
        msg_info.assert_not_called()
        msg_warn.assert_not_called()
        msg_crit.assert_not_called()
        lines = self.read_log_lines()
        self.assertIn('[SP_FAIL]', lines[-1])
        self.assertIn('缺少启动器', lines[-1])

    def test_manual_stop_keeps_the_window_open_even_in_unattended_mode(self):
        # 2026-12-17 用户：点停止后整个助手直接退出了，应该留着，方便接着做
        p = self.p
        gate = GateRunner()
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        p.dragon.make_toolbox = lambda cfg: box
        with patch('dragon.controller.QApplication.exit') as qt_exit, patch.object(p, 'close') as close:
            self.assertEqual(p.dragon.start(make_cfg(enabled=('launch',)), Options(exit_after=True)), '')
            self.assertTrue(gate.started.wait(2))
            p.dragon.stop()
            self.assertTrue(self.wait_until(lambda: not p.dragon.active, timeout=3.0))
        qt_exit.assert_not_called()
        close.assert_not_called()
        self.assertIn('[SP_STOP]', self.read_log_lines()[-1])

    def test_r13_order_release_close_game_log_marker_then_exit(self):
        p = self.p
        order = []

        class TracingBox(FakeToolbox):
            def release(self):
                order.append('release')
                super().release()

        box = TracingBox(0.0)
        orig_close = box.world.close_game

        def traced_close(ctx):
            order.append('close_game')
            return orig_close(ctx)

        box.world.close_game = traced_close
        p.dragon.make_toolbox = lambda cfg: box

        class TracingLog(runlog.RunLog):
            def finish(self, outcome):
                order.append('log_finish')
                super().finish(outcome)

        with patch.object(runlog, 'RunLog', TracingLog), \
             patch('dragon.controller.QApplication.exit', side_effect=lambda code: order.append(f'exit:{code}')):
            self.assertEqual(
                p.dragon.start(make_cfg(close_game=False, enabled=('launch',)), Options(exit_after=True, close_game=True)),
                '',
            )
            self.assertTrue(self.wait_until(lambda: any(x.startswith('exit:') for x in order), timeout=3.0))

        self.assertEqual(order, ['release', 'close_game', 'log_finish', 'exit:0'])
        self.assertIn('[SP_DONE]', self.read_log_lines()[-1])


if __name__ == '__main__':
    unittest.main()
