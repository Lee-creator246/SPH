"""设置与进度存储测试。不碰游戏，不依赖界面。"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dragon.catalog import BY_ID, STEPS, defaults
from dragon.contracts import QueueConfig, QueueItem, RecordStatus, Status, StepResult
from dragon import store


BJ = timezone(timedelta(hours=8))
PST = timezone(timedelta(hours=-8))
JST = timezone(timedelta(hours=9))


class GameDayTest(unittest.TestCase):
    def test_beijing_reset_boundary_one_minute_before_and_after(self):
        before = datetime(2026, 12, 17, 4, 59, 0, tzinfo=BJ)
        at = datetime(2026, 12, 17, 5, 0, 0, tzinfo=BJ)
        after = datetime(2026, 12, 17, 5, 1, 0, tzinfo=BJ)
        self.assertEqual(store.game_day(before, reset_hour=5), '2026-12-16')
        self.assertEqual(store.game_day(at, reset_hour=5), '2026-12-17')
        self.assertEqual(store.game_day(after, reset_hour=5), '2026-12-17')

    def test_game_day_is_independent_of_local_timezone(self):
        # 2026-12-17 04:59 北京时间 = 2026-12-16 12:59 UTC-8 = 2026-12-16 20:59 UTC
        t_before_pst = datetime(2026, 12, 16, 12, 59, 0, tzinfo=PST)
        t_before_utc = datetime(2026, 12, 16, 20, 59, 0, tzinfo=timezone.utc)
        t_before_jst = datetime(2026, 12, 17, 5, 59, 0, tzinfo=JST)
        # 2026-12-17 05:01 北京时间 = 2026-12-16 13:01 UTC-8 = 2026-12-16 21:01 UTC
        t_after_pst = datetime(2026, 12, 16, 13, 1, 0, tzinfo=PST)
        t_after_utc = datetime(2026, 12, 16, 21, 1, 0, tzinfo=timezone.utc)
        t_after_jst = datetime(2026, 12, 17, 6, 1, 0, tzinfo=JST)

        for dt in (t_before_pst, t_before_utc, t_before_jst):
            self.assertEqual(store.game_day(dt, reset_hour=5), '2026-12-16')
        for dt in (t_after_pst, t_after_utc, t_after_jst):
            self.assertEqual(store.game_day(dt, reset_hour=5), '2026-12-17')

    def test_custom_reset_hour(self):
        self.assertEqual(store.game_day(datetime(2026, 12, 17, 3, 59, tzinfo=BJ), reset_hour=4), '2026-12-16')
        self.assertEqual(store.game_day(datetime(2026, 12, 17, 4, 0, tzinfo=BJ), reset_hour=4), '2026-12-17')


class ConfigStoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def test_missing_file_returns_defaults_without_bad_backup(self):
        cfg = store.load_config(self.folder)
        self.assertEqual([i.id for i in cfg.items], [s.id for s in STEPS])
        self.assertEqual([i.enabled for i in cfg.items], [s.default_on for s in STEPS])
        self.assertEqual(cfg.items[0].id, 'launch')
        self.assertTrue(cfg.items[0].enabled)
        self.assertFalse(cfg.close_game)
        self.assertFalse(cfg.close_on_fail)
        self.assertEqual(cfg.reset_hour, 5)
        self.assertEqual(list(self.folder.glob('*.bad')), [])

    def test_save_and_load_roundtrip_and_atomic_no_tmp_left(self):
        cfg = store.load_config(self.folder)
        # 调换 estate 和 training 顺序，改参数（前两项 launch、survey 固定在前）
        self.assertEqual([i.id for i in cfg.items[:2]], ['launch', 'survey'])
        items = [cfg.items[0], cfg.items[1], cfg.items[3], cfg.items[2], *cfg.items[4:]]
        items[3].params['reserve'] = 90
        items[3].params['double'] = False
        cfg2 = QueueConfig(items=items, close_game=True, close_on_fail=True, reset_hour=4)

        store.save_config(self.folder, cfg2)
        self.assertEqual(list(self.folder.glob('*.tmp')), [])
        self.assertTrue((self.folder / 'dragon.json').is_file())

        loaded = store.load_config(self.folder)
        self.assertEqual([i.id for i in loaded.items], [i.id for i in items])
        self.assertEqual(loaded.items[3].params['reserve'], 90)
        self.assertIs(loaded.items[3].params['double'], False)
        self.assertTrue(loaded.close_game)
        self.assertTrue(loaded.close_on_fail)
        self.assertEqual(loaded.reset_hour, 4)

    def test_legacy_gift_config_migrates_cleanly_to_three_slots(self):
        old = {'items': [{'id': 'gift', 'enabled': True, 'params': {
            'tier': 'gold', 'each': 3, 'restock': True, 'coins': 120000, 'first': '阿芙', '劳伦': True, '古科': True}}]}
        (self.folder / 'dragon.json').write_text(json.dumps(old, ensure_ascii=False), encoding='utf-8')
        cfg = store.load_config(self.folder)
        self.assertEqual(list(self.folder.glob('*.bad')), [])
        g = next(i for i in cfg.items if i.id == 'gift')
        self.assertEqual((g.params['first'], g.params['second'], g.params['third']), ('阿芙', '', ''))
        self.assertEqual(g.params['coins'], 90000)
        self.assertNotIn('劳伦', g.params)

    def test_a_renamed_partner_stays_chosen(self):
        old = {'items': [{'id': 'gift', 'enabled': True, 'params': {'first': '灰姑娘', 'second': '阿芙', 'third': '灰姑娘'}}]}
        (self.folder / 'dragon.json').write_text(json.dumps(old, ensure_ascii=False), encoding='utf-8')
        g = next(i for i in store.load_config(self.folder).items if i.id == 'gift')
        self.assertEqual((g.params['first'], g.params['second'], g.params['third']), ('厄什栗', '阿芙', '厄什栗'))

    def test_corrupted_config_is_backed_up_to_bad_and_reported(self):
        cases = (
            b'{bad json',
            b'[1, 2, 3]',
            b'{"items": "not-a-list"}',
            b'\xff\xfe\x00invalid-utf8',
        )
        for raw in cases:
            with self.subTest(raw=raw):
                sub = self.folder / f'case_{abs(hash(raw))}'
                sub.mkdir(parents=True, exist_ok=True)
                path = sub / 'dragon.json'
                path.write_bytes(raw)
                notes = []
                with self.assertLogs('dragon.store', level='WARNING') as cm:
                    cfg = store.load_config(sub, warn=notes.append)
                self.assertEqual([i.id for i in cfg.items], [s.id for s in STEPS])
                bad = sub / 'dragon.json.bad'
                self.assertTrue(bad.is_file())
                self.assertEqual(bad.read_bytes(), raw)
                self.assertFalse(path.exists())
                self.assertTrue(notes)
                self.assertIn('.bad', notes[0])
                self.assertTrue(any('.bad' in msg for msg in cm.output))

    def test_removed_tasks_go_last_keep_settings_and_never_run(self):
        cfg = store.load_config(self.folder)
        cfg.items[2].params['reserve'] = 90
        cfg.items[2].listed = False         # 移出清单，enabled 还是 True 也不能做
        store.save_config(self.folder, cfg)
        loaded = store.load_config(self.folder)
        last = loaded.items[-1]
        self.assertEqual((last.id, last.listed, last.enabled, last.params['reserve']), ('training', False, False, 90))
        self.assertTrue(all(i.listed for i in loaded.items[:-1]))

    def test_settings_saved_by_1_0_0_keep_every_task_in_the_list(self):
        raw = {'items': [{'id': s.id, 'enabled': s.id != 'coffee', 'params': {}} for s in STEPS]}
        (self.folder / 'dragon.json').write_text(json.dumps(raw), encoding='utf-8')
        cfg = store.load_config(self.folder)
        self.assertTrue(all(i.listed for i in cfg.items))
        self.assertEqual([i.id for i in cfg.items if not i.enabled], ['coffee'])

    def test_unknown_steps_dropped_missing_steps_added_disabled_and_launch_pinned_first(self):
        # 故意把 launch 放后面且设为 False，加未知步骤，漏掉 estate 和 rewards
        raw = {
            'items': [
                {'id': 'ghost_step', 'enabled': True, 'params': {'x': 1}},
                {'id': 'training', 'enabled': True, 'params': {'reserve': 60}},
                {'id': 'launch', 'enabled': False, 'params': {}},
                {'id': 'training', 'enabled': False, 'params': {'reserve': 120}},  # 重复项应忽略
                {'id': 'coffee', 'enabled': True, 'params': {'rounds': 3}},
            ],
            'close_game': True,
            'extra_unknown_field': 123,
        }
        (self.folder / 'dragon.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        cfg = store.load_config(self.folder)

        ids = [i.id for i in cfg.items]
        self.assertEqual(ids[0], 'launch')
        self.assertTrue(cfg.items[0].enabled)
        self.assertNotIn('ghost_step', ids)
        self.assertEqual(len(ids), len(STEPS))
        self.assertEqual(set(ids), set(BY_ID))
        # 原有顺序保留：training 在 coffee 前
        self.assertLess(ids.index('training'), ids.index('coffee'))

        by_id = {i.id: i for i in cfg.items}
        # 重复项保留第一条
        self.assertTrue(by_id['training'].enabled)
        self.assertEqual(by_id['training'].params['reserve'], 60)
        # catalog 新增/缺失的步骤自动补进来，且默认不勾选（即使 catalog.default_on 是 True）
        self.assertFalse(by_id['estate'].enabled)
        self.assertFalse(by_id['rewards'].enabled)
        self.assertFalse(by_id['vine'].enabled)
        self.assertTrue(cfg.close_game)

    def test_old_training_budget_is_dropped(self):
        # 2026-12-21 起清体力不设上限，以前存下来的 210 不能再起作用
        raw = {'items': [{'id': 'training', 'enabled': True, 'params': {'budget': 210, 'reserve': 20}},
                         {'id': 'coffee', 'enabled': True, 'params': {'budget': 300}}]}
        (self.folder / 'dragon.json').write_text(json.dumps(raw), encoding='utf-8')
        by_id = {i.id: i for i in store.load_config(self.folder).items}
        self.assertNotIn('budget', by_id['training'].params)
        self.assertEqual(by_id['training'].params['reserve'], 20)
        self.assertEqual(by_id['coffee'].params['budget'], 300)     # 咖啡的空闲行程上限不受影响
        self.assertNotIn('budget', by_id['training'].params)

    def test_missing_launch_is_reinserted_first_and_enabled(self):
        raw = {'items': [{'id': 'estate', 'enabled': True, 'params': {}}]}
        (self.folder / 'dragon.json').write_text(json.dumps(raw), encoding='utf-8')
        cfg = store.load_config(self.folder)
        self.assertEqual(cfg.items[0].id, 'launch')
        self.assertTrue(cfg.items[0].enabled)

    def test_out_of_range_and_wrong_type_params_reset_to_defaults(self):
        raw = {
            'items': [
                {'id': 'launch', 'enabled': True, 'params': {'junk': 1}},
                {
                    'id': 'training',
                    'enabled': True,
                    'params': {
                        'name': '不存在的副本',      # 非法 choice
                        'tier': False,              # bool 冒充 int choice 0
                        'reserve': 45,              # 不符合 step=10
                        'double': 'yes',            # 非 bool
                        'auto_combat': False,       # 合法
                        'unknown_param': 999,       # 未知参数
                    },
                },
                {
                    'id': 'coffee',
                    'enabled': True,
                    'params': {
                        'mode': 'peak',             # 合法
                        'claim': True,              # 合法
                        'rounds': 999,              # 超过 high=15
                        'budget': True,             # bool 冒充 int
                    },
                },
                {
                    'id': 'vine',
                    'enabled': False,
                    'params': 'not-a-dict',         # 整个 params 坏掉
                },
            ],
            'close_game': 'yes',                    # 非 bool
            'reset_hour': 25,                       # 越界
        }
        (self.folder / 'dragon.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        cfg = store.load_config(self.folder)
        by_id = {i.id: i for i in cfg.items}

        t_def = defaults('training')
        self.assertEqual(by_id['training'].params['name'], t_def['name'])
        self.assertEqual(by_id['training'].params['tier'], t_def['tier'])
        self.assertEqual(by_id['training'].params['reserve'], t_def['reserve'])
        self.assertEqual(by_id['training'].params['double'], t_def['double'])
        self.assertIs(by_id['training'].params['auto_combat'], False)
        self.assertNotIn('unknown_param', by_id['training'].params)

        c_def = defaults('coffee')
        self.assertEqual(by_id['coffee'].params['mode'], 'peak')
        self.assertIs(by_id['coffee'].params['claim'], True)
        self.assertEqual(by_id['coffee'].params['rounds'], c_def['rounds'])
        self.assertEqual(by_id['coffee'].params['budget'], c_def['budget'])

        self.assertEqual(by_id['vine'].params, defaults('vine'))
        self.assertIs(cfg.close_game, False)
        self.assertEqual(cfg.reset_hour, 5)


class ProgressStoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cfg_dir = self.root / 'config'
        self.state_dir = self.root / 'state'

    def test_config_and_progress_live_in_separate_folders(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        store.save_config(self.cfg_dir, store.load_config(self.cfg_dir))
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        prog.put('training', StepResult(Status.OK, '刷完', data={'spent': 30}))

        self.assertTrue((self.cfg_dir / 'dragon.json').is_file())
        self.assertTrue((self.state_dir / 'progress.json').is_file())
        self.assertFalse((self.cfg_dir / 'progress.json').exists())

        # 模拟 AUTO-MAS 覆盖整个 config 目录，进度不受影响
        (self.cfg_dir / 'dragon.json').write_text('{}', encoding='utf-8')
        rec = prog.get('training')
        self.assertIsNotNone(rec)
        self.assertEqual(rec['data'], {'spent': 30})

    def test_r8_only_ok_and_rememberable_steps_are_saved(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])

        prog.put('launch', StepResult(Status.OK, '已进入大世界'))
        prog.put('training', StepResult(Status.SKIPPED, '体力不足'))
        prog.put('estate', StepResult(Status.FAILED, '网络错误'))
        prog.put('coffee', StepResult(Status.STOPPED, '用户停止'))
        prog.put('rewards', StepResult(Status.OK, '全部领取', data={'points': 100}))

        self.assertIsNone(prog.get('launch'))
        self.assertIsNone(prog.get('training'))
        self.assertIsNone(prog.get('estate'))
        self.assertIsNone(prog.get('coffee'))
        rec = prog.get('rewards')
        self.assertIsNotNone(rec)
        self.assertEqual(rec['status'], 'ok')
        self.assertFalse(rec['uncertain'])
        self.assertEqual(rec['data'], {'points': 100})

    def test_r9_uncertain_is_remembered_today_and_resets_next_game_day(self):
        clock = [datetime(2026, 12, 17, 4, 59, tzinfo=BJ)]
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])

        prog.put('training', StepResult(Status.FAILED, '领奖后失联', uncertain=True))
        prog.put('estate', StepResult(Status.OK, '完成'))

        rec = prog.get('training')
        self.assertIsNotNone(rec)
        self.assertTrue(rec['uncertain'])
        self.assertIsNotNone(prog.get('estate'))

        # 2 分钟后越过北京时间 5:00 刷新点，进入下一个游戏日
        clock[0] = datetime(2026, 12, 17, 5, 1, tzinfo=BJ)
        self.assertIsNone(prog.get('training'))
        self.assertIsNone(prog.get('estate'))

    def test_clear_single_and_all(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        prog.put('training', StepResult(Status.OK, '完成'))
        prog.put('estate', StepResult(Status.OK, '完成'))

        prog.clear('training')
        self.assertIsNone(prog.get('training'))
        self.assertIsNotNone(prog.get('estate'))

        prog.clear()
        self.assertIsNone(prog.get('estate'))

    def test_unfinished_part_is_kept_until_the_step_is_done(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        prog.put_partial('coffee', {'done': 3, 'spent': 60})
        prog.put('estate', StepResult(Status.OK, '完成'))        # 别的步骤记进度时不能丢
        again = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        self.assertEqual(again.partial(), {'coffee': {'done': 3, 'spent': 60}})
        self.assertIsNone(again.get('coffee'))
        again.put('coffee', StepResult(Status.FAILED, '没确认', uncertain=True))
        self.assertIn('coffee', again.partial())
        again.put('coffee', StepResult(Status.OK, '完成'))
        self.assertEqual(again.partial(), {})
        again.put_partial('vine', {'spent': 5})
        again.clear('vine')
        self.assertEqual(again.partial(), {})
        again.put_partial('vine', {'spent': 5})
        clock[0] = datetime(2026, 12, 18, 8, 0, tzinfo=BJ)
        self.assertEqual(again.partial(), {})                   # 第二天重新算

    def test_corrupted_progress_file_does_not_crash(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / 'progress.json').write_text('{broken', encoding='utf-8')
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: datetime(2026, 12, 17, 8, 0, tzinfo=BJ))
        with self.assertLogs('dragon.store', level='WARNING'):
            self.assertIsNone(prog.get('training'))
        self.assertTrue((self.state_dir / 'progress.json.bad').is_file())

    def test_on_fail_policy_roundtrip_in_dragon_json(self):
        cfg = store.load_config(self.cfg_dir)
        by_id = {i.id: i for i in cfg.items}
        by_id['training'].on_fail = 'stop'
        by_id['estate'].on_fail = 'skip'
        by_id['rewards'].on_fail = 'invalid_value'
        store.save_config(self.cfg_dir, cfg)

        loaded = {i.id: i for i in store.load_config(self.cfg_dir).items}
        self.assertEqual(loaded['training'].on_fail, 'stop')
        self.assertEqual(loaded['estate'].on_fail, 'skip')
        self.assertEqual(loaded['rewards'].on_fail, '')

    def test_fine_grained_statuses_and_crashed_running_reloads_as_retry(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])

        self.assertEqual(prog.status('rewards'), RecordStatus.WAIT)
        prog.mark_running('rewards', '领取日常奖励')
        self.assertEqual(prog.status('rewards'), RecordStatus.RUNNING)
        self.assertEqual(prog.should_skip('rewards'), (False, ''))

        # 模拟进程崩溃后重新打开：running 必须重载为 retry
        reloaded = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        self.assertEqual(reloaded.status('rewards'), RecordStatus.RETRY)
        self.assertEqual(reloaded.should_skip('rewards'), (False, ''))

        # partial 允许当天继续跑；done 跳过；downgrade 只降级不升级
        reloaded.put('rewards', StepResult(Status.PARTIAL, '活跃 80/100', data={'activity': 80}))
        self.assertEqual(reloaded.status('rewards'), RecordStatus.PARTIAL)
        self.assertEqual(reloaded.should_skip('rewards'), (False, ''))
        self.assertFalse(reloaded.downgrade('rewards', RecordStatus.RETRY, '不降非 done'))

        reloaded.put('rewards', StepResult(Status.OK, '活跃 100/100', data={'activity': 100}))
        self.assertEqual(reloaded.status('rewards'), RecordStatus.DONE)
        self.assertEqual(reloaded.should_skip('rewards'), (True, '今天已完成'))
        self.assertTrue(reloaded.downgrade('rewards', RecordStatus.PARTIAL, '复核降级'))
        self.assertEqual(reloaded.status('rewards'), RecordStatus.PARTIAL)

    def test_legacy_progress_json_without_state_field_is_backward_compatible(self):
        clock = [datetime(2026, 12, 17, 8, 0, tzinfo=BJ)]
        self.state_dir.mkdir(parents=True, exist_ok=True)
        legacy = {
            'day': '2026-12-17',
            'steps': {
                'rewards': {'status': 'ok', 'message': '领完', 'uncertain': False, 'data': {'points': 100}},
                'coffee': {'status': 'failed', 'message': '未确认', 'uncertain': True, 'data': {}},
            },
        }
        (self.state_dir / 'progress.json').write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
        prog = store.Progress(self.state_dir, reset_hour=5, now=lambda: clock[0])
        self.assertEqual(prog.status('rewards'), RecordStatus.DONE)
        self.assertEqual(prog.should_skip('rewards'), (True, '今天已完成'))
        self.assertEqual(prog.status('coffee'), RecordStatus.FAIL)
        self.assertEqual(prog.should_skip('coffee')[0], True)

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.store; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


if __name__ == '__main__':
    unittest.main()
