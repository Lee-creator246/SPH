"""编排引擎测试：顺序、回大世界、失败/致命、动态改队列、停止/超时、进度记忆与收尾顺序。不碰游戏。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest

from dragon import cli
from dragon.catalog import STEPS, defaults
from dragon.contracts import Event, QueueConfig, QueueItem, RecordStatus, Status, StepResult
from dragon.engine import Engine
from dragon.fake import FakeRunner, FakeToolbox, FakeWorld
from dragon.reward_check import RewardObservation
from dragon.runlog import RunLog
from dragon.store import Progress
from dragon.watchdog import StepPolicy, StuckDetector

BJ = timezone(timedelta(hours=8))


def make_cfg(enabled_ids=('launch', 'training', 'estate', 'rewards'), *, close_game=False):
    enabled = set(enabled_ids)
    items = [QueueItem(s.id, s.id in enabled, defaults(s.id)) for s in STEPS]
    return QueueConfig(items=items, close_game=close_game)


class RecordingRunner:
    def __init__(self, step_id, trace, fn):
        self.step_id = step_id
        self.trace = trace
        self.fn = fn
        self.calls = 0
        self.aborts = 0

    def run(self, ctx, params):
        self.calls += 1
        self.trace.append(f'run:{self.step_id}')
        return self.fn(ctx, params)

    def abort(self):
        self.aborts += 1
        self.trace.append(f'abort:{self.step_id}')


class RecordingWorld(FakeWorld):
    def __init__(self, trace, *, home_results=None, raise_on_home=None):
        super().__init__()
        self.trace = trace
        self.home_results = list(home_results) if home_results is not None else None
        self.raise_on_home = raise_on_home or set()
        self.home_calls = 0

    def go_home(self, ctx):
        self.home_calls += 1
        self.log.append('home')
        self.trace.append('home')
        if self.home_calls in self.raise_on_home:
            raise RuntimeError('回大世界异常')
        if self.home_results is not None and self.home_calls <= len(self.home_results):
            return self.home_results[self.home_calls - 1]
        return StepResult(Status.OK, '已在大世界')

    def close_game(self, ctx):
        self.log.append('close')
        self.trace.append('close')
        return StepResult(Status.OK, '游戏已关闭')


class RecordingToolbox(FakeToolbox):
    def __init__(self, trace, *, home_results=None, raise_on_home=None, **results):
        super().__init__(0.0, **results)
        self.trace = trace
        self.world = RecordingWorld(trace, home_results=home_results, raise_on_home=raise_on_home)
        for sid in list(self.runners):
            res = results.get(sid, StepResult(Status.OK, f'{sid}完成'))
            if callable(res):
                fn = res
            else:
                fn = lambda ctx, params, r=res: r
            self.runners[sid] = RecordingRunner(sid, trace, fn)

    def release(self):
        super().release()
        self.trace.append('release')


class EngineOrderAndHomeTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        self.prog = Progress(self.state, reset_hour=5, now=lambda: self.clock[0])

    def test_order_go_home_before_non_launch_and_best_effort_after_all(self):
        trace = []
        box = RecordingToolbox(trace)
        events = []
        out = Engine(box, self.prog, events.append).run(make_cfg(('launch', 'training', 'estate', 'rewards')))

        self.assertEqual(out.status, Status.OK)
        self.assertEqual(out.exit_code, 0)
        # launch 前不回大世界；其他每步前都回一次；全部完成后再回一次（R4），再 release
        self.assertEqual(trace, [
            'run:launch',
            'home', 'run:training',
            'home', 'run:estate',
            'home', 'run:rewards',
            'home',
            'release',
        ])
        self.assertEqual(events[0].kind, 'queue_start')
        self.assertEqual(events[-1].kind, 'queue_end')

    def test_final_go_home_failure_does_not_affect_ok_outcome(self):
        trace = []
        # 2 个非 launch 步骤 -> 第 1、2 次 go_home 成功，第 3 次（收尾 R4）失败甚至抛异常
        box = RecordingToolbox(
            trace,
            home_results=[StepResult(Status.OK, 'ok'), StepResult(Status.OK, 'ok'), StepResult(Status.FAILED, '回不去')],
        )
        out = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training', 'estate')))
        self.assertEqual(out.status, Status.OK)
        self.assertEqual(box.world.home_calls, 3)

        trace2 = []
        box2 = RecordingToolbox(trace2, raise_on_home={2})
        out2 = Engine(box2, self.prog, lambda e: None).run(make_cfg(('launch', 'training')))
        self.assertEqual(out2.status, Status.OK)

    def test_go_home_failure_before_step_stops_whole_queue_as_failed(self):
        trace = []
        box = RecordingToolbox(
            trace,
            home_results=[StepResult(Status.OK, 'ok'), StepResult(Status.FAILED, '卡在弹窗回不去')],
        )
        out = Engine(box, self.prog, lambda e: None).run(
            make_cfg(('launch', 'training', 'estate', 'rewards'), close_game=True)
        )
        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(out.exit_code, 1)
        self.assertEqual(out.results['training'].status, Status.OK)
        self.assertEqual(out.results['estate'].status, Status.FAILED)
        self.assertTrue(out.results['estate'].fatal)
        self.assertNotIn('rewards', out.results)
        self.assertEqual(box.runners['estate'].calls, 0)
        self.assertEqual(box.runners['rewards'].calls, 0)
        self.assertNotIn('close', trace)
        self.assertIn('release', trace)

    def test_only_runs_specified_steps_without_auto_adding_launch(self):
        trace = []
        box = RecordingToolbox(trace)
        # coffee 默认未勾选，指定 only 也要能跑，且不自动加 launch
        cfg = make_cfg(('launch', 'training', 'estate', 'rewards'))
        out = Engine(box, self.prog, lambda e: None).run(cfg, only=('training', 'coffee'))
        self.assertEqual(out.status, Status.OK)
        self.assertEqual(box.runners['launch'].calls, 0)
        self.assertEqual(box.runners['estate'].calls, 0)
        self.assertEqual(list(out.results), ['training', 'coffee'])
        self.assertEqual(trace, ['home', 'run:training', 'home', 'run:coffee', 'home', 'release'])


class EngineFailureAndR12Test(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.prog = Progress(self.state, reset_hour=5)

    def test_single_failure_continues_but_final_status_is_failed_and_no_retry(self):
        trace = []
        box = RecordingToolbox(
            trace,
            training=StepResult(Status.FAILED, '识别副本失败'),
        )
        out = Engine(box, self.prog, lambda e: None).run(
            make_cfg(('launch', 'training', 'estate', 'rewards'), close_game=True)
        )
        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(out.exit_code, 1)
        # R5: 继续做后面的；R10: 同一次运行不重试
        self.assertEqual(box.runners['training'].calls, 1)
        self.assertEqual(box.runners['estate'].calls, 1)
        self.assertEqual(box.runners['rewards'].calls, 1)
        self.assertNotIn('close', trace)

    def test_fatal_stops_immediately(self):
        trace = []
        box = RecordingToolbox(
            trace,
            training=StepResult(Status.FAILED, '游戏已关闭', fatal=True),
        )
        out = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training', 'estate')))
        self.assertEqual(out.status, Status.FAILED)
        self.assertNotIn('estate', out.results)
        self.assertEqual(box.runners['estate'].calls, 0)

    def test_runner_exception_becomes_failed_and_queue_continues(self):
        trace = []
        def boom(ctx, params):
            raise RuntimeError('意外崩溃')
        box = RecordingToolbox(trace, training=boom)
        out = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training', 'estate')))
        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(out.results['training'].status, Status.FAILED)
        self.assertIn('RuntimeError', out.results['training'].message)
        self.assertEqual(out.results['estate'].status, Status.OK)

    def test_emit_exception_never_breaks_queue(self):
        trace = []
        def bad_emit(e):
            raise ValueError('日志回调坏了')
        box = RecordingToolbox(
            trace,
            training=lambda ctx, params: (ctx.note('写一条笔记'), StepResult(Status.OK, '完成'))[1],
        )
        out = Engine(box, self.prog, bad_emit).run(make_cfg(('launch', 'training')))
        self.assertEqual(out.status, Status.OK)
        self.assertEqual(box.runners['training'].calls, 1)

    def test_no_runnable_steps_returns_failed(self):
        trace = []
        box = RecordingToolbox(trace)
        out1 = Engine(box, self.prog, lambda e: None).run(make_cfg(()))
        self.assertEqual(out1.status, Status.FAILED)
        self.assertEqual(out1.exit_code, 1)

        out2 = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training')), only=('no_such_step',))
        self.assertEqual(out2.status, Status.FAILED)

        # cli 解析出错误任务名时，engine 立刻判 FAILED，不运行任何步骤也不回大世界
        bad_opt = cli.parse(['-t', '写错的任务名', '-e'])
        out3 = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training')), only=bad_opt.only)
        self.assertEqual(out3.status, Status.FAILED)
        self.assertIn('写错的任务名', out3.message)
        self.assertEqual(box.runners['launch'].calls, 0)
        self.assertEqual(box.world.home_calls, 0)


class EngineDynamicQueueR18Test(unittest.TestCase):
    def test_replacing_cfg_items_mid_run_cancels_adds_reorders_without_repeating_done(self):
        state = Path(self.enterContext(TemporaryDirectory()))
        prog = Progress(state, reset_hour=5)
        cfg = make_cfg(('launch', 'training', 'estate', 'rewards'))
        trace = []

        def launch_and_mutate(ctx, params):
            # 运行途中整体替换 cfg.items：取消 estate，增加 coffee，把 rewards 调到 training 前面
            # launch 仍然在列表里且勾选，不能被重复执行
            cfg.items = [
                QueueItem('launch', True, {}),
                QueueItem('rewards', True, defaults('rewards')),
                QueueItem('estate', False, {}),
                QueueItem('training', True, defaults('training')),
                QueueItem('coffee', True, defaults('coffee')),
            ]
            return StepResult(Status.OK, '进入大世界')

        box = RecordingToolbox(trace, launch=launch_and_mutate)
        out = Engine(box, prog, lambda e: None).run(cfg)

        self.assertEqual(out.status, Status.OK)
        ran = [x[4:] for x in trace if x.startswith('run:')]
        self.assertEqual(ran, ['launch', 'rewards', 'training', 'coffee'])
        self.assertEqual(box.runners['launch'].calls, 1)
        self.assertEqual(box.runners['estate'].calls, 0)


class EngineStopAndTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.prog = Progress(self.state, reset_hour=5)

    def test_user_stop_returns_stopped_and_skips_remaining(self):
        entered = threading.Event()
        seen_reason = []
        trace = []

        def slow_training(ctx, params):
            entered.set()
            ctx.wait(5.0)
            seen_reason.append(ctx.reason)
            return StepResult(Status.STOPPED, '已停止')

        box = RecordingToolbox(trace, training=slow_training)
        eng = Engine(box, self.prog, lambda e: None)
        cfg = make_cfg(('launch', 'training', 'estate'), close_game=True)

        holder = {}
        t = threading.Thread(target=lambda: holder.setdefault('out', eng.run(cfg)))
        t.start()
        self.assertTrue(entered.wait(2.0))
        eng.stop()
        t.join(3.0)
        self.assertFalse(t.is_alive())

        out = holder['out']
        self.assertEqual(out.status, Status.STOPPED)
        self.assertEqual(out.exit_code, 2)
        self.assertEqual(seen_reason, ['user'])
        self.assertEqual(box.runners['training'].aborts, 1)
        self.assertEqual(box.runners['estate'].calls, 0)
        self.assertNotIn('close', trace)
        self.assertIn('release', trace)

    def test_runner_self_detected_f8_stopped_without_ctx_stop_stops_queue(self):
        trace = []
        box = RecordingToolbox(
            trace,
            training=StepResult(Status.STOPPED, '步骤检测到 F8'),
        )
        out = Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'training', 'estate')))
        self.assertEqual(out.status, Status.STOPPED)
        self.assertEqual(out.exit_code, 2)
        self.assertEqual(box.runners['estate'].calls, 0)

    def test_timeout_marks_step_failed_clears_stop_and_continues_next_step(self):
        trace = []
        observed = {}

        def hanging_estate(ctx, params):
            stopped = ctx.wait(5.0)
            observed['estate_stopped'] = stopped
            observed['estate_reason'] = ctx.reason
            return StepResult(Status.STOPPED, '已停止')

        def after_rewards(ctx, params):
            observed['rewards_stop_flag'] = ctx.stop.is_set()
            observed['rewards_reason'] = ctx.reason
            return StepResult(Status.OK, '领奖完成')

        box = RecordingToolbox(trace, estate=hanging_estate, rewards=after_rewards)
        # estate.timeout_min=6，按 0.01 倍率即 60ms 超时；rewards.timeout_min=20 即 200ms 足够完成
        eng = Engine(box, self.prog, lambda e: None, timeout_scale=0.01)
        out = eng.run(make_cfg(('launch', 'estate', 'rewards'), close_game=True))

        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(out.exit_code, 1)
        self.assertTrue(observed['estate_stopped'])
        self.assertEqual(observed['estate_reason'], 'timeout')
        self.assertEqual(box.runners['estate'].aborts, 1)
        self.assertEqual(out.results['estate'].status, Status.FAILED)
        self.assertIn('超时', out.results['estate'].message)
        # 清除停止标记后，下一步继续运行且看到干净的 ctx
        self.assertEqual(box.runners['rewards'].calls, 1)
        self.assertFalse(observed['rewards_stop_flag'])
        self.assertEqual(observed['rewards_reason'], '')
        self.assertEqual(out.results['rewards'].status, Status.OK)
        self.assertNotIn('close', trace)

    def test_paused_time_does_not_count_against_the_step_limit(self):
        from dragon.pause import PAUSE
        observed = {}

        def paused_estate(ctx, params):
            PAUSE.pause()
            try:
                # estate 限时只有 60ms，但这 0.3 秒一直在暂停
                observed['stopped'] = ctx.wait(0.3)
            finally:
                PAUSE.resume()
            return StepResult(Status.OK, '完成')

        box = RecordingToolbox([], estate=paused_estate)
        out = Engine(box, self.prog, lambda e: None, timeout_scale=0.01).run(make_cfg(('launch', 'estate')))
        self.assertFalse(observed['stopped'])
        self.assertEqual(out.results['estate'].status, Status.OK)
        self.assertEqual(box.runners['estate'].aborts, 0)

    def test_user_stop_right_after_timeout_before_clear_wins_as_stopped(self):
        trace = []
        eng_holder = []

        def timeout_then_user_stops(ctx, params):
            # 等超时触发后，在返回前立刻模拟用户按下停止
            ctx.wait(5.0)
            eng_holder[0].stop()
            return StepResult(Status.STOPPED, '已停止')

        box = RecordingToolbox(trace, estate=timeout_then_user_stops)
        eng = Engine(box, self.prog, lambda e: None, timeout_scale=0.01)
        eng_holder.append(eng)

        out = eng.run(make_cfg(('launch', 'estate', 'rewards')))
        self.assertEqual(out.status, Status.STOPPED)
        self.assertEqual(out.exit_code, 2)
        self.assertEqual(out.results['estate'].status, Status.STOPPED)
        self.assertEqual(box.runners['rewards'].calls, 0)


class EngineProgressAndR13Test(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.clock = [datetime(2026, 12, 17, 4, 55, tzinfo=BJ)]
        self.prog = Progress(self.root / 'state', reset_hour=5, now=lambda: self.clock[0])

    def test_r8_r9_skip_done_keep_skipped_and_failed_force_and_uncertain_next_day(self):
        # 第 1 次运行：launch OK, training OK(data), estate SKIPPED, coffee FAILED(uncertain=True), rewards FAILED
        box1 = RecordingToolbox(
            [],
            training=StepResult(Status.OK, '刷了30点', data={'spent': 30}),
            estate=StepResult(Status.SKIPPED, '暂无可领'),
            coffee=StepResult(Status.FAILED, '领奖后断线', uncertain=True),
            rewards=StepResult(Status.FAILED, '识别失败'),
        )
        cfg = make_cfg(('launch', 'training', 'estate', 'coffee', 'rewards'))
        out1 = Engine(box1, self.prog, lambda e: None).run(cfg)
        self.assertEqual(out1.status, Status.FAILED)

        # 第 2 次运行（同一游戏日）：
        # - launch 照常跑
        # - training 今天已完成 -> SKIPPED，不调 runner，不调 go_home，但 ctx.today 仍带上次 data
        # - estate 上次是 SKIPPED -> 重新跑
        # - coffee 上次 uncertain=True -> SKIPPED（带手动检查说明），不调 runner
        # - rewards 上次 FAILED -> 重新跑并看到 ctx.today['training']
        seen_today = {}
        trace2 = []
        box2 = RecordingToolbox(
            trace2,
            rewards=lambda ctx, params: (seen_today.update(ctx.today), StepResult(Status.OK, '领奖完成'))[1],
        )
        out2 = Engine(box2, self.prog, lambda e: None).run(cfg)
        self.assertEqual(out2.status, Status.OK)
        self.assertEqual(box2.runners['launch'].calls, 1)
        self.assertEqual(box2.runners['training'].calls, 0)
        self.assertEqual(out2.results['training'].status, Status.SKIPPED)
        self.assertIn('今天已完成', out2.results['training'].message)
        self.assertEqual(box2.runners['estate'].calls, 1)
        self.assertEqual(box2.runners['coffee'].calls, 0)
        self.assertEqual(out2.results['coffee'].status, Status.SKIPPED)
        self.assertIn('上次没确认是否已消耗，请手动检查', out2.results['coffee'].message)
        self.assertEqual(box2.runners['rewards'].calls, 1)
        self.assertEqual(seen_today.get('training'), {'spent': 30})
        # 跳过的步骤没有浪费 go_home：只有 estate、rewards 之前各 1 次 + 结束 R4 1 次 = 3 次
        self.assertEqual(box2.world.home_calls, 3)

        # 第 3 次运行（同一游戏日，force=True）：忽略今天已完成和 uncertain，全部重跑
        box3 = RecordingToolbox([])
        out3 = Engine(box3, self.prog, lambda e: None).run(cfg, force=True)
        self.assertEqual(out3.status, Status.OK)
        self.assertEqual(box3.runners['training'].calls, 1)
        self.assertEqual(box3.runners['coffee'].calls, 1)

        # 模拟再记一次 uncertain，然后推进到北京时间 5:01（第二天）-> uncertain 恢复可跑
        self.prog.put('coffee', StepResult(Status.FAILED, '断线', uncertain=True))
        self.clock[0] = datetime(2026, 12, 17, 5, 1, tzinfo=BJ)
        box4 = RecordingToolbox([])
        out4 = Engine(box4, self.prog, lambda e: None).run(cfg)
        self.assertEqual(out4.status, Status.OK)
        self.assertEqual(box4.runners['coffee'].calls, 1)
        self.assertEqual(box4.runners['training'].calls, 1)

    def test_step_that_ends_after_the_reset_is_not_done_for_the_new_day(self):
        # 4:55 开始、5:10 才做完：算前一天的，新的一天还要再做
        def late(ctx, params):
            self.clock[0] = datetime(2026, 12, 17, 5, 10, tzinfo=BJ)
            return StepResult(Status.OK, '刷了30点', data={'energy': 30})
        cfg = make_cfg(('launch', 'training', 'rewards'))
        seen = {}
        box = RecordingToolbox([], training=late,
                               rewards=lambda ctx, params: (seen.update(ctx.today), StepResult(Status.OK, '领完'))[1])
        self.assertEqual(Engine(box, self.prog, lambda e: None).run(cfg).status, Status.OK)
        self.assertIsNone(self.prog.get('training'))
        self.assertNotIn('training', seen)          # 前一天花的体力不能算进今天的活跃
        self.assertIsNotNone(self.prog.get('rewards'))      # 刷新以后才开始的，照常记
        again = RecordingToolbox([])
        Engine(again, self.prog, lambda e: None).run(cfg)
        self.assertEqual((again.runners['training'].calls, again.runners['rewards'].calls), (1, 0))

    def test_unconfirmed_payment_across_the_reset_is_still_remembered(self):
        def late(ctx, params):
            self.clock[0] = datetime(2026, 12, 17, 5, 10, tzinfo=BJ)
            return StepResult(Status.FAILED, '领取已点击，未确认到账', uncertain=True)
        Engine(RecordingToolbox([], coffee=late), self.prog, lambda e: None).run(make_cfg(('launch', 'coffee')))
        self.assertTrue(self.prog.get('coffee')['uncertain'])

    def test_unfinished_part_is_split_at_the_reset(self):
        # 刷新前花的 40 点不能从新一天的份额里扣，刷新后花的 20 点要扣
        self.prog.put_partial('vine', {'spent': 5})
        def late(ctx, params):
            ctx.save('coffee', {'done': 2, 'spent': 40})
            self.clock[0] = datetime(2026, 12, 17, 5, 10, tzinfo=BJ)
            ctx.save('coffee', {'done': 2, 'spent': 40})
            ctx.save('coffee', {'done': 3, 'spent': 60})
            return StepResult(Status.FAILED, '卡住')
        seen = {}
        box = RecordingToolbox([], coffee=late,
                               vine=lambda ctx, params: (seen.update(ctx.partial), StepResult(Status.OK, '打完'))[1])
        Engine(box, self.prog, lambda e: None).run(make_cfg(('launch', 'coffee', 'vine')))
        self.assertEqual(self.prog.partial(), {'coffee': {'done': 1, 'spent': 20}})
        self.assertEqual(seen, {'coffee': {'done': 1, 'spent': 20}})

    def test_r13_close_game_only_on_ok_and_before_final_log_marker(self):
        order = []
        log = RunLog(self.root / 'logs', now=lambda: datetime(2026, 12, 17, 8, 30, 0))

        class OrderWorld(FakeWorld):
            def close_game(self, ctx):
                order.append('close_game')
                # 关游戏时日志里还不能出现结束标记
                text = log.path.read_text(encoding='utf-8') if log.path.exists() else ''
                assert '[SP_DONE]' not in text
                return super().close_game(ctx)

        class OrderToolbox(FakeToolbox):
            def __init__(self):
                super().__init__(0.0)
                self.world = OrderWorld()

            def release(self):
                order.append('release')
                super().release()

        box = OrderToolbox()
        eng = Engine(box, self.prog, log)
        out = eng.run(make_cfg(('launch', 'training'), close_game=True))
        self.assertEqual(out.status, Status.OK)
        order.append('finish_log')
        log.finish(out)

        self.assertEqual(order, ['release', 'close_game', 'finish_log'])
        lines = log.path.read_text(encoding='utf-8').splitlines()
        self.assertIn('[SP_DONE]', lines[-1])

        # close_game=False 时不关游戏
        order.clear()
        box2 = OrderToolbox()
        out2 = Engine(box2, self.prog, lambda e: None).run(make_cfg(('launch', 'training'), close_game=False), force=True)
        self.assertEqual(out2.status, Status.OK)
        self.assertEqual(order, ['release'])

    def test_close_on_fail_is_opt_in_and_the_result_is_reported(self):
        bad = StepResult(Status.FAILED, '没做成')
        for on, close_works, closes in ((False, True, False), (True, True, True), (True, False, True)):
            with self.subTest(on=on, close_works=close_works):
                box, events = FakeToolbox(0.0, training=bad), []
                if not close_works:
                    box.world.close_game = lambda ctx: StepResult(Status.FAILED, '游戏 12 秒内未退出')
                cfg = make_cfg(('launch', 'training'), close_game=True)
                cfg.close_on_fail = on
                out = Engine(box, self.prog, events.append).run(cfg, force=True)
                self.assertEqual(out.status, Status.FAILED)
                said = [e.text for e in events if e.text.startswith('退出游戏')]
                want = [f'退出游戏 · {"游戏已关闭" if close_works else "游戏 12 秒内未退出"}'] if closes else []
                self.assertEqual(said, want)
                self.assertEqual(events[-1].kind, 'queue_end')

    def test_user_stop_never_closes_the_game(self):
        box = FakeToolbox(5.0)
        cfg = make_cfg(('launch', 'training'), close_game=True)
        cfg.close_on_fail = True
        eng = Engine(box, self.prog, None)
        threading.Timer(.1, eng.stop).start()
        self.assertEqual(eng.run(cfg, force=True).status, Status.STOPPED)
        self.assertNotIn('close', box.world.log)

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.engine; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


class EngineWatchdogAndPolicyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.clock = [datetime(2026, 12, 25, 10, 0, tzinfo=BJ)]
        self.prog = Progress(self.root / 'state', reset_hour=5, now=lambda: self.clock[0])

    def test_start_from_skips_prior_steps_but_keeps_launch(self):
        trace = []
        box = RecordingToolbox(trace)
        cfg = make_cfg(('launch', 'training', 'estate', 'rewards'))
        out = Engine(box, self.prog, lambda e: None).run(cfg, start_from='estate')
        self.assertEqual(out.status, Status.OK)
        self.assertEqual(box.runners['launch'].calls, 1)
        self.assertEqual(box.runners['training'].calls, 0)
        self.assertEqual(out.results['training'].status, Status.SKIPPED)
        self.assertEqual(box.runners['estate'].calls, 1)
        self.assertEqual(box.runners['rewards'].calls, 1)

        bad = Engine(RecordingToolbox([]), self.prog, lambda e: None).run(cfg, start_from='no_such_step')
        self.assertEqual(bad.status, Status.FAILED)
        self.assertIn('no_such_step', bad.message)

    def test_step_policy_on_fail_stop_and_skip_and_retries(self):
        # 1) on_fail='stop' 停止整条队列
        cfg = make_cfg(('launch', 'training', 'estate', 'rewards'))
        for item in cfg.items:
            if item.id == 'training':
                item.on_fail = 'stop'
        box = RecordingToolbox([], training=StepResult(Status.FAILED, '清体力失败'))
        out = Engine(box, self.prog, lambda e: None).run(cfg)
        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(box.runners['estate'].calls, 0)
        self.assertEqual(box.runners['rewards'].calls, 0)

        # 2) on_fail='skip' 跳过依赖它的步骤，独立步骤继续
        policies = {
            'training': StepPolicy(on_fail='skip', max_retries=0, spends_resource=True),
            'estate': StepPolicy(on_fail='continue', max_retries=0, depends_on=('training',)),
            'rewards': StepPolicy(on_fail='continue', max_retries=0, depends_on=()),
        }
        box2 = RecordingToolbox([], training=StepResult(Status.FAILED, '清体力失败'))
        out2 = Engine(box2, self.prog, lambda e: None, policies=policies).run(
            make_cfg(('launch', 'training', 'estate', 'rewards'))
        )
        self.assertEqual(out2.status, Status.FAILED)
        self.assertEqual(out2.results['estate'].status, Status.SKIPPED)
        self.assertEqual(box2.runners['estate'].calls, 0)
        self.assertEqual(box2.runners['rewards'].calls, 1)
        self.assertEqual(out2.results['rewards'].status, Status.OK)

        # 3) max_retries：不花资源的步骤重试成功；花资源的步骤强制 0 次重试
        calls = {'estate': 0, 'training': 0}

        def flaky_estate(ctx, params):
            calls['estate'] += 1
            return StepResult(Status.FAILED, '偶发失败') if calls['estate'] == 1 else StepResult(Status.OK, '重试成功')

        def fail_training(ctx, params):
            calls['training'] += 1
            return StepResult(Status.FAILED, '体力失败')

        policies3 = {
            'estate': StepPolicy(on_fail='continue', max_retries=1, spends_resource=False),
            'training': StepPolicy(on_fail='continue', max_retries=3, spends_resource=True),
        }
        box3 = RecordingToolbox([], estate=flaky_estate, training=fail_training)
        out3 = Engine(box3, self.prog, lambda e: None, policies=policies3).run(
            make_cfg(('launch', 'training', 'estate')), force=True
        )
        self.assertEqual(calls['estate'], 2)
        self.assertEqual(out3.results['estate'].status, Status.OK)
        self.assertEqual(calls['training'], 1)
        self.assertEqual(out3.results['training'].status, Status.FAILED)

    def test_stuck_detector_hook_turns_stuck_error_into_failed(self):
        def click_loop(ctx, params):
            for _ in range(12):
                ctx.record_click('确定')
            return StepResult(Status.OK, '不应到达')

        box = RecordingToolbox([], estate=click_loop)
        out = Engine(
            box,
            self.prog,
            lambda e: None,
            stuck_detector_factory=lambda spec, pol: StuckDetector(same_click_limit=12),
        ).run(make_cfg(('launch', 'estate', 'rewards')))
        self.assertEqual(out.status, Status.FAILED)
        self.assertEqual(out.results['estate'].status, Status.FAILED)
        self.assertIn('检测到卡住', out.results['estate'].message)
        self.assertTrue(out.results['estate'].data.get('stuck'))
        self.assertEqual(out.results['rewards'].status, Status.OK)

    def test_partial_step_and_end_of_run_reward_check_downgrade_allow_rerun(self):
        def partial_rewards(ctx, params):
            ctx.mark_partial('rewards', '活跃度 80/100', {'activity': 80})
            return StepResult(Status.OK, '领了 2 次奖励')

        events = []
        box1 = RecordingToolbox([], rewards=partial_rewards)
        out1 = Engine(
            box1,
            self.prog,
            events.append,
            reward_checker=lambda ctx, res: RewardObservation(estate_in_progress=True),
        ).run(make_cfg(('launch', 'estate', 'rewards')))
        self.assertEqual(out1.status, Status.OK)
        self.assertEqual(out1.results['rewards'].status, Status.PARTIAL)
        self.assertEqual(out1.results['estate'].status, Status.PARTIAL)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.PARTIAL)
        self.assertEqual(self.prog.status('estate'), RecordStatus.PARTIAL)
        self.assertTrue(any('奖励复核' in e.text for e in events))

        # 同一天再次运行：两个 partial 步骤都会重新跑，而不是被跳过
        box2 = RecordingToolbox([])
        out2 = Engine(box2, self.prog, lambda e: None).run(make_cfg(('launch', 'estate', 'rewards')))
        self.assertEqual(out2.status, Status.OK)
        self.assertEqual(box2.runners['estate'].calls, 1)
        self.assertEqual(box2.runners['rewards'].calls, 1)
        self.assertEqual(self.prog.status('estate'), RecordStatus.DONE)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.DONE)

    def test_survey_done_items_mark_ok_and_record_progress_without_running(self):
        trace = []
        events = []
        box = RecordingToolbox(
            trace,
            survey=StepResult(
                Status.OK,
                '体力 120/240 · 空闲行程 7/300 · 已完成：领取日常奖励、希尔伯特旅馆 · 跳过：咖啡工坊',
                data={
                    'stamina': 120,
                    'vouchers': 7,
                    'skip': {'coffee': '空闲行程 7 点，不足一局 20 点'},
                    'done': {
                        'rewards': '今天活跃度已满 100 且每日奖励已领完',
                        'hotel': '本周旅馆积分 3000/3000 且每周报酬已领完',
                    },
                },
            ),
            coffee=StepResult(Status.SKIPPED, '资源盘点：空闲行程 7 点，不足一局 20 点，今天不做'),
        )
        out = Engine(box, self.prog, events.append).run(
            make_cfg(('launch', 'survey', 'coffee', 'rewards', 'hotel'))
        )
        self.assertEqual(out.status, Status.OK)
        # 资源不足仍为 SKIPPED，不记为已完成
        self.assertEqual(out.results['coffee'].status, Status.SKIPPED)
        self.assertNotEqual(self.prog.status('coffee'), RecordStatus.DONE)
        self.assertFalse(self.prog.should_skip('coffee')[0])
        # survey 判定已完成的直接标 Status.OK 并写入 progress，且不执行 runner
        self.assertEqual(out.results['rewards'].status, Status.OK)
        self.assertIn('100', out.results['rewards'].message)
        self.assertEqual(out.results['hotel'].status, Status.OK)
        self.assertIn('3000/3000', out.results['hotel'].message)
        self.assertEqual(box.runners['rewards'].calls, 0)
        self.assertEqual(box.runners['hotel'].calls, 0)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.DONE)
        self.assertEqual(self.prog.status('hotel'), RecordStatus.DONE)
        step_ends = {e.step: e.result.status for e in events if e.kind == 'step_end' and e.result is not None}
        self.assertEqual(step_ends['rewards'], Status.OK)
        self.assertEqual(step_ends['hotel'], Status.OK)

        # force=True 时忽略 survey.done，强制重新跑
        box2 = RecordingToolbox(
            [],
            survey=StepResult(
                Status.OK,
                '体力 120/240',
                data={'skip': {}, 'done': {'rewards': '今天活跃度已满 100 且每日奖励已领完'}},
            ),
        )
        out2 = Engine(box2, self.prog, lambda e: None).run(make_cfg(('launch', 'survey', 'rewards')), force=True)
        self.assertEqual(out2.status, Status.OK)
        self.assertEqual(box2.runners['rewards'].calls, 1)


if __name__ == '__main__':
    unittest.main()
