"""看门狗（StepPolicy / StuckDetector / plan_from）、reward_check 与 rewards/estate partial 标记测试。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

import numpy as np

from dragon.contracts import RecordStatus, RunContext, Status, StepResult
from dragon.reward_check import RewardObservation, judge_estate, judge_rewards, reconcile
from dragon.store import Progress
from dragon.watchdog import StepPolicy, StuckDetector, StuckError, fingerprint, plan_from
from sph.game import Game
from sph.hands import Hands
from sph.reading import Word
from sph.steps import estate, rewards

BJ = timezone(timedelta(hours=8))


class StepPolicyTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        p = StepPolicy()
        self.assertEqual(p.on_fail, 'continue')
        self.assertEqual(p.max_retries, 1)
        self.assertIsNone(p.timeout_min)
        self.assertEqual(p.effective_retries(), 1)

        with self.assertRaises(ValueError):
            StepPolicy(on_fail='explode')

    def test_spends_resource_forces_zero_retries(self):
        p = StepPolicy(on_fail='continue', max_retries=3, spends_resource=True)
        self.assertEqual(p.effective_retries(), 0)


class StuckDetectorTest(unittest.TestCase):
    def test_fingerprint_shape_and_ignore_mask(self):
        a = np.full((180, 320, 3), 100, dtype=np.uint8)
        b = a.copy()
        b[0:36, 0:64] = 250  # 仅左上角变化
        fp_a = fingerprint(a)
        fp_b = fingerprint(b)
        self.assertEqual(fp_a.shape, (18, 32))
        self.assertGreater(float(np.abs(fp_a - fp_b).mean()), 2.0)

        # 遮住左上角后指纹完全一致
        fp_a_ign = fingerprint(a, ignore=((0.0, 0.0, 0.25, 0.25),))
        fp_b_ign = fingerprint(b, ignore=((0.0, 0.0, 0.25, 0.25),))
        self.assertEqual(float(np.abs(fp_a_ign - fp_b_ign).mean()), 0.0)

    def test_static_frames_raise_stuck_error_after_window(self):
        clock = [0.0]
        det = StuckDetector(window_s=30.0, diff_threshold=2.0, now=lambda: clock[0])
        frame = np.full((90, 160, 3), 80, dtype=np.uint8)
        almost_same = np.full((90, 160, 3), 81, dtype=np.uint8)  # 平均差 1.0 < 2.0

        self.assertEqual(det.feed_frame(frame), 0.0)
        clock[0] = 20.0
        self.assertAlmostEqual(det.feed_frame(almost_same), 20.0)
        clock[0] = 30.0
        with self.assertRaises(StuckError):
            det.feed_frame(almost_same)

    def test_changed_frame_resets_visual_timer(self):
        clock = [0.0]
        det = StuckDetector(window_s=30.0, diff_threshold=2.0, now=lambda: clock[0])
        f1 = np.full((90, 160, 3), 80, dtype=np.uint8)
        f2 = np.full((90, 160, 3), 90, dtype=np.uint8)

        det.feed_frame(f1)
        clock[0] = 25.0
        self.assertEqual(det.feed_frame(f2), 0.0)
        clock[0] = 50.0
        self.assertAlmostEqual(det.feed_frame(f2), 25.0)

    def test_disabled_window_never_raises_on_static_frames(self):
        clock = [0.0]
        det = StuckDetector(window_s=0.0, now=lambda: clock[0])
        frame = np.zeros((36, 64), dtype=np.uint8)
        det.feed_frame(frame)
        clock[0] = 9999.0
        self.assertAlmostEqual(det.feed_frame(frame), 9999.0)

    def test_same_target_click_cap_raises_on_12th_click(self):
        det = StuckDetector(same_click_limit=12, click_tolerance=12)
        for i in range(11):
            det.record_click((500 + (i % 5), 300))  # 容差内视为同一目标
        with self.assertRaises(StuckError):
            det.record_click((502, 301))

    def test_alternating_two_targets_raises_after_6x_each(self):
        det = StuckDetector(same_click_limit=12, alt_click_limit=6)
        for _ in range(5):
            det.record_click('确定')
            det.record_click('取消')
        det.record_click('确定')
        with self.assertRaises(StuckError):
            det.record_click('取消')

    def test_third_target_breaks_alternating_pattern(self):
        det = StuckDetector(same_click_limit=12, alt_click_limit=6)
        for _ in range(5):
            det.record_click('A')
            det.record_click('B')
        det.record_click('C')
        for _ in range(5):
            det.record_click('A')
            det.record_click('B')
        # 尚未连续交替 6x2 次
        det.record_click('A')


class PlanFromTest(unittest.TestCase):
    def test_plan_from_keeps_launch_and_slices_from_target(self):
        ids = ['launch', 'survey', 'training', 'estate', 'rewards']
        plan = plan_from(ids, 'estate', key=lambda x: x, always_run=('launch',))
        self.assertEqual(
            plan,
            [('launch', True), ('survey', False), ('training', False), ('estate', True), ('rewards', True)],
        )

    def test_plan_from_unknown_raises(self):
        with self.assertRaises(ValueError):
            plan_from(['launch', 'estate'], 'no_such', key=lambda x: x)


class RewardCheckTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.clock = [datetime(2026, 12, 25, 22, 0, tzinfo=BJ)]
        self.prog = Progress(self.state, reset_hour=5, now=lambda: self.clock[0])

    def test_judges(self):
        self.assertEqual(judge_rewards(None)[0], RecordStatus.RETRY)
        self.assertEqual(judge_rewards(80)[0], RecordStatus.PARTIAL)
        self.assertEqual(judge_rewards(100)[0], RecordStatus.DONE)
        self.assertEqual(judge_rewards(160)[0], RecordStatus.DONE)

        self.assertEqual(judge_estate(True)[0], RecordStatus.PARTIAL)
        self.assertEqual(judge_estate(False, total=3, finished=2)[0], RecordStatus.PARTIAL)
        self.assertEqual(judge_estate(False, total=3, finished=3, redispatched=False)[0], RecordStatus.PARTIAL)
        self.assertEqual(judge_estate(False, total=3, finished=3, redispatched=True)[0], RecordStatus.DONE)

    def test_reconcile_only_downgrades_done_and_never_upgrades(self):
        self.prog.put('rewards', StepResult(Status.OK, '领了 2 次奖励'))
        self.prog.put('estate', StepResult(Status.OK, '已收地产收益，已重新派遣'))
        results = {
            'rewards': StepResult(Status.OK, '领了 2 次奖励'),
            'estate': StepResult(Status.OK, '已收地产收益，已重新派遣'),
        }
        msgs = reconcile(
            self.prog,
            RewardObservation(activity=80, activity_checked=True, estate_in_progress=True),
            results,
        )
        self.assertEqual(len(msgs), 2)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.PARTIAL)
        self.assertEqual(self.prog.status('estate'), RecordStatus.PARTIAL)
        self.assertEqual(results['rewards'].status, Status.PARTIAL)
        self.assertEqual(results['estate'].status, Status.PARTIAL)

        # 绝不升级：即使复核看到 100 活跃和已完成协助，也不能把 partial 升级成 done
        msgs2 = reconcile(
            self.prog,
            RewardObservation(activity=100, activity_checked=True, estate_in_progress=False,
                              assist_total=3, assist_finished=3, assist_redispatched=True),
            results,
        )
        self.assertEqual(msgs2, [])
        self.assertEqual(self.prog.status('rewards'), RecordStatus.PARTIAL)
        self.assertEqual(self.prog.status('estate'), RecordStatus.PARTIAL)

    def test_reconcile_downgrades_unread_activity_and_mail_red_dot_to_retry(self):
        self.prog.put('rewards', StepResult(Status.OK, '领完'))
        msgs = reconcile(self.prog, RewardObservation(activity=None, activity_checked=True))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.RETRY)

        self.prog.put('rewards', StepResult(Status.OK, '领完'))
        msgs2 = reconcile(self.prog, RewardObservation(activity=100, activity_checked=True, mail_red_dot=True))
        self.assertEqual(len(msgs2), 1)
        self.assertEqual(self.prog.status('rewards'), RecordStatus.RETRY)


class RewardsAndEstatePartialMarkTest(unittest.TestCase):
    def _make_game(self, world, ctx):
        def word(text, x, y, w=60, h=20):
            return Word(text, (x - w // 2, y - h // 2, x + w // 2, y + h // 2))

        class Port:
            def __init__(self): self.at = (0, 0)
            def key(self, name, down):
                if down:
                    world.key(name)
            def button(self, name, down):
                if down:
                    world.click(*self.at) if name == 'left' else world.key(name)
            def turn(self, dx, dy): pass
            def wheel(self, n): pass
            def move(self, x, y): self.at = (x, y)
            def where(self): return self.at
            def ready(self, hwnd): return True
            def origin(self, hwnd): return 0, 0

        class Cam:
            def shoot(self, hwnd, newer_than=0., timeout=1.):
                return np.zeros((720, 1280, 3), np.uint8), time.monotonic()
            def close(self): pass

        game = Game(ctx, Cam(), Hands(Port()), lambda _img: list(world.words()), lambda: 1)
        game.pause_for = lambda s: Game.pause_for(game, min(s, .001))
        game.hands.sleep = game.pause_for
        orig_wait = game.wait
        game.wait = lambda test, seconds=8., every=.25: orig_wait(test, min(seconds, .02), .001)
        return game, word

    def test_rewards_below_100_marks_partial_and_100_does_not(self):
        def w(text, x, y, ww=60, hh=20):
            return Word(text, (x - ww // 2, y - hh // 2, x + ww // 2, y + hh // 2))

        for score, want_partial in ((80, True), (100, False)):
            with self.subTest(score=score):
                class MiniWorld:
                    def __init__(self):
                        self.now = 'world'
                    def words(self):
                        return {
                            'world': [w('功能轮盘Tab', 1200, 690), w('缓行Ctrl', 1214, 663)],
                            'menu': [w('脱离卡死', 1000, 440), w('侦探行令', 980, 310), w('地产', 905, 385)],
                            'trials': [w('待办事项', 96, 31), w('历练', 90, 52), w('城中漫游', 250, 159)],
                            'roam': [w('待办事项', 96, 31), w('城中漫游', 104, 52), w(str(score), 250, 543)],
                            'chron': [w('侦探行令', 97, 32), w('纪事', 90, 55)],
                            'record': [w('侦探行令', 97, 32), w('行录', 90, 55)],
                        }[self.now]
                    def key(self, name):
                        self.now = {
                            ('world', 'f2'): 'trials', ('roam', 'esc'): 'world',
                            ('world', 'esc'): 'menu', ('chron', 'esc'): 'menu',
                            ('record', 'esc'): 'menu', ('menu', 'esc'): 'world',
                        }.get((self.now, name), self.now)
                    def click(self, x, y):
                        hit = next((x_.text for x_ in self.words() if x_.box[0] <= x <= x_.box[2] and x_.box[1] <= y <= x_.box[3]), (x, y))
                        self.now = {
                            ('trials', '城中漫游'): 'roam',
                            ('menu', '侦探行令'): 'record',
                            ('record', (592, 42)): 'chron',
                            ('chron', (531, 42)): 'record',
                        }.get((self.now, hit), self.now)

                ctx = RunContext()
                game, _ = self._make_game(MiniWorld(), ctx)
                text = rewards.run(game, {'mail': False})
                self.assertIsInstance(text, str)
                self.assertEqual(game.facts.get('activity'), score)
                self.assertEqual('rewards' in ctx.partial_marks, want_partial)

    def test_estate_in_progress_marks_partial(self):
        def w(text, x, y, ww=60, hh=20):
            return Word(text, (x - ww // 2, y - hh // 2, x + ww // 2, y + hh // 2))

        class MiniEstateWorld:
            def __init__(self):
                self.now = 'world'
            def words(self):
                return {
                    'world': [w('功能轮盘Tab', 1200, 690), w('缓行Ctrl', 1214, 663)],
                    'menu': [w('脱离卡死', 1000, 440), w('地产', 905, 385)],
                    'estate': [w('城市地产', 100, 40), w('1/3', 1100, 120)],
                    'help': [w('城中协助', 400, 60), w('召回', 1000, 650)],
                }[self.now]
            def key(self, name):
                self.now = {
                    ('world', 'esc'): 'menu', ('help', 'esc'): 'estate',
                    ('estate', 'esc'): 'menu', ('menu', 'esc'): 'world',
                }.get((self.now, name), self.now)
            def click(self, x, y):
                hit = next((x_.text for x_ in self.words() if x_.box[0] <= x <= x_.box[2] and x_.box[1] <= y <= x_.box[3]), (x, y))
                self.now = {
                    ('menu', '地产'): 'estate',
                    ('estate', '1/3'): 'help',
                }.get((self.now, hit), self.now)

        ctx = RunContext()
        game, _ = self._make_game(MiniEstateWorld(), ctx)
        text = estate.run(game, {})
        self.assertIn('不用重新派遣', text)
        self.assertTrue(game.facts.get('estate_in_progress'))
        self.assertIn('estate', ctx.partial_marks)


class NoPySide6Test(unittest.TestCase):
    def test_watchdog_and_reward_check_do_not_import_pyside6(self):
        code = (
            'import sys, dragon.watchdog, dragon.reward_check; '
            'assert not any(k.startswith("PySide6") for k in sys.modules)'
        )
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


if __name__ == '__main__':
    unittest.main()
