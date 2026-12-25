"""一条龙编排引擎。按 R1～R13、R18 同步执行步骤。不能导入 PySide6。"""
from __future__ import annotations

import threading
from typing import Any, Callable, Iterable, Mapping

from .catalog import BY_ID, StepSpec
from .cli import UNKNOWN_TASK_PREFIX
from .contracts import Event, QueueConfig, QueueItem, QueueOutcome, RunContext, Status, StepResult, StepRunner, Toolbox
from .pause import PAUSE


def _pause_total() -> float:
    return PAUSE.total()


def _paused() -> bool:
    return PAUSE.paused


class Engine:
    """单线程顺序执行队列，支持超时恢复、用户停止、动态改队列与每日进度跳过。"""

    def __init__(
        self,
        toolbox: Toolbox,
        progress: Any,
        emit: Callable[[Event], None] | None,
        *,
        timeout_scale: float = 60.0,
    ):
        self.box = toolbox
        self.progress = progress
        self.emit = emit
        self._timeout_scale = timeout_scale
        self._lock = threading.Lock()
        self._ctx: RunContext | None = None
        self._now: StepRunner | None = None
        self._user_stopped = False
        self._step_timed_out = False
        self._step_token = 0
        self._timer: threading.Timer | None = None

    def stop(self) -> None:
        """从任意线程叫停整条队列。"""
        with self._lock:
            self._user_stopped = True
            ctx = self._ctx
            runner = self._now
            if ctx is not None:
                ctx.reason = 'user'
                ctx.stop.set()
        if runner is not None:
            try:
                runner.abort()
            except Exception:
                pass

    def _is_user_stopped(self) -> bool:
        with self._lock:
            return self._user_stopped

    def _emit(self, event: Event) -> None:
        if self.emit is None:
            return
        try:
            self.emit(event)
        except Exception:
            pass

    def _release_safe(self) -> None:
        try:
            self.box.release()
        except Exception:
            pass

    def _on_timeout(self, token: int, paused_at: float | None = None, granted: float = 0.0) -> None:
        # 面板上暂停的时间不算在限时里：到点时如果这一步中间暂停过，就顺延同样长的时间
        if paused_at is not None:
            owed = _pause_total() - paused_at - granted
            if _paused() or owed >= 1:
                with self._lock:
                    if self._step_token != token or self._user_stopped:
                        return
                extra = max(owed, 5.0)
                timer = threading.Timer(extra, self._on_timeout, args=(token, paused_at, granted + extra))
                timer.daemon = True
                with self._lock:
                    if self._step_token != token or self._user_stopped:
                        return
                    self._timer = timer
                timer.start()
                return
        runner: StepRunner | None = None
        with self._lock:
            # 令牌不匹配说明该步已结束；用户已经叫停时以用户为准
            if self._step_token != token or self._user_stopped:
                return
            self._step_timed_out = True
            if self._ctx is not None:
                self._ctx.reason = 'timeout'
                self._ctx.stop.set()
            runner = self._now
        if runner is not None:
            try:
                runner.abort()
            except Exception:
                pass

    @staticmethod
    def _left(cfg: QueueConfig, only_set: frozenset[str], done: Mapping[str, StepResult]) -> list[QueueItem]:
        # R18: 每次选下一步都重新读 cfg.items，运行途中替换列表会立即生效
        items = [i for i in list(cfg.items) if i.id in BY_ID and i.id not in done]
        if only_set:
            return [i for i in items if i.id in only_set]
        return [i for i in items if i.enabled]

    def _run_step(
        self,
        ctx: RunContext,
        spec: StepSpec,
        runner: StepRunner,
        params: dict[str, Any],
    ) -> StepResult:
        with self._lock:
            if self._user_stopped:
                return StepResult(Status.STOPPED, '用户已停止')
            self._step_token += 1
            token = self._step_token
            self._step_timed_out = False
            self._now = runner

        timeout_s = max(0.0, spec.timeout_min * self._timeout_scale)
        timer = threading.Timer(timeout_s, self._on_timeout, args=(token, _pause_total()))
        timer.daemon = True
        with self._lock:
            self._timer = timer
        timer.start()
        try:
            res = runner.run(ctx, params)
        except Exception as exc:
            detail = f'{type(exc).__name__}：{exc}' if str(exc) else type(exc).__name__
            res = StepResult(Status.FAILED, f'程序出错：{detail}')
        finally:
            with self._lock:
                active_timer, self._timer = self._timer, None
                # 递增令牌，避免临界时刻刚醒来的超时回调误伤下一步
                self._step_token += 1
                self._now = None
                user_stopped = self._user_stopped
                timed_out = self._step_timed_out
                self._step_timed_out = False
                if timed_out and not user_stopped:
                    # R7: 仅超时且清除前没有用户叫停，清掉停止标记让下一步继续
                    ctx.stop.clear()
                    ctx.reason = ''
            timer.cancel()
            if active_timer is not None:
                active_timer.cancel()

        if user_stopped:
            msg = res.message if res.status == Status.STOPPED and res.message else '用户已停止'
            return StepResult(Status.STOPPED, msg, uncertain=res.uncertain, data=res.data)
        if timed_out:
            return StepResult(
                Status.FAILED,
                f'步骤已超时（超过 {spec.timeout_min} 分钟）',
                uncertain=res.uncertain,
                data=res.data,
            )
        return res

    def run(self, cfg: QueueConfig, *, only: Iterable[str] = (), force: bool = False) -> QueueOutcome:
        only_tuple = tuple(only)
        bad_task = next(
            (x[len(UNKNOWN_TASK_PREFIX):] for x in only_tuple if isinstance(x, str) and x.startswith(UNKNOWN_TASK_PREFIX)),
            '',
        )
        if bad_task:
            self._emit(Event('queue_start', text=bad_task, total=0))
            self._release_safe()
            out = QueueOutcome(Status.FAILED, bad_task, {})
            self._emit(Event('queue_end', text=bad_task))
            return out

        only_set = frozenset(only_tuple)
        ctx = RunContext()
        with self._lock:
            self._ctx = ctx
            self._now = None
            self._user_stopped = False
            self._step_timed_out = False

        day = None
        kept: dict[str, dict[str, Any]] = {}    # 这个游戏日里最后一次存下的“做到哪”

        def game_day() -> str:
            return self.progress.today() if hasattr(self.progress, 'today') else ''

        def load_day() -> None:
            """运行途中过了刷新点就重新读一遍：昨天做过的、花掉的不能算到今天头上。"""
            nonlocal day
            now = game_day()
            if self.progress is None or now == day:
                return
            day = now
            ctx.today.clear()
            for step_id in BY_ID:
                rec = self.progress.get(step_id)
                if isinstance(rec, Mapping) and isinstance(rec.get('data'), Mapping):
                    ctx.today[step_id] = dict(rec['data'])
            kept.clear()
            if hasattr(self.progress, 'put_partial'):
                ctx.partial = {} if force else self.progress.partial()
                kept.update((k, dict(v)) for k, v in ctx.partial.items())

        def keep_partial(step_id: str, data: dict[str, Any]) -> None:
            if force:
                return
            if game_day() == day:
                kept[step_id] = dict(data)
            else:
                # 这一步跨过了刷新点：只有刷新以后新增的才算今天的
                old = kept.get(step_id, {})
                data = {k: v - old.get(k, 0) for k, v in data.items() if v > old.get(k, 0)}
            try:
                self.progress.put_partial(step_id, data)
            except OSError:
                pass

        load_day()
        if hasattr(self.progress, 'put_partial'):
            ctx.keep_partial = keep_partial

        results: dict[str, StepResult] = {}
        fatal = ''
        ran_any = False

        try:
            initial = self._left(cfg, only_set, results)
            self._emit(Event('queue_start', text=f'共 {len(initial)} 项', total=len(initial)))

            while not self._is_user_stopped() and not ctx.stop.is_set() and (left := self._left(cfg, only_set, results)):
                item = left[0]
                spec = BY_ID[item.id]
                n = len(results) + 1
                total = len(results) + len(left)
                ctx.note = lambda text, n=n, t=total, s=item.id: self._emit(Event('note', s, str(text), n, t))
                self._emit(Event('step_start', item.id, spec.name, n, total))

                load_day()
                # R8 / R9: 今天已完成或上次未确认是否已消耗时直接跳过，不触发回大世界
                prev = self.progress.get(item.id) if (self.progress is not None and spec.remember and not force) else None
                if prev:
                    prev_data = dict(prev['data']) if isinstance(prev.get('data'), Mapping) else {}
                    if prev.get('uncertain'):
                        res = StepResult(Status.SKIPPED, '上次没确认是否已消耗，请手动检查', data=prev_data)
                    else:
                        res = StepResult(Status.SKIPPED, '今天已完成', data=prev_data)
                    results[item.id] = res
                    if prev_data:
                        ctx.today[item.id] = prev_data
                    self._emit(Event('step_end', item.id, res.message, n, total, res))
                    continue

                # R3: launch 自己进大世界；其余每一步开始前先回大世界
                if item.id == 'launch':
                    ready = StepResult(Status.OK, '')
                else:
                    self.box.world.upcoming = item.id
                    try:
                        ready = self.box.world.go_home(ctx)
                    except Exception as exc:
                        ready = StepResult(Status.FAILED, f'返回大世界出错：{type(exc).__name__}')

                if self._is_user_stopped() or ready.status == Status.STOPPED:
                    res = StepResult(Status.STOPPED, ready.message or '用户已停止')
                    results[item.id] = res
                    self._emit(Event('step_end', item.id, res.message, n, total, res))
                    break

                if ready.status != Status.OK:
                    res = StepResult(Status.FAILED, ready.message or '无法回到大世界', fatal=True)
                    results[item.id] = res
                    fatal = res.message
                    self._emit(Event('step_end', item.id, res.message, n, total, res))
                    break

                runner = self.box.runners.get(item.id)
                if runner is None:
                    res = StepResult(Status.FAILED, f'未找到步骤：{spec.name}')
                else:
                    ran_any = True
                    load_day()
                    res = self._run_step(ctx, spec, runner, dict(item.params))

                results[item.id] = res
                # 刷新前开始、刷新后才做完的，算前一天的，新的一天还要再做。没确认的消耗照记，免得重复花
                late = self.progress is not None and game_day() != day
                if late and spec.remember and res.status == Status.OK:
                    ctx.note(f'{spec.name} · 做到一半过了每天的刷新时间，算前一天的，今天下次运行会再做')
                if self.progress is not None and spec.remember and (
                        res.status == Status.OK and not late or res.uncertain):
                    try:
                        self.progress.put(item.id, res)
                    except OSError:
                        pass
                if not late and (res.status == Status.OK or res.data):
                    ctx.today[item.id] = dict(res.data)
                self._emit(Event('step_end', item.id, res.message, n, total, res))

                if res.status == Status.STOPPED or self._is_user_stopped():
                    break
                if res.fatal:
                    fatal = res.message or '发生致命错误'
                    break

            stopped = self._is_user_stopped() or ctx.stop.is_set() or any(
                v.status == Status.STOPPED for v in results.values()
            )
            bad = any(v.status == Status.FAILED for v in results.values())
            status = Status.STOPPED if stopped else Status.FAILED if bad or fatal or not results else Status.OK

            # R4: 全部做完后尽力回一次大世界，这一次失败不影响结果
            self.box.world.upcoming = ''
            if ran_any and not stopped and not fatal:
                try:
                    self.box.world.go_home(ctx)
                except Exception:
                    pass

            # R13: 收尾顺序固定：松开所有按键 -> 需要时退出游戏。用户叫停时从不退出
            self._release_safe()
            if cfg.close_game and (status == Status.OK
                                   or (status == Status.FAILED and ran_any and cfg.close_on_fail)):
                self._emit(Event('note', text='正在退出游戏'))
                try:
                    closed = self.box.world.close_game(ctx)
                    said = closed.message or '已退出'
                except Exception as exc:
                    said = f'出错：{type(exc).__name__}'
                self._emit(Event('note', text=f'退出游戏 · {said}'))

            text = '；'.join(f'{BY_ID[k].name}：{v.message}' for k, v in results.items()) or '没有要做的任务'
            out = QueueOutcome(status, text, results)
            self._emit(Event('queue_end', text=text))
            return out
        finally:
            with self._lock:
                self._ctx = None
                self._now = None
