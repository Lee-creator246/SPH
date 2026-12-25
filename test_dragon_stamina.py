"""清体力：保留体力、周本优先周本每周计数和今日计划（dragon/stamina.py）。"""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from dragon import stamina
from sph.steps.survey import Found, Task


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class WeeklyCountTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.now = utc('2026-12-17T12:00:00')        # 北京时间周四 20:00

    def count(self):
        return stamina.WeeklyCount(self.folder, 5, now=lambda: self.now)

    def test_counts_up_to_three_and_resets_next_week(self):
        week = self.count()
        self.assertEqual((week.done(), week.today()), (0, 4))
        self.assertEqual(week.add(2), 2)
        self.assertEqual(week.add(5), 3)
        self.now = utc('2026-12-20T20:59:00')         # 北京时间周一 04:59，还算上一周
        self.assertEqual(self.count().done(), 3)
        self.now = utc('2026-12-20T21:00:00')         # 北京时间周一 05:00，新的一周
        self.assertEqual((self.count().done(), self.count().today()), (0, 1))

    def test_broken_file_means_zero(self):
        (self.folder / 'account.json').write_text('{坏了', encoding='utf-8')
        self.assertEqual(self.count().done(), 0)
        (self.folder / 'account.json').write_text(
            json.dumps({'weekly': {'week': '2026-W51', 'done': 9}}), encoding='utf-8')
        self.assertEqual(self.count().done(), 0)

    def test_old_weekly_file_is_carried_over_but_not_written(self):
        old = self.folder / 'weekly.json'
        old.write_text(json.dumps({'week': '2026-W51', 'done': 2}), encoding='utf-8')
        self.assertEqual(self.count().done(), 2)
        self.assertEqual(self.count().add(1), 3)
        self.assertEqual(json.loads(old.read_text(encoding='utf-8'))['done'], 2)
        self.assertEqual(json.loads((self.folder / 'account.json').read_text(encoding='utf-8'))['weekly']['done'], 3)

    def test_count_seen_in_game_wins(self):
        week = self.count()
        week.add(1)
        self.assertEqual(week.set_left(0), 3)
        self.assertTrue(week.account.weekly_from_game())
        self.assertEqual(week.set_left(2), 1)

    def test_stamina_and_vouchers_are_kept_without_touching_weekly(self):
        acc = stamina.Account(self.folder, 5, now=lambda: self.now)
        self.count().add(2)
        acc.note('stamina', 102)
        acc.note('vouchers', 7)
        acc.note('vouchers', -1)            # 读错的值不记
        acc.note('uid', 123)                # 只记这两样
        self.assertEqual(acc.seen('stamina'), (102, '2026-12-17T20:00:00+08:00'))   # 北京时间
        self.assertEqual(acc.seen('vouchers')[0], 7)
        self.assertEqual(self.count().done(), 2)
        text = (self.folder / 'account.json').read_text(encoding='utf-8')
        self.assertNotIn('uid', text)


class PlanTodayTest(unittest.TestCase):
    """资源盘点后的今日计划（2026-12-18 用户要求：先算兑换券、体力，再决定今天的日常）。"""

    def items(self, training=None, coffee=None, coffee_on=True):
        return [('launch', True, {}), ('survey', True, {}),
                ('training', True, training or {}), ('estate', True, {}),
                ('coffee', coffee_on, coffee or {'claim': True, 'rounds': 15, 'budget': 300}),
                ('vine', False, {}), ('rewards', True, {})]

    def test_weekly_first_then_default_dungeon_and_coffee_skipped(self):
        lines, skip, done = stamina.plan_today(102, 7, 2, 4, self.items({'weekly_name': '告别与焚毁'}))
        self.assertEqual(skip, {'coffee': '空闲行程 7 点，不足一局 20 点'})
        self.assertEqual(done, {})
        self.assertIn('清体力：体力 102 → 周本「告别与焚毁」1 次（60 点），资金筹集 30 点（单倍 1 次）', lines)
        self.assertIn('咖啡：空闲行程 7 点，不足一局 20 点，今天不开', lines)

    def test_double_first_then_single(self):
        lines, skip, done = stamina.plan_today(218, 46, 3, 4, self.items())
        self.assertEqual(skip, {})
        self.assertEqual(done, {})
        self.assertIn('清体力：体力 218 → 周本本周已领满，资金筹集 210 点（双倍 3 次、单倍 1 次）', lines)
        self.assertIn('咖啡：空闲行程 46 点 → 最多 2 局（每局 20 点）', lines)

    def test_not_enough_for_one_run_skips_training(self):
        lines, skip, done = stamina.plan_today(42, 30, 3, 4, self.items({'reserve': 20}))
        self.assertEqual(skip, {'training': '体力 42（保留 20），不够一份（30 点）'})
        self.assertEqual(done, {})
        lines, skip, _ = stamina.plan_today(55, 30, 0, 4, self.items())
        self.assertNotIn('training', skip)            # 周本不够 60，但默认副本还能打 30
        self.assertIn('周本还能领 3 次，但体力不够 60', lines[0])

    def test_weekly_waits_for_its_weekday_and_unchecked_steps_are_ignored(self):
        lines, skip, done = stamina.plan_today(120, 3, 0, 2, self.items({'weekly_from': 5}, coffee_on=False))
        self.assertEqual(skip, {})
        self.assertEqual(done, {})
        self.assertIn('周本周五才开始', lines[0])
        self.assertFalse(any(line.startswith('咖啡') for line in lines))

    def test_coffee_without_claim_never_skips(self):
        lines, skip, done = stamina.plan_today(120, 0, 0, 4, self.items(coffee={'claim': False}))
        self.assertNotIn('coffee', skip)
        self.assertEqual(done, {})
        self.assertIn('咖啡：不领奖，不花空闲行程', lines)


class ActivityPlanTest(unittest.TestCase):
    """资源盘点时估算今天活跃能到多少（2026-12-19 用户反馈：日常活跃刷不到 100）。"""

    def act(self, score=0, **progress):
        rows = {'登录游戏': (20, 1, 1), '领取1次房产证券': (30, 0, 1), '累计消耗10点空闲行程': (30, 0, 10),
                '累计消耗150点精力': (60, 0, 150), '释放3次绝技': (20, 0, 3), '向任意角色送出1份礼物': (20, 0, 1)}
        for name, cur in progress.items():
            rows[name] = (rows[name][0], cur, rows[name][2])
        return Found(score=score, tasks=[Task(n, *v) for n, v in sorted(rows.items())])

    def items(self, rewards=None, estate=True, coffee=True):
        return [('launch', True, {}), ('survey', True, {}), ('training', True, {}), ('estate', estate, {}),
                ('coffee', coffee, {'claim': True, 'rounds': 15, 'budget': 300}), ('vine', False, {}),
                ('rewards', True, rewards or {})]

    def line(self, energy, idle, **kw):
        lines, _, _ = stamina.plan_today(energy, idle, 3, 6, self.items(**kw), kw.pop('activity', None) or self.act())
        return [x for x in lines if x.startswith('活跃')][0]

    def test_today_like_2026_12_19_is_20_short(self):
        # 体力 90 花不到 150，咖啡 1 局花 20 点空闲行程，房产证券要领：20 + 30 + 30 = 80
        text = self.line(90, 34)
        self.assertIn('按计划能到 80，还差 20', text)
        self.assertIn('脚本做不了、要手动：向任意角色送出1份礼物（+20）、释放3次绝技（+20）', text)

    def test_full_stamina_reaches_100(self):
        self.assertIn('按计划能到 140，够 100', self.line(240, 34))

    def test_peak_coffee_planned_when_daily_coffee_is_not_enough(self):
        # 空闲行程 11 不够一局日常咖啡（20），空闲行程任务要靠领奖时的峰值营业（10 点）
        text = self.line(240, 11, estate=False, rewards={'coffee': True})
        self.assertIn('按计划能到 80，还差 20；领奖时做一局峰值营业，花 10 点空闲行程（+30），补上就够 100', text)
        text = self.line(90, 11, estate=False, rewards={'coffee': True})
        self.assertIn('按计划能到 20，还差 80', text)
        self.assertIn('（+30），补上后还差 50', text)
        text = self.line(90, 11, estate=False)
        self.assertIn('可在「领取日常奖励」里打开「做一局咖啡」（+30）', text)
        text = self.line(90, 5, estate=False, rewards={'coffee': True})
        self.assertIn('空闲行程不够 10 点做峰值营业（+30）', text)

    def test_consumable_task_is_offered(self):
        act = Found(score=0, tasks=[Task('使用任意1个消耗品', 20, 0, 1), Task('登录游戏', 20, 1, 1)])
        lines, _, _ = stamina.plan_today(90, 34, 3, 6, self.items(), act)
        self.assertIn('可在「领取日常奖励」里打开「用 1 个绿色消耗品」（+20）', lines[-1])
        lines, _, _ = stamina.plan_today(90, 34, 3, 6, self.items(rewards={'consumable': True}), act)
        self.assertIn('领奖时用 1 个绿色消耗品（+20）', lines[-1])

    def test_no_activity_line_without_reading_or_rewards_step(self):
        lines, _, _ = stamina.plan_today(90, 34, 3, 6, self.items(), None)
        self.assertFalse(any(x.startswith('活跃') for x in lines))
        items = [i for i in self.items() if i[0] != 'rewards']
        lines, _, _ = stamina.plan_today(90, 34, 3, 6, items, self.act())
        self.assertFalse(any(x.startswith('活跃') for x in lines))

    def test_claimed_full_activity_marks_rewards_done_and_claimed_hotel_marks_hotel_done(self):
        import os
        from unittest import mock

        claimed = Found(score=120, roam_claimed=True)
        items = [*self.items(), ('hotel', True, {})]
        lines, skip, done = stamina.plan_today(120, 40, 3, 6, items, claimed, hotel_done=True)
        self.assertNotIn('rewards', skip)
        self.assertNotIn('hotel', skip)
        self.assertIn('rewards', done)
        self.assertIn('100', done['rewards'])
        self.assertIn('hotel', done)
        self.assertIn('3000/3000', done['hotel'])
        self.assertTrue(any('记为已完成「领取日常奖励」' in x for x in lines))
        self.assertTrue(any('记为已完成' in x and '旅馆' in x for x in lines))

        # 活跃 >= 100 但 5 档还没全领完时不记完成也不跳过
        unclaimed = Found(score=120, roam_claimed=False)
        _, skip2, done2 = stamina.plan_today(120, 40, 3, 6, items, unclaimed, hotel_done=False)
        self.assertNotIn('rewards', skip2)
        self.assertNotIn('hotel', skip2)
        self.assertNotIn('rewards', done2)
        self.assertNotIn('hotel', done2)

        # SPH_HOTEL_ANYWAY=1 时不记旅馆完成
        with mock.patch.dict(os.environ, {'SPH_HOTEL_ANYWAY': '1'}):
            _, skip3, done3 = stamina.plan_today(120, 40, 3, 6, items, claimed, hotel_done=True)
            self.assertNotIn('hotel', skip3)
            self.assertNotIn('hotel', done3)
            self.assertIn('rewards', done3)


if __name__ == '__main__':
    unittest.main()
