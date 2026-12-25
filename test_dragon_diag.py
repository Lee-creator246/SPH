"""未知页面存档、隐私脱敏、30 天清理、单次运行 3 图上限与一键诊断包导出测试。"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import zipfile

import cv2
import numpy as np

from dragon import evidence, paths, prefs, unknown_archive
from dragon.unknown_archive import (
    UnknownPageArchive,
    dhash,
    hamming,
    mask_uid,
    redact_text,
    text_signature,
)
from sph.game import Stuck
from sph.reading import Page, Word
from sph.steps import launch
from test_sph import WORLD, Fake, play, word


def _pattern_image(seed: int, h: int = 720, w: int = 1280) -> np.ndarray:
    rng = np.random.RandomState(seed)
    # 生成结构化块状图，使不同 seed 的 dHash 汉明距离远大于 10
    small = rng.randint(20, 235, (18, 32, 3), dtype=np.uint8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)


def _page(img: np.ndarray, *texts: str) -> Page:
    words = [Word(t, (100, 100 + i * 30, 300, 125 + i * 30)) for i, t in enumerate(texts)]
    return Page(img, lambda _: words, time.monotonic())


class MaskAndRedactTests(unittest.TestCase):
    def test_mask_uid_blacks_out_both_bottom_strips_and_extra_rects_without_mutating(self):
        for h, w in ((720, 1280), (1080, 1920)):
            with self.subTest(size=(w, h)):
                src = np.full((h, w, 3), 210, dtype=np.uint8)
                custom = (100, 200, 260, 260)
                masked = mask_uid(src, extra_rects=[custom, (0.4, 0.1, 0.5, 0.2)])
                # 原图不被改动
                self.assertEqual(int(src.min()), 210)
                # 左下 UID 条被涂黑
                self.assertEqual(int(masked[int(h * 0.94):, :int(w * 0.24)].max()), 0)
                # 右下 UID 条被涂黑
                self.assertEqual(int(masked[int(h * 0.94):, int(w * 0.76):].max()), 0)
                # 自定义像素矩形与比例矩形都被涂黑
                self.assertEqual(int(masked[205:255, 105:255].max()), 0)
                self.assertEqual(int(masked[int(h * 0.12):int(h * 0.18), int(w * 0.42):int(w * 0.48)].max()), 0)
                # 中央正常画面保持原样
                self.assertEqual(int(masked[h // 2, w // 2].min()), 210)

    def test_redact_text_scrubs_uid_phone_email_labels_and_user_path(self):
        raw = (
            '2026-12-25 12:00:00 | INFO | UID: 100234567 手机号:13812345678 '
            '邮箱:test@example.com 昵称:白银侦探 路径 C:\\Users\\Alice\\Desktop\\a.log '
            '数字ID 9876543210 日期 20261225'
        )
        cleaned = redact_text(raw)
        self.assertNotIn('100234567', cleaned)
        self.assertNotIn('13812345678', cleaned)
        self.assertNotIn('test@example.com', cleaned)
        self.assertNotIn('白银侦探', cleaned)
        self.assertNotIn('Alice', cleaned)
        self.assertNotIn('9876543210', cleaned)
        # 8 位日期不应被误伤
        self.assertIn('20261225', cleaned)


class UnknownArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))

    def test_dhash_dedup_within_hamming_10_and_chinese_path(self):
        root = self.tmp / '未知页面中文目录'
        arch = UnknownPageArchive(root=root, hash_distance=10)
        img1 = _pattern_image(1)
        # 轻微扰动右下角极小区域，使 256 位 dHash 汉明距离 <= 10
        img2 = img1.copy()
        img2[300:306, 500:506] = 255
        self.assertLessEqual(hamming(dhash(mask_uid(img1)), dhash(mask_uid(img2))), 10)

        p1, new1 = arch.save(img1, ['未知活动页', 'UID:123456789'], step='home')
        p2, new2 = arch.save(img2, ['另一段文字'], step='launch')

        self.assertTrue(new1)
        self.assertFalse(new2)
        self.assertEqual(p1, p2)
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertTrue(p1.is_file())
        jpg_path = p1.with_suffix('.jpg')
        self.assertTrue(jpg_path.is_file())

        # 检查保存的 JPG 已涂黑左下/右下 UID 与左上昵称区
        loaded = cv2.imdecode(np.fromfile(str(jpg_path), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(int(loaded[680:, :260].max()), 20)
        self.assertLess(int(loaded[680:, 1000:].max()), 20)
        self.assertLess(int(loaded[135:185, 10:540].max()), 20)

        # 检查 JSON 脱敏与计数递增
        meta = json.loads(p1.read_text(encoding='utf-8'))
        self.assertEqual(meta['count'], 2)
        self.assertEqual(meta['step'], 'home')
        self.assertIn('launch', meta['steps'])
        self.assertEqual(len(meta['dhash']), 64)
        self.assertNotIn('123456789', p1.read_text(encoding='utf-8'))

    def test_text_signature_dedup_ignores_digits(self):
        self.assertEqual(
            text_signature(['限时活动', '剩余时间 03:21', '体力 120/240']),
            text_signature(['限时活动', '剩余时间 00:05', '体力 45/240']),
        )
        arch = UnknownPageArchive(root=self.tmp / 'u')
        img_a = _pattern_image(10)
        img_b = _pattern_image(99)
        self.assertGreater(hamming(dhash(mask_uid(img_a)), dhash(mask_uid(img_b))), 10)

        p1, new1 = arch.save(img_a, ['限定活动', '倒计时 05:10', '999'])
        p2, new2 = arch.save(img_b, ['限定活动', '倒计时 01:02', '123'])
        self.assertTrue(new1)
        self.assertFalse(new2)
        self.assertEqual(p1, p2)

        # 重新实例化后也能从磁盘索引去重
        arch2 = UnknownPageArchive(root=self.tmp / 'u')
        p3, new3 = arch2.save(_pattern_image(42), ['限定活动', '倒计时 00:01'])
        self.assertFalse(new3)
        self.assertEqual(p3, p1)

    def test_login_privacy_screen_is_never_archived(self):
        arch = UnknownPageArchive(root=self.tmp / 'u')
        p, new = arch.save(_pattern_image(3), ['手机号登录', '获取验证码', '13800138000'])
        self.assertIsNone(p)
        self.assertFalse(new)
        self.assertEqual(list((self.tmp / 'u').rglob('*')), [])

    def test_retention_cap_prunes_oldest_entries(self):
        arch = UnknownPageArchive(root=self.tmp / 'cap', max_entries=3)
        for i in range(5):
            img = _pattern_image(100 + i)
            p, new = arch.save(img, [f'独立页面_{chr(65 + i)}'], step='home')
            self.assertTrue(new)
            self.assertIsNotNone(p)
            # 稍微拉开 mtime 以便稳定排序
            assert p is not None
            ts = time.time() + i
            os.utime(p, (ts, ts))
        self.assertEqual(len(list((self.tmp / 'cap').rglob('*.json'))), 3)
        self.assertEqual(len(list((self.tmp / 'cap').rglob('*.jpg'))), 3)


class EvidenceHygieneAndZipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.fail_dir = self.tmp / 'fail'
        self.unknown_dir = self.tmp / 'unknown'
        self.logs_dir = self.tmp / 'logs'
        self.config_dir = self.tmp / 'config'
        self.enterContext(patch.object(evidence, 'FAIL', self.fail_dir))
        self.enterContext(patch.object(unknown_archive, 'UNKNOWN', self.unknown_dir))
        evidence.begin_run('test-run-1')

    def test_per_run_three_image_cap_and_new_run_resets_budget(self):
        img = np.full((720, 1280, 3), 200, dtype=np.uint8)
        saved = [evidence.keep(_page(img, '普通页'), f's{i}') for i in range(5)]
        self.assertEqual(sum(p is not None for p in saved), 3)
        self.assertIsNone(saved[3])
        self.assertIsNone(saved[4])
        self.assertEqual(len(list(self.fail_dir.glob('*.jpg'))), 3)

        # 验证已涂黑左下与右下 UID 条
        loaded = cv2.imdecode(np.fromfile(str(saved[0]), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(int(loaded[680:, :260].max()), 20)
        self.assertLess(int(loaded[680:, 1000:].max()), 20)

        # 新一次运行重置 3 张上限
        evidence.begin_run('test-run-2')
        saved2 = [evidence.keep(_page(img, '普通页'), f'n{i}') for i in range(4)]
        self.assertEqual(sum(p is not None for p in saved2), 3)
        self.assertEqual(len(list(self.fail_dir.glob('*.jpg'))), 6)

    def test_cleanup_old_removes_files_and_dirs_older_than_30_days(self):
        self.fail_dir.mkdir(parents=True, exist_ok=True)
        old_file = self.fail_dir / 'old.jpg'
        new_file = self.fail_dir / 'new.jpg'
        old_file.write_bytes(b'old')
        new_file.write_bytes(b'new')

        now = time.time()
        old_ts = now - 35 * 86400
        os.utime(old_file, (old_ts, old_ts))

        old_day = (datetime.fromtimestamp(now) - timedelta(days=40)).strftime('%Y%m%d')
        new_day = datetime.fromtimestamp(now).strftime('%Y%m%d')
        (self.unknown_dir / old_day).mkdir(parents=True, exist_ok=True)
        (self.unknown_dir / old_day / 'a.json').write_text('{}', encoding='utf-8')
        (self.unknown_dir / new_day).mkdir(parents=True, exist_ok=True)
        (self.unknown_dir / new_day / 'b.json').write_text('{}', encoding='utf-8')

        removed = evidence.cleanup_old(30, roots=(self.fail_dir, self.unknown_dir), now=now)
        self.assertGreaterEqual(removed, 2)
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())
        self.assertFalse((self.unknown_dir / old_day).exists())
        self.assertTrue((self.unknown_dir / new_day / 'b.json').exists())

    def test_export_diagnostic_zip_contents_and_privacy(self):
        # 1. 日志（包含敏感 UID / 手机号 / 用户名）
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (self.logs_dir / '2026-12-25.log').write_text(
            '2026-12-25 10:00:00 | INFO | UID: 888999000 手机号:13900001111 路径 C:\\Users\\SecretUser\\sph.log\n',
            encoding='utf-8',
        )

        # 2. 写入 5 张未打码失败图，zip 只应保留最近 3 张且二次打码
        self.fail_dir.mkdir(parents=True, exist_ok=True)
        raw_img = np.full((720, 1280, 3), 220, dtype=np.uint8)
        for i in range(5):
            p = self.fail_dir / f'20261225-10000{i}-step{i}.jpg'
            ok, buf = cv2.imencode('.jpg', raw_img)
            self.assertTrue(ok)
            buf.tofile(str(p))
            ts = time.time() - (10 - i)
            os.utime(p, (ts, ts))

        # 3. 写入 1 条未知页面存档
        arch = UnknownPageArchive(root=self.unknown_dir)
        arch.save(_pattern_image(7), ['神秘弹窗', 'UID:555666777'], step='home')

        # 4. 写入设置（含敏感字段和本机路径）
        self.config_dir.mkdir(parents=True, exist_ok=True)
        prefs.save(self.config_dir, prefs.Prefs(theme='light', launcher='C:\\Users\\SecretUser\\Launcher.exe'))
        (self.config_dir / 'dragon.json').write_text(
            json.dumps({
                'close_game': True,
                'reset_hour': 5,
                'uid': '111222333',
                'phone': '13800000000',
                'items': [{'id': 'estate', 'enabled': True, 'params': {}}],
            }),
            encoding='utf-8',
        )

        out_zip = evidence.export_diagnostic_zip(
            self.tmp / 'diag_out.zip',
            logs_dir=self.logs_dir,
            fail_dir=self.fail_dir,
            unknown_dir=self.unknown_dir,
            config_dir=self.config_dir,
        )
        self.assertEqual(out_zip, self.tmp / 'diag_out.zip')
        self.assertTrue(out_zip.is_file())

        with zipfile.ZipFile(out_zip, 'r') as zf:
            names = zf.namelist()
            self.assertIn('env.json', names)
            self.assertIn('settings.json', names)
            self.assertIn('logs/2026-12-25.log', names)

            fail_entries = [n for n in names if n.startswith('failures/')]
            self.assertEqual(len(fail_entries), 3)
            # 确认 zip 内失败图右下与左下已被打码
            decoded = cv2.imdecode(np.frombuffer(zf.read(fail_entries[0]), np.uint8), cv2.IMREAD_COLOR)
            self.assertLess(int(decoded[680:, :260].max()), 20)
            self.assertLess(int(decoded[680:, 1000:].max()), 20)

            unknown_jsons = [n for n in names if n.startswith('unknown/') and n.endswith('.json')]
            unknown_jpgs = [n for n in names if n.startswith('unknown/') and n.endswith('.jpg')]
            self.assertEqual(len(unknown_jsons), 1)
            self.assertEqual(len(unknown_jpgs), 1)

            # 隐私全面核查：所有文本条目都不含敏感信息
            for name in ('logs/2026-12-25.log', 'settings.json', 'env.json', *unknown_jsons):
                text = zf.read(name).decode('utf-8')
                for secret in ('888999000', '13900001111', 'SecretUser', 'Launcher.exe', '555666777', '111222333', '13800000000'):
                    self.assertNotIn(secret, text, f'{secret} leaked in {name}')

            settings = json.loads(zf.read('settings.json').decode('utf-8'))
            self.assertTrue(settings['app']['launcher_configured'])
            self.assertNotIn('launcher', settings['app'])


class GameAndLaunchArchiveHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))

    def test_game_home_archives_unknown_page_without_changing_safety(self):
        world = Fake('weird', {'weird': [word('没见过的新弹窗', 640, 360)]}, {})
        game = play(world)
        arch = UnknownPageArchive(root=self.tmp / 'home_unknown')
        game.archive = arch
        with self.assertRaises(Stuck):
            game.home(seconds=5.)
        # 只读存档：仅存 1 份去重后的记录，且不破坏 Esc 上限
        metas = list((self.tmp / 'home_unknown').rglob('*.json'))
        self.assertEqual(len(metas), 1)
        meta = json.loads(metas[0].read_text(encoding='utf-8'))
        self.assertEqual(meta['step'], 'home')
        self.assertGreaterEqual(meta['count'], 1)
        self.assertTrue(all(act == 'esc' for _, act in world.trace))

    def test_launch_into_world_archives_unknown_page_then_recovers(self):
        world = Fake('mystery', {'mystery': [word('开服神秘活动', 640, 360)], 'world': WORLD}, {('mystery', 'esc'): 'world'})
        game = play(world)
        arch = UnknownPageArchive(root=self.tmp / 'launch_unknown')
        game.archive = arch

        class FakeDesk(launch.Desk):
            game = staticmethod(lambda: 1)
            games = staticmethod(lambda: [1])
            launcher = staticmethod(lambda: 0)
            reachable = staticmethod(lambda hwnd: True)

        runner = launch.Launch(game, FakeDesk())
        runner.BLINK = .001
        runner.CALM = .001
        self.assertTrue(runner.into_world(already=True))
        metas = list((self.tmp / 'launch_unknown').rglob('*.json'))
        self.assertEqual(len(metas), 1)
        meta = json.loads(metas[0].read_text(encoding='utf-8'))
        self.assertIn('launch', meta['steps'])


if __name__ == '__main__':
    unittest.main()
