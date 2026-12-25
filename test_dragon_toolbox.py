"""一条龙的工具箱：每一步接上 sph 的任务，离开没做完的页面，重试，资源盘点。用只有文字的假游戏，不碰真窗口。"""
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dragon import evidence, paths, stamina, store, toolbox
from dragon.catalog import BY_ID, STEPS, defaults
from dragon.contracts import Env, QueueConfig, QueueItem, RunContext, Status, StepResult
from dragon.engine import Engine
from dragon.runlog import RunLog
from sph.game import NeedUser, Stopped, Stuck
from sph.steps import leaving
from sph.steps.survey import Found
from test_sph import WORLD, Fake, HotelWorld, VineWorld, page, play, word


class BoxTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, 'STATE', self.root / 'state'))
        self.enterContext(patch.object(evidence, 'FAIL', self.root / 'fail'))
        self.bring_front = self.enterContext(patch('sph.game.window.bring_front', return_value=True))

    def box(self, world, env=Env()):
        box = toolbox.RealToolbox(env, lambda ctx, **how: play(world, ctx))
        box.prepare(QueueConfig([QueueItem(s.id, True, defaults(s.id)) for s in STEPS]))
        return box

    def work(self, box, step, work):
        """把某一步真正做事的部分换掉。"""
        box.runners[step].work = work
        return box.runners[step]


class NoGame(BoxTest):
    def test_every_step_has_a_runner(self):
        self.assertEqual(set(toolbox.build(Env()).runners), set(BY_ID))

    def test_no_game_means_quick_fatal_failure(self):
        box = toolbox.build(Env())
        begin = time.monotonic()
        with patch('sph.game.window.find_game', return_value=0):
            res = box.world.go_home(RunContext())
            self.assertEqual((res.status, res.fatal), (Status.FAILED, True))
            for spec in STEPS:
                if spec.id == 'launch':     # 它会真的去开启动器
                    continue
                with self.subTest(spec.id):
                    res = box.runners[spec.id].run(RunContext(), defaults(spec.id))
                    self.assertEqual((res.status, res.fatal), (Status.FAILED, True), res.message)
                    self.assertIn('游戏', res.message)
        self.assertLess(time.monotonic() - begin, 5)

    def test_queue_stops_and_marks_failure_last(self):
        box = toolbox.build(Env())
        log = RunLog(self.root)
        cfg = QueueConfig([QueueItem('estate'), QueueItem('rewards')], close_game=True)
        with patch('sph.game.window.find_game', return_value=0):
            out = Engine(box, store.Progress(self.root), log).run(cfg)
        log.finish(out)
        self.assertEqual(list(out.results), ['estate'])
        self.assertIn('[SP_FAIL]', log.path.read_text(encoding='utf-8').splitlines()[-1])
        self.assertFalse((self.root / 'progress.json').exists())

    def test_closing_the_game_waits_and_can_be_cancelled(self):
        world = toolbox.build(Env()).world
        with patch.object(toolbox.window, 'close') as close, patch.object(toolbox.window, 'find_game') as find:
            find.side_effect = [7, 7, 0]
            self.assertEqual(world.close_game(RunContext()).status, Status.OK)
            close.assert_called_once_with(7)
            find.side_effect = None
            find.return_value = 7
            ctx = RunContext()
            ctx.stop.set()
            self.assertEqual(world.close_game(ctx).status, Status.STOPPED)
            with patch.object(toolbox, 'CLOSE_WAIT', .01):
                self.assertEqual(world.close_game(RunContext()).status, Status.FAILED)


class Settings(BoxTest):
    def test_missing_settings_use_defaults_and_fight_habits_come_from_the_settings_page(self):
        box = self.box(Fake('world', {'world': WORLD}, {}), Env(guard=False))
        got = {}
        self.work(box, 'training', None)
        box.runners['training'] = box.step('training', lambda game, params: got.update(params) or '好了')
        self.assertEqual(box.runners['training'].run(RunContext(), {'reserve': 60}).status, Status.OK)
        self.assertEqual((got['reserve'], got['guard'], got['dodge'], got['double']),
                         (60, False, True, defaults('training')['double']))

    def test_release_lets_go_of_the_keys(self):
        box = self.box(Fake('world', {'world': WORLD}, {}))

        def hold(game, params):
            game.keep('w')
            box.release()
            return '松开' if ('w', False) in game.hands.port.log else '还按着'
        self.assertEqual(self.work(box, 'estate', hold).run(RunContext(), {}).message, '松开')

    def test_starting_step_or_go_home_or_launch_brings_game_to_front(self):
        from sph.steps import launch as launch_step

        box = self.box(Fake('world', {'world': WORLD}, {}))
        self.bring_front.reset_mock()
        self.assertEqual(box.step('estate', lambda game, params: '好了').run(RunContext(), {}).status, Status.OK)
        self.bring_front.assert_called_with(1)

        self.bring_front.reset_mock()
        self.assertEqual(box.world.go_home(RunContext()).status, Status.OK)
        self.bring_front.assert_called_with(1)

        # launch 在游戏已开着或经启动器打开后都会把游戏切到前台（不限最小化）
        for already in (True, False):
            with self.subTest(already=already):
                game = play(Fake('world', {'world': WORLD}, {}))
                calls = []
                game.show = lambda only_minimized=False: calls.append((game.hwnd, only_minimized))
                desk_state = {'hwnd': 9 if already else 0}

                class _Desk:
                    def game(self): return desk_state['hwnd']
                    def all_games(self): return [desk_state['hwnd']] if desk_state['hwnd'] else []
                    def reachable(self, _h): return True
                    def launcher(self): return 0
                    def open_launcher(self): desk_state['hwnd'] = 9
                    def view(self, _g):
                        v = play(Fake('world', {'world': WORLD}, {}))
                        return v

                self.assertIn('大世界', launch_step.run(game, desk=_Desk()))
                self.assertEqual(calls, [(9, False)])


class Retry(BoxTest):
    def setUp(self):
        super().setUp()
        self.world = Fake('world', {'world': WORLD}, {})
        self.box_, self.tries = self.box(self.world), 0

    def attempt(self, *errors, step='estate', before=None):
        errors = list(errors)

        def work(game, params):
            self.tries += 1
            game.look()
            if before:
                before(game)
            if errors:
                raise errors.pop(0)
            return '好了'
        ctx = RunContext()
        return self.work(self.box_, step, work).run(ctx, {}), ctx

    def test_one_failure_is_tried_again_from_the_world(self):
        done, _ = self.attempt(Stuck('没找到按钮'))
        self.assertEqual((done.status, self.tries), (Status.OK, 2))
        self.assertEqual(len(list((self.root / 'fail').glob('*-estate.jpg'))), 1)     # 第一次的截图也留着

    def test_second_failure_is_final(self):
        done, _ = self.attempt(Stuck('没找到按钮'), Stuck('还是没找到'), Stuck('不该有第三次'))
        self.assertEqual((done.status, done.message, self.tries), (Status.FAILED, '还是没找到', 2))

    def test_never_repeats_what_the_user_must_fix_or_what_may_have_been_paid(self):
        done, _ = self.attempt(NeedUser('请登录'))
        self.assertEqual((done.fatal, self.tries), (True, 1))
        self.tries = 0
        done, _ = self.attempt(Stuck('没看到结果'), before=lambda game: game.promise('leisure', 20))
        self.assertEqual((done.uncertain, self.tries), (True, 1))

    def test_stop_is_not_a_failure(self):
        done, _ = self.attempt(Stopped())
        self.assertEqual((done.status, self.tries), (Status.STOPPED, 1))

    def test_second_try_knows_what_the_first_one_spent(self):
        seen = []

        def before(game):
            seen.append(game.earlier.get('energy', 0))
            if len(seen) == 1:
                game.paid('energy', 60)
        done, _ = self.attempt(Stuck('没找到按钮'), before=before)
        self.assertEqual((seen, done.data), ([0, 60], {'energy': 60}))


class GoHome(BoxTest):
    def test_already_home(self):
        self.assertEqual(self.box(Fake('world', {'world': WORLD}, {})).world.go_home(RunContext()).status, Status.OK)

    def test_unfinished_page_is_left_for_the_step_that_owns_it(self):
        world = VineWorld(start='table')
        box = self.box(world)
        box.world.upcoming = 'vine'
        done = box.world.go_home(RunContext())
        self.assertEqual((done.status, world.now, world.trace), (Status.OK, 'table', []))
        self.assertIn('红藤', done.message)

    def test_vine_table_is_left_with_the_saving_button(self):
        world = VineWorld(start='table')
        world.screens['pause'] = [word('暂停中', 90, 60), word('继续', 115, 538), word('暂时离开', 135, 597), word('认输', 135, 656)]
        world.screens['ask'] = [word('中途退出', 639, 276), word('中途退出会保留当前进度,是否退出?', 634, 349, 300),
                                word('取消', 526, 426), word('确认', 754, 426)]
        world.rules.update({('table', 'esc'): 'pause', ('pause', '暂时离开'): 'ask', ('ask', '确认'): 'saved', ('saved', 'esc'): 'rival'})
        self.assertEqual(self.box(world).world.go_home(RunContext()).status, Status.OK)
        self.assertEqual((world.now, world.games, world.count('认输')), ('world', 0, 0))

    def test_unclaimed_vine_reward_follows_the_setting(self):
        for claim, idle in ((False, 50), (True, 45)):
            with self.subTest(claim=claim):
                world = VineWorld(start='win_bill')
                box = self.box(world)
                item, = (i for i in box.queue.items if i.id == 'vine')
                item.params.update(claim=claim, budget=5)
                ctx = RunContext()
                done = box.world.go_home(ctx)
                self.assertEqual((done.status, world.now, world.idle), (Status.OK, 'world', idle), done.message)
                self.assertEqual(world.games, 0)            # 只收尾，不再开新局
                self.assertEqual(ctx.partial.get('vine', {}).get('leisure', 0), 50 - idle)

    def test_hotel_room_is_left_with_progress_kept(self):
        world = HotelWorld(start='room')
        world.rules[('saved', (1236, 41))] = 'hall'
        self.assertEqual(self.box(world).world.go_home(RunContext()).status, Status.OK)
        self.assertEqual((world.now, world.count('保留进度'), world.count('退出战斗')), ('world', 1, 0))

    def test_page_that_cannot_be_left_safely_waits_for_the_user(self):
        world = Fake('lost', HotelWorld().screens, {})
        done = self.box(world).world.go_home(RunContext())
        self.assertEqual(done.status, Status.FAILED)
        self.assertIn('旅馆', done.message)
        self.assertEqual(world.trace, [])

    def test_hotel_pick_pauses_and_keeps_progress_when_esc_works(self):
        world = HotelWorld(start='pick')
        world.rules[('pick', 'esc')] = 'pause'
        world.rules[('saved', (1236, 41))] = 'hall'
        done = self.box(world).world.go_home(RunContext())
        self.assertEqual(done.status, Status.OK, done.message)
        self.assertEqual((world.now, world.count('保留进度')), ('world', 1))

    def test_hotel_pick_fails_safely_when_esc_cannot_pause(self):
        world = Fake('pick', HotelWorld().screens, {})
        done = self.box(world).world.go_home(RunContext())
        self.assertEqual(done.status, Status.FAILED)
        self.assertIn('旅馆', done.message)
        self.assertTrue(all(act == 'esc' for _, act in world.trace))

    def test_hotel_card_closes_popup_then_leaves_safely(self):
        world = HotelWorld(start='card')
        world.screens['card'] = [word('获得礼宾卡', 642, 38), word('点击空白处关闭', 640, 660, 160)]
        world.rules[('card', '点击空白处关闭')] = 'room'
        world.rules[('saved', (1236, 41))] = 'hall'
        done = self.box(world).world.go_home(RunContext())
        self.assertEqual(done.status, Status.OK, done.message)
        self.assertEqual((world.now, world.count('点击空白处关闭'), world.count('保留进度')), ('world', 1, 1))

    def test_owners(self):
        self.assertEqual([leaving.owner(p) for p in ('vine_table', 'cafe_bill', 'hotel_room', 'world', 'hotel_hall', '')],
                         ['vine', 'coffee', 'hotel', '', '', ''])


class SurveyStep(BoxTest):
    def look(self, found, **training):
        box = self.box(Fake('world', {'world': WORLD}, {}))
        item, = (i for i in box.queue.items if i.id == 'training')
        item.params.update(training)
        with patch.object(toolbox.survey, 'look_over', return_value=found) as look:
            ctx = RunContext()
            return box.runners['survey'].run(ctx, {}), look.call_args.args[1:], box.account(), ctx

    def test_numbers_are_kept_and_today_is_planned(self):
        done, _, account, _ = self.look(Found(energy=120, idle=7, weekly_left=1, hotel_points=2000))
        self.assertEqual(done.status, Status.OK)
        self.assertEqual((done.data['stamina'], done.data['vouchers']), (120, 7))
        self.assertIn('coffee', done.data['skip'])
        self.assertEqual(done.data['done'], {})
        self.assertEqual((account.seen('stamina')[0], account.weekly_done(), account.hotel_points()), (120, 2, 2000))

    def test_already_completed_items_go_to_survey_done_not_skip(self):
        box = self.box(Fake('world', {'world': WORLD}, {}))
        box.account().set_hotel_points(stamina.HOTEL_LIMIT)
        box.account().set_hotel_claimed()
        found = Found(energy=120, idle=40, score=120, roam_claimed=True)
        with patch.object(toolbox.survey, 'look_over', return_value=found):
            res = box.runners['survey'].run(RunContext(), {})
        self.assertEqual(res.status, Status.OK)
        self.assertIn('rewards', res.data['done'])
        self.assertIn('hotel', res.data['done'])
        self.assertNotIn('rewards', res.data['skip'])
        self.assertNotIn('hotel', res.data['skip'])
        self.assertIn('已完成：', res.message)

    def test_planned_skip_reaches_the_step(self):
        done, _, _, ctx = self.look(Found(energy=120, idle=7))
        ctx.today['survey'] = done.data
        box = self.box(Fake('world', {'world': WORLD}, {}))
        self.assertEqual(box.runners['coffee'].run(ctx, defaults('coffee')).status, Status.SKIPPED)

    def test_nothing_read_is_a_failure(self):
        done, _, account, _ = self.look(Found())
        self.assertEqual((done.status, done.fatal), (Status.FAILED, False))
        self.assertIsNone(account.seen('stamina'))

    def test_only_opens_the_pages_that_are_still_useful(self):
        name = defaults('training')['weekly_name']
        with patch.object(stamina.Account, 'today', return_value=4):
            self.assertEqual(self.look(Found(energy=9))[1], (name, True))
            self.assertEqual(self.look(Found(energy=9), weekly=False)[1], ('', True))
            self.assertEqual(self.look(Found(energy=9), weekly_from=5)[1], ('', True))
            self.look(Found(energy=9, weekly_left=0, hotel_points=3000))
            self.assertEqual(self.look(Found(energy=9))[1], ('', False))


class HotelStep(BoxTest):
    def run_with(self, **facts):
        box = self.box(HotelWorld())

        def pretend(game, params):
            game.facts.update(facts)
            return '打完'
        with patch.object(toolbox.hotel, 'run', side_effect=pretend) as run:
            return box.runners['hotel'].run(RunContext(), defaults('hotel')), run.called, box.account()

    def test_points_are_remembered_and_full_weeks_are_skipped(self):
        done, called, account = self.run_with(hotel_points=3000)
        self.assertEqual((done.status, called, account.hotel_points()), (Status.OK, True, 3000))
        self.assertTrue(self.run_with(hotel_points=3000, hotel_claimed=True)[1])       # 还没领过，要再去
        done, called, _ = self.run_with()
        self.assertEqual((done.status, called), (Status.SKIPPED, False))


if __name__ == '__main__':
    unittest.main()
