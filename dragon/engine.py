"""一条龙编排引擎。按 R1～R13、R18 同步执行步骤。不能导入 PySide6。"""
from __future__ import annotations

import threading
from typing import Any, Callable, Iterable, Mapping

from .catalog import BY_ID, StepSpec, step_policy
from .cli import UNKNOWN_TASK_PREFIX
from .contracts import Event, QueueConfig, QueueItem, QueueOutcome, RunContext, Status, StepResult, StepRunner, Toolbox
from .pause import PAUSE
from .reward_check import RewardObservation, observation_from_context, reconcile
from .watchdog import VALID_ON_FAIL, StepPolicy, StuckDetector, StuckError, plan_from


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
        policies: Mapping[str, StepPolicy] | None = None,
        stuck_detector_factory: Callable[[StepSpec, StepPolicy], StuckDetector] | None = None,
        reward_checker: Callable[[RunContext, Mapping[str, StepResult]], RewardObservation | None] | None = None,
    ):
        self.box = toolbox
        self.progress = progress
        self.emit = emit
        self._timeout_scale = timeout_scale
        self._policies = dict(policies) if policies else {}
        self._stuck_factory = stuck_detector_factory
        self._reward_checker = reward_checker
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

    def _resolve_policy(self, item: QueueItem, spec: StepSpec) -> StepPolicy:
        base = self._policies.get(item.id)
        if base is None:
            return step_policy(item.id, item.on_fail)
        if item.on_fail in VALID_ON_FAIL and item.on_fail != base.on_fail:
            return StepPolicy(
                on_fail=item.on_fail,
                max_retries=base.max_retries,
                timeout_min=base.timeout_min,
                spends_resource=base.spends_resource,
                stuck_window_s=base.stuck_window_s,
                depends_on=base.depends_on,
            )
        return base

    def _run_step(
        self,
        ctx: RunContext,
        spec: StepSpec,
        runner: StepRunner,
        params: dict[str, Any],
        *,
        policy: StepPolicy | None = None,
    ) -> StepResult:
        with self._lock:
            if self._user_stopped:
                return StepResult(Status.STOPPED, '用户已停止')
            self._step_token += 1
            token = self._step_token
            self._step_timed_out = False
            self._now = runner

        eff_timeout_min = policy.timeout_min if (policy is not None and policy.timeout_min is not None) else spec.timeout_min
        timeout_s = max(0.0, eff_timeout_min * self._timeout_scale)
        timer = threading.Timer(timeout_s, self._on_timeout, args=(token, _pause_total()))
        timer.daemon = True
        with self._lock:
            self._timer = timer
        if self._stuck_factory is not None and policy is not None:
            ctx.stuck = self._stuck_factory(spec, policy)
        else:
            win = policy.stuck_window_s if policy is not None else spec.stuck_window_s
            ctx.stuck = StuckDetector(window_s=win)
        timer.start()
        try:
            res = runner.run(ctx, params)
        except StuckError as exc:
            res = StepResult(Status.FAILED, f'检测到卡住：{exc}', data={'stuck': True})
        except Exception as exc:
            detail = f'{type(exc).__name__}：{exc}' if str(exc) else type(exc).__name__
            res = StepResult(Status.FAILED, f'程序出错：{detail}')
        finally:
            ctx.stuck = None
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
                f'步骤已超时（超过 {eff_timeout_min} 分钟）',
                uncertain=res.uncertain,
                data=res.data,
            )
        return res

    def run(
        self,
        cfg: QueueConfig,
        *,
        only: Iterable[str] = (),
        force: bool = False,
        start_from: str | None = None,
    ) -> QueueOutcome:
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

        if start_from and start_from not in BY_ID:
            err = f'没有这个步骤：{start_from}'
            self._emit(Event('queue_start', text=err, total=0))
            self._release_safe()
            out = QueueOutcome(Status.FAILED, err, {})
            self._emit(Event('queue_end', text=err))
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
        failed_skip: set[str] = set()
        fatal = ''
        ran_any = False

        if start_from and not only_set:
            known_items = [i for i in list(cfg.items) if i.id in BY_ID]
            if any(i.id == start_from for i in known_items):
                for item, should_run in plan_from(known_items, start_from, always_run=('launch',)):
                    if not should_run and item.enabled:
                        results[item.id] = StepResult(Status.SKIPPED, f'从{BY_ID[start_from].name}开始，已跳过')

        try:
            initial = self._left(cfg, only_set, results)
            self._emit(Event('queue_start', text=f'共 {len(initial)} 项', total=len(initial)))

            while not self._is_user_stopped() and not ctx.stop.is_set() and (left := self._left(cfg, only_set, results)):
                item = left[0]
                spec = BY_ID[item.id]
                policy = self._resolve_policy(item, spec)
                n = len(results) + 1
                total = len(results) + len(left)
                ctx.note = lambda text, n=n, t=total, s=item.id: self._emit(Event('note', s, str(text), n, t))
                self._emit(Event('step_start', item.id, spec.name, n, total))

                # on_fail='skip' 时跳过依赖已失败步骤的后续步骤
                blocked = [d for d in policy.depends_on if d in failed_skip]
                if blocked:
                    failed_skip.add(item.id)
                    names = '、'.join(BY_ID[d].name for d in blocked if d in BY_ID) or ','.join(blocked)
                    res = StepResult(Status.SKIPPED, f'依赖步骤失败：{names}')
                    results[item.id] = res
                    self._emit(Event('step_end', item.id, res.message, n, total, res))
                    continue

                load_day()
                # R8 / R9: 今天已完成（done）或上次未确认是否已消耗时直接跳过；partial / retry 允许继续跑
                if self.progress is not None and spec.remember and not force:
                    prev = self.progress.get(item.id)
                    if hasattr(self.progress, 'should_skip'):
                        should_skip, skip_why = self.progress.should_skip(item.id)
                    elif prev:
                        should_skip = True
                        skip_why = '上次没确认是否已消耗，请手动检查' if prev.get('uncertain') else '今天已完成'
                    else:
                        should_skip, skip_why = False, ''
                    if should_skip:
                        prev_data = dict(prev['data']) if isinstance(prev, Mapping) and isinstance(prev.get('data'), Mapping) else {}
                        res = StepResult(Status.SKIPPED, skip_why, data=prev_data)
                        results[item.id] = res
                        if prev_data:
                            ctx.today[item.id] = prev_data
                        self._emit(Event('step_end', item.id, res.message, n, total, res))
                        continue

                # 资源盘点已确认该步骤本身已完成（如活跃 100 且日常奖励已领完、旅馆 3000 且周报酬已领完）：
                # 直接按「已完成」处理并写入进度，不标成「已跳过」
                survey_data = ctx.today.get('survey')
                survey_done = survey_data.get('done') if isinstance(survey_data, Mapping) else None
                done_why = survey_done.get(item.id) if isinstance(survey_done, Mapping) else None
                if isinstance(done_why, str) and done_why and not force:
                    res = StepResult(Status.OK, f'资源盘点：{done_why}')
                    results[item.id] = res
                    late = self.progress is not None and game_day() != day
                    if self.progress is not None and spec.remember and not late:
                        try:
                            self.progress.put(item.id, res)
                        except OSError:
                            pass
                    if not late:
                        ctx.today[item.id] = dict(res.data)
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
                    if self.progress is not None and spec.remember and hasattr(self.progress, 'mark_running'):
                        try:
                            self.progress.mark_running(item.id, spec.name)
                        except OSError:
                            pass
                    attempts_allowed = 1 + policy.effective_retries()
                    res = StepResult(Status.FAILED, '未执行')
                    for attempt in range(1, attempts_allowed + 1):
                        ctx.partial_marks.pop(item.id, None)
                        res = self._run_step(ctx, spec, runner, dict(item.params), policy=policy)
                        if (
                            res.status != Status.FAILED
                            or res.fatal
                            or res.uncertain
                            or self._is_user_stopped()
                            or attempt >= attempts_allowed
                        ):
                            break
                        ctx.note(f'{spec.name}第 {attempt} 次失败：{res.message}，回大世界重试')
                        if item.id != 'launch':
                            self.box.world.upcoming = item.id
                            try:
                                back = self.box.world.go_home(ctx)
                            except Exception as exc:
                                back = StepResult(Status.FAILED, f'返回大世界出错：{type(exc).__name__}')
                            if self._is_user_stopped() or back.status == Status.STOPPED:
                                res = StepResult(Status.STOPPED, back.message or '用户已停止', data=res.data)
                                break
                            if back.status != Status.OK:
                                break

                if res.status == Status.OK and item.id in ctx.partial_marks:
                    p_reason, p_data = ctx.partial_marks[item.id]
                    merged = {**dict(res.data), **p_data}
                    msg = f'{res.message}（{p_reason}）' if (res.message and p_reason) else (p_reason or res.message)
                    res = StepResult(Status.PARTIAL, msg, data=merged)

                results[item.id] = res
                # 刷新前开始、刷新后才做完的，算前一天的，新的一天还要再做。没确认的消耗照记，免得重复花
                late = self.progress is not None and game_day() != day
                if late and spec.remember and res.status in (Status.OK, Status.PARTIAL):
                    ctx.note(f'{spec.name} · 做到一半过了每天的刷新时间，算前一天的，今天下次运行会再做')
                if self.progress is not None and spec.remember:
                    should_put = (
                        (res.status in (Status.OK, Status.PARTIAL) and not late)
                        or res.status == Status.RETRY
                        or res.uncertain
                    )
                    if should_put:
                        try:
                            self.progress.put(item.id, res)
                        except OSError:
                            pass
                    elif hasattr(self.progress, 'clear_running'):
                        try:
                            self.progress.clear_running(item.id, to_retry=(res.status == Status.STOPPED))
                        except OSError:
                            pass
                if not late and (res.status in (Status.OK, Status.PARTIAL) or res.data):
                    ctx.today[item.id] = dict(res.data)
                self._emit(Event('step_end', item.id, res.message, n, total, res))

                if res.status == Status.STOPPED or self._is_user_stopped():
                    break
                if res.fatal:
                    fatal = res.message or '发生致命错误'
                    break
                if res.status == Status.FAILED:
                    if policy.on_fail == 'stop':
                        fatal = res.message or f'{spec.name}失败，按策略停止'
                        break
                    if policy.on_fail == 'skip':
                        failed_skip.add(item.id)

            stopped = self._is_user_stopped() or ctx.stop.is_set() or any(
                v.status == Status.STOPPED for v in results.values()
            )

            # 整条跑完后的 reward_check 复核：只把误判为 done 的降级为 partial / retry，绝不升级
            if self.progress is not None and not stopped and hasattr(self.progress, 'downgrade'):
                try:
                    obs = (
                        self._reward_checker(ctx, results)
                        if self._reward_checker is not None
                        else observation_from_context(ctx, results)
                    )
                    if obs is not None:
                        for notice in reconcile(self.progress, obs, results):
                            self._emit(Event('note', text=f'奖励复核 · {notice}'))
                except Exception:
                    pass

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
