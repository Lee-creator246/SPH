"""多配置方案（profiles）、更新检查（updater）与新增偏好（prefs）单元测试。"""
from __future__ import annotations

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib import error as url_error

from dragon import paths, prefs as prefs_store, store, updater
from dragon.profiles import DEFAULT_PROFILE, ProfileManager, sanitize_data, validate_name


class _FakeResponse:
    def __init__(self, body: str):
        self._buf = io.BytesIO(body.encode('utf-8'))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class UpdaterTest(unittest.TestCase):
    def test_semver_parsing_and_comparison(self):
        self.assertEqual(updater.parse_version('v1.2.3'), (1, 2, 3))
        self.assertEqual(updater.parse_version('1.0.0-beta.1'), (1, 0, 0))
        self.assertEqual(updater.parse_version('not-a-version'), ())

        self.assertTrue(updater.is_newer('1.0.1', '1.0.0'))
        self.assertTrue(updater.is_newer('v1.2.0', '1.1.9'))
        self.assertTrue(updater.is_newer('1.0.0', '1.0.0-beta.1'))
        self.assertFalse(updater.is_newer('1.0.0', '1.0.0'))
        self.assertFalse(updater.is_newer('1.0', '1.0.0'))
        self.assertFalse(updater.is_newer('0.9.9', '1.0.0'))
        self.assertFalse(updater.is_newer('invalid', '1.0.0'))

        # 官方 X.YZ 版本号顺序：1.0.0 < 1.01 < 1.02 < 1.09 < 1.10 < 1.12 < 1.20 < 2.00
        chain = ('1.0.0', '1.01', '1.02', '1.09', '1.10', '1.12', '1.20', '2.00')
        for older, newer in zip(chain, chain[1:]):
            self.assertTrue(updater.is_newer(newer, older), f'expected {newer} > {older}')
            self.assertFalse(updater.is_newer(older, newer), f'expected {older} not > {newer}')
            self.assertFalse(updater.is_newer(newer, newer), f'expected {newer} not > {newer}')

    def test_check_updates_available(self):
        payload = json.dumps({
            'tag_name': 'v1.2.0',
            'body': '新增多配置方案\n支持一键导出诊断包',
            'html_url': 'https://github.com/Lee-creator246/SPH/releases/tag/v1.2.0',
        })
        res = updater.check_updates('1.0.0', opener=lambda req, timeout=5: _FakeResponse(payload))
        self.assertEqual(res.status, 'update_available')
        self.assertTrue(res.has_update)
        self.assertEqual(res.latest_version, '1.2.0')
        self.assertIn('多配置方案', res.notes)
        self.assertEqual(res.html_url, 'https://github.com/Lee-creator246/SPH/releases/tag/v1.2.0')

    def test_check_updates_up_to_date(self):
        payload = json.dumps({
            'tag_name': 'v1.0.0',
            'body': '首个正式版',
            'html_url': 'https://github.com/Lee-creator246/SPH/releases/tag/v1.0.0',
        })
        res = updater.check_updates('1.0.0', opener=lambda req, timeout=5: _FakeResponse(payload))
        self.assertEqual(res.status, 'up_to_date')
        self.assertFalse(res.has_update)
        self.assertEqual(res.latest_version, '1.0.0')

    def test_untrusted_html_url_falls_back_to_official_releases(self):
        payload = json.dumps({
            'tag_name': 'v2.0.0',
            'body': '更新',
            'html_url': 'https://evil.example/download.exe',
        })
        res = updater.check_updates('1.0.0', opener=lambda req, timeout=5: _FakeResponse(payload))
        self.assertEqual(res.status, 'update_available')
        self.assertEqual(res.html_url, updater.RELEASES_URL)

    def test_rate_limit_offline_and_malformed_responses(self):
        def raise_403(req, timeout=5):
            raise url_error.HTTPError(req.full_url, 403, 'Forbidden', hdrs=None, fp=None)

        res_limit = updater.check_updates('1.0.0', opener=raise_403)
        self.assertEqual(res_limit.status, 'error')
        self.assertIn('上限', res_limit.error)

        def raise_offline(req, timeout=5):
            raise url_error.URLError('offline')

        res_net = updater.check_updates('1.0.0', opener=raise_offline)
        self.assertEqual(res_net.status, 'error')
        self.assertIn('网络', res_net.error)

        res_bad = updater.check_updates('1.0.0', opener=lambda req, timeout=5: _FakeResponse('not json'))
        self.assertEqual(res_bad.status, 'error')
        self.assertIn('格式', res_bad.error)

    def test_check_updates_async_invokes_callback(self):
        payload = json.dumps({'tag_name': 'v1.1.0', 'body': '修复问题'})
        done = threading.Event()
        got = []

        def on_done(res):
            got.append(res)
            done.set()

        t = updater.check_updates_async(on_done, current_version='1.0.0',
                                        opener=lambda req, timeout=5: _FakeResponse(payload))
        self.assertTrue(done.wait(3.0))
        t.join(1.0)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].status, 'update_available')
        self.assertEqual(got[0].latest_version, '1.1.0')


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cfg_dir = self.root / 'config'
        self.cfg_dir.mkdir()

    def _param(self, cfg, step_id, key):
        return next(i.params[key] for i in cfg.items if i.id == step_id)

    def _set_param(self, cfg, step_id, key, value):
        for item in cfg.items:
            if item.id == step_id:
                item.params[key] = value
                return

    def test_bootstrap_preserves_existing_dragon_json(self):
        cfg = store._default_config()
        self._set_param(cfg, 'training', 'reserve', 120)
        store.save_config(self.cfg_dir, cfg)

        mgr = ProfileManager(self.cfg_dir)
        # 只读查询不主动创建 config/profiles/ 目录
        self.assertEqual(mgr.list_profiles(), [DEFAULT_PROFILE])
        self.assertEqual(mgr.active_name(), DEFAULT_PROFILE)
        self.assertFalse((self.cfg_dir / 'profiles').exists())
        self.assertEqual(self._param(mgr.load_profile(DEFAULT_PROFILE), 'training', 'reserve'), 120)
        self.assertEqual(self._param(store.load_config(self.cfg_dir), 'training', 'reserve'), 120)

        # 显式初始化或保存后落盘为默认方案
        mgr.ensure_initialized()
        self.assertTrue((self.cfg_dir / 'profiles' / f'{DEFAULT_PROFILE}.json').is_file())
        self.assertEqual(self._param(mgr.load_profile(DEFAULT_PROFILE), 'training', 'reserve'), 120)

    def test_create_clone_switch_rename_and_delete(self):
        mgr = ProfileManager(self.cfg_dir)
        cfg = store.load_config(self.cfg_dir)
        self._set_param(cfg, 'training', 'reserve', 90)
        mgr.save_active(cfg)

        # 复制当前方案
        cloned = mgr.clone_profile(DEFAULT_PROFILE, '周末方案')
        self.assertEqual(self._param(cloned, 'training', 'reserve'), 90)
        self.assertEqual(mgr.list_profiles(), [DEFAULT_PROFILE, '周末方案'])

        # 新建空白默认方案并切换
        created = mgr.create_profile('速刷方案', switch_to=True)
        self.assertEqual(mgr.active_name(), '速刷方案')
        self.assertEqual(self._param(created, 'training', 'reserve'), 0)
        self.assertEqual(self._param(store.load_config(self.cfg_dir), 'training', 'reserve'), 0)

        # 改速刷方案并切回默认，两份互不覆盖
        self._set_param(created, 'training', 'reserve', 60)
        mgr.save_active(created)
        back = mgr.switch_profile(DEFAULT_PROFILE)
        self.assertEqual(self._param(back, 'training', 'reserve'), 90)
        self.assertEqual(self._param(mgr.load_profile('速刷方案'), 'training', 'reserve'), 60)

        # 重命名非当前方案和当前方案
        mgr.rename_profile('速刷方案', '快速日常')
        self.assertIn('快速日常', mgr.list_profiles())
        self.assertNotIn('速刷方案', mgr.list_profiles())
        mgr.rename_profile(DEFAULT_PROFILE, '主力日常')
        self.assertEqual(mgr.active_name(), '主力日常')

        # 删除非当前方案
        mgr.delete_profile('周末方案')
        self.assertNotIn('周末方案', mgr.list_profiles())

    def test_cannot_delete_last_or_active_profile(self):
        mgr = ProfileManager(self.cfg_dir)
        mgr.ensure_initialized()
        with self.assertRaises(ValueError):
            mgr.delete_profile(DEFAULT_PROFILE)

        mgr.create_profile('备用方案')
        # 不能直接删除当前正在使用的方案
        with self.assertRaises(ValueError):
            mgr.delete_profile(DEFAULT_PROFILE)

        # 切走以后才能删
        mgr.switch_profile('备用方案')
        mgr.delete_profile(DEFAULT_PROFILE)
        self.assertEqual(mgr.list_profiles(), ['备用方案'])
        with self.assertRaises(ValueError):
            mgr.delete_profile('备用方案')

    def test_validate_name_rejects_unsafe_names(self):
        for bad in ('', '   ', '../bad', 'a/b', 'a\\b', '_hidden', '.dot', 'CON', 'a' * 41):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError):
                    validate_name(bad)
        self.assertEqual(validate_name('  主力方案 1  '), '主力方案 1')

    def test_credentials_are_strictly_stripped(self):
        dirty = {
            'items': [],
            'account': 'user@example.com',
            'password': 'secret',
            'uid': '123456789',
            'nested': {'phone': '13800000000', 'token': 'abc', '账号': 'test', 'safe': 1},
        }
        cleaned = sanitize_data(dirty)
        self.assertNotIn('account', cleaned)
        self.assertNotIn('password', cleaned)
        self.assertNotIn('uid', cleaned)
        self.assertEqual(cleaned['nested'], {'safe': 1})

        # 即使磁盘上的方案文件被塞入凭据，读取、复制、切换后也绝不留存
        mgr = ProfileManager(self.cfg_dir)
        mgr.ensure_initialized()
        prof_path = self.cfg_dir / 'profiles' / f'{DEFAULT_PROFILE}.json'
        raw = json.loads(prof_path.read_text(encoding='utf-8'))
        raw['password'] = 'leaked'
        raw['game_account'] = 'player1'
        prof_path.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')

        mgr.clone_profile(DEFAULT_PROFILE, '干净副本')
        copied_text = (self.cfg_dir / 'profiles' / '干净副本.json').read_text(encoding='utf-8')
        self.assertNotIn('password', copied_text)
        self.assertNotIn('game_account', copied_text)
        self.assertNotIn('leaked', copied_text)


class PrefsAndPathsTest(unittest.TestCase):
    def test_new_prefs_round_trip_and_validation(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            p = prefs_store.Prefs(active_profile='小号', after_run='shutdown', on_fail='skip', debug_overlay=True)
            prefs_store.save(folder, p)
            loaded = prefs_store.load(folder)
            self.assertEqual(loaded.active_profile, '小号')
            self.assertEqual(loaded.after_run, 'shutdown')
            self.assertEqual(loaded.on_fail, 'skip')
            self.assertTrue(loaded.debug_overlay)

            # 非法值被忽略，保留默认值
            (folder / 'app.json').write_text(
                json.dumps({'after_run': 'format_disk', 'on_fail': 'explode', 'debug_overlay': 'yes'}),
                encoding='utf-8',
            )
            safe = prefs_store.load(folder)
            self.assertEqual(safe.after_run, 'none')
            self.assertEqual(safe.on_fail, 'continue')
            self.assertFalse(safe.debug_overlay)

    def test_profiles_dir_tracks_paths_config(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / 'cfg'
            old = paths.CONFIG
            try:
                paths.CONFIG = target
                self.assertEqual(paths.profiles_dir(), target / 'profiles')
            finally:
                paths.CONFIG = old


if __name__ == '__main__':
    unittest.main()
