"""底座：公共约定、演示隔离、出错留图、设置。不碰游戏，不发送输入。"""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from dragon import evidence, prefs
from dragon.catalog import BY_ID, STEPS, defaults
from dragon.contracts import QueueOutcome, Status
from dragon.fake import FakeToolbox
from sph.reading import Page, Word
from sph.steps.trials import GROUPS


class Catalog(unittest.TestCase):
    def test_launch_is_fixed_first_and_never_remembered(self):
        self.assertEqual(STEPS[0].id, 'launch')
        self.assertTrue(STEPS[0].locked)
        self.assertFalse(STEPS[0].remember)
        self.assertEqual(len(BY_ID), len(STEPS))

    def test_every_dungeon_in_the_list_can_be_found(self):
        for p in BY_ID['training'].params:
            if p.key in ('name', 'weekly_name'):
                for value, _ in p.choices:
                    self.assertTrue(any(value in names for names in GROUPS.values()), value)

    def test_only_coffee_spends_idle_trips_by_default(self):
        # 用户 2026-12-17 要求：空闲行程每天恢复，咖啡默认领奖
        self.assertTrue(defaults('coffee')['claim'])
        self.assertEqual((defaults('coffee')['rounds'], defaults('coffee')['budget']), (1, 20))
        self.assertFalse(defaults('vine')['claim'])
        # 领邮件不花任何东西，默认打开；会花东西的两项仍默认关闭
        self.assertFalse(any(defaults('rewards')[k] for k in ('coffee', 'consumable')))

    def test_every_default_is_in_range(self):
        for p in (p for s in STEPS for p in s.params):
            with self.subTest(p.key):
                if p.kind == 'int':
                    self.assertTrue(p.low <= p.default <= p.high)
                elif p.kind == 'choice':
                    self.assertIn(p.default, [value for value, _ in p.choices])

    def test_fake_toolbox_covers_every_step(self):
        self.assertEqual(set(FakeToolbox().runners), set(BY_ID))

    def test_exit_codes(self):
        self.assertEqual([QueueOutcome(s, '').exit_code for s in (Status.OK, Status.FAILED, Status.STOPPED)], [0, 1, 2])


class DemoIsolation(unittest.TestCase):
    def test_demo_never_shares_progress_with_real_runs(self):
        code = 'from dragon.paths import CONFIG,STATE,LOGS; print(CONFIG,STATE,LOGS,sep="|")'
        def ask(fake):
            env = {k: v for k, v in os.environ.items() if k != 'DRAGON_FAKE'} | ({'DRAGON_FAKE': '1'} if fake else {})
            done = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code], env=env, cwd=Path(__file__).parent,
                                  capture_output=True, text=True, encoding='utf-8', check=True)
            return set(done.stdout.strip().split('|'))
        real, demo = ask(False), ask(True)
        self.assertFalse(real & demo)
        self.assertTrue(all('demo' in p for p in demo))


def page(image, *words):
    return Page(image, lambda _: [Word(t, (x - 40, y - 10, x + 40, y + 10)) for t, x, y in words])


class Evidence(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())) / 'fail'
        self.enterContext(patch.object(evidence, 'FAIL', self.folder))
        self.image = np.full((720, 1280, 3), 200, np.uint8)

    def saved(self, *words):
        path = evidence.keep(page(self.image, *words), 'x')
        return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)

    def test_uid_is_blacked_out_and_source_untouched(self):
        saved = self.saved(('功能轮盘Tab', 1200, 690), ('缓行Ctrl', 1214, 663))
        self.assertLess(saved[684:, :260].max(), 20)
        self.assertGreater(saved[600, 600].min(), 180)
        self.assertGreater(saved[160, 300].min(), 180)
        self.assertEqual(self.image.min(), 200)

    def test_nickname_is_blacked_out_on_the_menu_and_on_unknown_pages(self):
        for words in ((), (('脱离卡死', 1000, 440), ('侦探行令', 980, 310), ('地产', 905, 385))):
            saved = self.saved(*words)
            self.assertLess(saved[135:185, 10:540].max(), 20)
            self.assertGreater(saved[300, 300].min(), 180)

    def test_bad_input_never_raises(self):
        for bad in (None, 'text', page(np.zeros((0, 0, 3), np.uint8))):
            self.assertIsNone(evidence.keep(bad, 'x'))

    def test_old_images_are_trimmed(self):
        with patch.object(evidence, 'KEEP', 3):
            for i in range(6):
                evidence.keep(page(self.image), f't{i}')
        self.assertEqual(len(list(self.folder.glob('*.jpg'))), 3)


class PrefsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_saved_settings_come_back_and_bad_values_are_ignored(self):
        mine = prefs.Prefs(theme='light', launcher='D:/L.exe', dodge=False)
        prefs.save(self.root / 'config', mine)
        self.assertEqual(prefs.load(self.root / 'config'), mine)
        (self.root / 'config/app.json').write_text('{"theme": "粉色", "guard": 1, "dodge": false, "uid": 3}', encoding='utf-8')
        self.assertEqual(prefs.load(self.root / 'config'), prefs.Prefs(dodge=False))

    def test_settings_of_the_old_interface_are_carried_over_once(self):
        (self.root / prefs.OLD_FILE).write_text('{"theme": "light", "launcher_path": "D:/L.exe", "guard": false}', encoding='utf-8')
        got = prefs.load(self.root / 'config')
        self.assertEqual((got.theme, got.launcher, got.guard), ('light', 'D:/L.exe', False))
        prefs.save(self.root / 'config', prefs.Prefs())
        self.assertEqual(prefs.load(self.root / 'config').launcher, '')


if __name__ == '__main__':
    unittest.main()
