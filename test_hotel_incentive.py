"""希尔伯特旅馆住宿激励（可选消耗精力领奖）的离线单元测试。"""
import unittest
from unittest.mock import patch

from dragon.catalog import BY_ID, defaults
from dragon.toolbox import hotel_cannot
from sph import pages
from sph.game import Stuck
from sph.hotel import sight
from sph.hotel.reach import GiveUp
from sph.steps import hotel, leaving
from test_sph import Fake, RULER, page, play, word


def incentive_words(energy: int | None = 180, *, single: bool = True, double: bool = True,
                    single_cost: str = 'x60', double_cost: str = 'x120', extra=()):
    words = [
        word('住宿激励', 380, 192, 120, 30),
        word('消耗精力获得住宿激励', 640, 360, 220, 30),
        word('放弃', 440, 506, 80, 30),
    ]
    if energy is not None:
        words.append(word(f'{energy}/240', 1120, 38, 100, 30))
    if single:
        words.append(word('单倍领取', 670, 506, 110, 30))
        if single_cost:
            words.append(word(single_cost, 670, 476, 60, 24))
    if double:
        words.append(word('双倍领取', 904, 506, 110, 30))
        if double_cost:
            words.append(word(double_cost, 904, 476, 70, 24))
    words.extend(extra)
    return words


def room_words(floor: str = '4/8', task: str = '选择一扇门进入下一个房间', extra=()):
    return [
        word('层级难度', 90, 170, 100, 24),
        word(floor, 55, 110, 60, 24),
        word(task, 140, 205, 220, 24),
        *extra,
    ]


def gained_words():
    return [word('获得奖励', 640, 160, 120, 30), word('点击空白处关闭', 640, 620, 180, 30)]


def done_words():
    return [word('退房离店', 640, 120, 140, 30), word('退出', 530, 660, 80, 30), word('重新挑战', 760, 660, 110, 30)]


class CatalogAndToolbox(unittest.TestCase):
    def test_catalog_params_and_spends(self):
        spec = BY_ID['hotel']
        self.assertEqual(spec.spends, '')
        self.assertNotIn('住宿激励不领', spec.hint)
        by_key = {p.key: p for p in spec.params}
        self.assertEqual((by_key['incentive'].kind, by_key['incentive'].default), ('bool', False))
        self.assertEqual((by_key['incentive_double'].kind, by_key['incentive_double'].default), ('bool', False))
        budget = by_key['incentive_budget']
        self.assertEqual((budget.kind, budget.default, budget.low, budget.high, budget.step), ('int', 60, 60, 240, 60))
        d = defaults('hotel')
        self.assertEqual((d['incentive'], d['incentive_double'], d['incentive_budget']), (False, False, 60))

    def test_hotel_cannot_validates_incentive_params(self):
        self.assertEqual(hotel_cannot(defaults('hotel')), '')
        for budget in (60, 120, 180, 240):
            self.assertEqual(hotel_cannot({'incentive': True, 'incentive_double': True, 'incentive_budget': budget}), '')
        for bad in (
            {'incentive': 'yes'},
            {'incentive': 1},
            {'incentive_double': 'no'},
            {'incentive_double': 0},
            {'incentive_budget': 0},
            {'incentive_budget': 30},
            {'incentive_budget': 90},
            {'incentive_budget': 300},
            {'incentive_budget': True},
            {'incentive_budget': '60'},
        ):
            with self.subTest(bad=bad):
                self.assertNotEqual(hotel_cannot(bad), '')


class RecognitionAndSight(unittest.TestCase):
    def test_recognize_hotel_incentive_beats_room_and_gained(self):
        p = page(*incentive_words(180, extra=[
            *room_words(),
            word('点击空白处关闭', 640, 620, 180, 30),
        ]))
        self.assertEqual(pages.recognize(p), 'hotel_incentive')
        self.assertEqual(leaving.owner('hotel_incentive'), 'hotel')

    def test_has_incentive_from_task_and_rows(self):
        self.assertTrue(sight.has_incentive(page(*room_words(extra=[word('消耗精力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())))
        self.assertTrue(sight.has_incentive(page(*room_words(extra=[word('消耗错力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())))
        self.assertTrue(sight.has_incentive(page(*room_words(extra=[word('住宿激励', 760, 390, 90, 24)]), image=RULER.copy())))
        self.assertTrue(sight.has_incentive(page(*room_words(extra=[word('住估激励', 760, 390, 90, 24)]), image=RULER.copy())))
        self.assertFalse(sight.has_incentive(page(*room_words(), image=RULER.copy())))

    def test_incentive_offers_validates_cost(self):
        p = page(*incentive_words(180))
        offers = hotel.incentive_offers(p)
        self.assertEqual(set(offers), {60, 120})
        p_mismatch = page(*incentive_words(180, single_cost='x90', double_cost='x120'))
        self.assertEqual(set(hotel.incentive_offers(p_mismatch)), {120})


class StayIncentive(unittest.TestCase):
    def make_world(self, energy: int | None = 180, *, start: str = 'incentive',
                   single: bool = True, double: bool = True):
        screens = {
            'incentive': lambda w: incentive_words(w.energy, single=single, double=double),
            'gained': gained_words(),
            'room': room_words(),
            'done': done_words(),
            'hall': [word('希尔伯特旅馆', 120, 35, 160, 30), word('层级', 820, 655, 80, 30)],
        }

        def pay(fee):
            def act(w):
                w.energy -= fee
                w.now = 'gained'
            return act

        rules = {
            ('incentive', '单倍领取'): pay(60),
            ('incentive', '双倍领取'): pay(120),
            ('incentive', hotel.INCENTIVE_CLOSE): 'room',
            ('gained', '点击空白处关闭'): 'room',
            ('done', '退出'): 'hall',
        }
        world = Fake(start, screens, rules)
        world.energy = energy
        return world

    def test_default_off_never_claims_and_closes_popup(self):
        world = self.make_world(180, start='incentive')
        game = play(world)
        stay = hotel.Stay(game, defaults('hotel'))
        stay.here = 4
        # 默认关闭时，房间里有住宿激励也不去领
        p = page(*room_words(extra=[word('消耗精力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())
        self.assertFalse(stay.maybe_claim_incentive(p))
        # play() 遇到弹窗直接点 × 关掉
        world.rules[('incentive', hotel.INCENTIVE_CLOSE)] = 'done'
        stay.play()
        self.assertEqual(world.energy, 180)
        self.assertEqual(game.spent.get('energy', 0), 0)
        self.assertIn(('incentive', hotel.INCENTIVE_CLOSE), world.trace)
        self.assertNotIn(('incentive', '单倍领取'), world.trace)
        self.assertNotIn(('incentive', '双倍领取'), world.trace)

    def test_single_claim_spends_60_and_records_done(self):
        world = self.make_world(180)
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': False, 'incentive_budget': 60})
        stay.here = 4
        stay.claim_incentive()
        self.assertEqual(world.now, 'room')
        self.assertEqual(world.energy, 120)
        self.assertEqual(game.spent.get('energy'), 60)
        self.assertEqual(game.pending, {})
        self.assertEqual(stay.incentive_spent, 60)
        self.assertIn(4, stay.incentive_done)
        self.assertTrue(stay.incentive_exhausted)

    def test_double_claim_spends_120_when_budget_and_energy_allow(self):
        world = self.make_world(180)
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': True, 'incentive_budget': 120})
        stay.here = 8
        stay.claim_incentive()
        self.assertEqual(world.now, 'room')
        self.assertEqual(world.energy, 60)
        self.assertEqual(game.spent.get('energy'), 120)
        self.assertEqual(stay.incentive_spent, 120)
        self.assertTrue(stay.incentive_exhausted)

    def test_double_falls_back_to_single_when_budget_or_energy_is_60_to_119(self):
        for energy, budget in ((180, 60), (90, 180)):
            with self.subTest(energy=energy, budget=budget):
                world = self.make_world(energy)
                game = play(world)
                stay = hotel.Stay(game, {'incentive': True, 'incentive_double': True, 'incentive_budget': budget})
                stay.here = 4
                stay.claim_incentive()
                self.assertEqual(world.energy, energy - 60)
                self.assertEqual(game.spent.get('energy'), 60)
                self.assertEqual(stay.incentive_spent, 60)
                self.assertTrue(stay.incentive_exhausted)

    def test_budget_limit_across_multiple_floors(self):
        world = self.make_world(200)
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': False, 'incentive_budget': 120})
        # 第 4 间领 60
        stay.here = 4
        stay.claim_incentive()
        self.assertEqual((stay.incentive_spent, stay.incentive_exhausted), (60, False))
        # 第 8 间再领 60，达到上限 120
        world.now = 'incentive'
        stay.here = 8
        stay.claim_incentive()
        self.assertEqual((stay.incentive_spent, stay.incentive_exhausted, game.spent.get('energy')), (120, True, 120))
        # 第 12 间不再走近宝箱
        stay.here = 12
        p = page(*room_words(floor='12/12', extra=[word('消耗精力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())
        with patch.object(stay.reach, 'to') as reach_to:
            self.assertFalse(stay.maybe_claim_incentive(p))
            reach_to.assert_not_called()

    def test_low_energy_closes_safely_and_marks_exhausted(self):
        world = self.make_world(40)
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': True, 'incentive_budget': 120})
        stay.here = 4
        stay.claim_incentive()
        self.assertEqual(world.now, 'room')
        self.assertEqual(world.energy, 40)
        self.assertEqual(game.spent.get('energy', 0), 0)
        self.assertEqual(game.pending, {})
        self.assertTrue(stay.incentive_exhausted)
        self.assertIn(4, stay.incentive_done)
        self.assertIn(('incentive', hotel.INCENTIVE_CLOSE), world.trace)

    def test_unreadable_energy_closes_safely_without_spending(self):
        world = self.make_world(None)
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': False, 'incentive_budget': 60})
        stay.here = 4
        with patch.object(hotel, 'twice', return_value=None):
            stay.claim_incentive()
        self.assertEqual(world.now, 'room')
        self.assertEqual(game.spent.get('energy', 0), 0)
        self.assertIn(4, stay.incentive_done)
        self.assertIn(('incentive', hotel.INCENTIVE_CLOSE), world.trace)

    def test_give_up_walking_skips_without_redo(self):
        world = self.make_world(180, start='room')
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': False, 'incentive_budget': 60})
        stay.here, stay.total = 5, 8
        p = page(*room_words(floor='5/8', extra=[word('消耗精力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())
        with patch.object(stay.reach, 'to', side_effect=GiveUp('没找到住宿激励')), \
                patch.object(stay, 'redo') as redo, \
                patch.object(stay.crossing, 'go', return_value=True) as go:
            stay.room(p)
            redo.assert_not_called()
            go.assert_called_once()
        self.assertIn(5, stay.incentive_done)

    def test_leave_room_claims_incentive_before_checkout(self):
        world = self.make_world(180, start='incentive')
        game = play(world)
        stay = hotel.Stay(game, {'incentive': True, 'incentive_double': False, 'incentive_budget': 60})
        stay.here, stay.total = 8, 8
        p = page(*room_words(floor='8/8', task='交互后结算本局',
                             extra=[word('消耗精力换取奖励', 160, 245, 200, 24)]), image=RULER.copy())
        with patch.object(stay.reach, 'to') as reach_to, \
                patch.object(stay.reach, 'press') as reach_press, \
                patch.object(stay, 'visit') as visit:
            stay.room(p)
            reach_to.assert_called_once_with('住宿激励', '住宿激励', seconds=45.)
            reach_press.assert_called_once_with('住宿激励')
            visit.assert_not_called()
        self.assertEqual(game.spent.get('energy'), 60)
        self.assertIn(8, stay.incentive_done)


class LeavingProtection(unittest.TestCase):
    def test_finish_refuses_to_decide_on_hotel_incentive(self):
        world = Fake('incentive', {'incentive': incentive_words(180)}, {})
        game = play(world)
        with self.assertRaises(Stuck) as ctx:
            leaving.finish(game, 'hotel', defaults('hotel'), None)
        self.assertIn('住宿激励', str(ctx.exception))
        self.assertEqual(world.trace, [])


if __name__ == '__main__':
    unittest.main()
