"""单元测试：dragon.i18n 多语言系统、语言包完整性与 sph.locale 客户端词包。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import string
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from dragon import i18n, paths, prefs
from sph import locale as sph_locale


def _placeholders(template: str) -> set[str]:
    formatter = string.Formatter()
    return {field for _, field, _, _ in formatter.parse(template) if field is not None}


class TestLocaleFiles(unittest.TestCase):
    def setUp(self):
        i18n.reload_locales()

    def test_supported_langs_load(self):
        self.assertEqual(i18n.SUPPORTED_LANGS, ('zh_CN', 'en_US'))
        for lang in i18n.SUPPORTED_LANGS:
            data = i18n.load_locale(lang)
            self.assertIsInstance(data, dict)
            self.assertGreater(len(data), 100)

    def test_zh_en_key_parity_and_non_empty(self):
        zh = i18n.load_locale('zh_CN')
        en = i18n.load_locale('en_US')
        self.assertEqual(set(zh.keys()), set(en.keys()), 'zh_CN.json and en_US.json must have 100% key parity')
        for key in zh:
            self.assertTrue(zh[key].strip(), f'Empty zh_CN value for key {key!r}')
            self.assertTrue(en[key].strip(), f'Empty en_US value for key {key!r}')

    def test_placeholder_parity(self):
        zh = i18n.load_locale('zh_CN')
        en = i18n.load_locale('en_US')
        for key in zh:
            self.assertEqual(
                _placeholders(zh[key]),
                _placeholders(en[key]),
                f'Placeholder mismatch for key {key!r}: zh={zh[key]!r} vs en={en[key]!r}',
            )


class TestI18nApi(unittest.TestCase):
    def setUp(self):
        i18n.set_lang('zh_CN')

    def tearDown(self):
        i18n.set_lang('zh_CN')

    def test_default_lang_and_switching(self):
        self.assertEqual(i18n.get_lang(), 'zh_CN')
        self.assertEqual(i18n.t('nav.dragon'), '一条龙')

        self.assertEqual(i18n.set_lang('en_US'), 'en_US')
        self.assertEqual(i18n.get_lang(), 'en_US')
        self.assertEqual(i18n.t('nav.dragon'), 'One-Click')

        # Aliases normalize cleanly
        self.assertEqual(i18n.set_lang('zh-cn'), 'zh_CN')
        self.assertEqual(i18n.get_lang(), 'zh_CN')
        self.assertEqual(i18n.set_lang('en'), 'en_US')
        self.assertEqual(i18n.get_lang(), 'en_US')

        with self.assertRaises(ValueError):
            i18n.set_lang('fr_FR')

    def test_t_formatting_and_fallbacks(self):
        i18n.set_lang('zh_CN')
        self.assertEqual(i18n.t('app.title', version='v1.0'), 'SPH v1.0')
        self.assertEqual(i18n.t('missing.key.xyz'), 'missing.key.xyz')
        self.assertEqual(i18n.t('missing.key.xyz', default='Fallback Text'), 'Fallback Text')
        self.assertEqual(i18n.t('missing.key.xyz', default='Hi {name}', name='SPH'), 'Hi SPH')

        i18n.set_lang('en_US')
        self.assertEqual(i18n.t('settings.update.available', latest='2.0', current='1.0'),
                         'New version available: v2.0 (current v1.0)')
        # Missing format kwarg should not crash
        unformatted = i18n.t('settings.update.available', latest='2.0')
        self.assertIn('{current}', unformatted)

        # Fallback to zh_CN if key exists only in zh_CN
        zh_cat = i18n.load_locale('zh_CN')
        zh_cat['_test.only_zh'] = '仅中文'
        try:
            self.assertEqual(i18n.t('_test.only_zh'), '仅中文')
        finally:
            zh_cat.pop('_test.only_zh', None)

    def test_on_lang_change_callbacks(self):
        seen: list[str] = []
        unsub = i18n.on_lang_change(seen.append)
        try:
            # Duplicate registration ignored
            i18n.on_lang_change(seen.append)
            # Setting same language does not fire
            i18n.set_lang('zh_CN')
            self.assertEqual(seen, [])
            # Switching fires once
            i18n.set_lang('en_US')
            self.assertEqual(seen, ['en_US'])
            i18n.set_lang('zh_CN')
            self.assertEqual(seen, ['en_US', 'zh_CN'])
        finally:
            unsub()
        # After unsubscribe, no longer notified
        i18n.set_lang('en_US')
        self.assertEqual(seen, ['en_US', 'zh_CN'])

    def test_tr_text(self):
        i18n.set_lang('zh_CN')
        self.assertEqual(i18n.tr_text('开始一条龙'), '开始一条龙')
        self.assertEqual(i18n.tr_text('未知文本'), '未知文本')

        i18n.set_lang('en_US')
        self.assertEqual(i18n.tr_text('开始一条龙'), 'Start One-Click')
        self.assertEqual(i18n.tr_text('清体力'), 'Spend Stamina')
        self.assertEqual(i18n.tr_text('未知文本'), '未知文本')
        self.assertEqual(i18n.tr_text(''), '')

    def test_detect_system_lang(self):
        with mock.patch.dict(os.environ, {'SPH_LANG': 'en_US'}, clear=False):
            self.assertEqual(i18n.detect_system_lang(), 'en_US')
        with mock.patch.dict(os.environ, {'SPH_LANG': 'zh_CN'}, clear=False):
            self.assertEqual(i18n.detect_system_lang(), 'zh_CN')
        with mock.patch.dict(os.environ, {'SPH_LANG': '', 'LC_ALL': '', 'LANG': ''}, clear=False):
            with mock.patch('dragon.i18n.locale.getlocale', return_value=('en_GB', 'UTF-8')):
                self.assertEqual(i18n.detect_system_lang(), 'en_US')
            with mock.patch('dragon.i18n.locale.getlocale', return_value=('ja_JP', 'UTF-8')):
                self.assertEqual(i18n.detect_system_lang(), 'zh_CN')


class TestSphLocale(unittest.TestCase):
    def setUp(self):
        sph_locale.set_client_lang('zh_CN')

    def tearDown(self):
        sph_locale.set_client_lang('zh_CN')

    def test_default_zh_pack_matches_game_keywords(self):
        self.assertEqual(sph_locale.get_client_lang(), 'zh_CN')
        pack = sph_locale.get_pack()
        self.assertEqual(pack.lang, 'zh_CN')
        self.assertIn('待办事项', sph_locale.page_keywords('todo'))
        self.assertTrue(re.search(sph_locale.guard_pattern('costs'), '消耗体力'))
        self.assertTrue(re.search(sph_locale.button_pattern('confirm'), '确认'))

    def test_en_pack_and_switching(self):
        self.assertEqual(sph_locale.set_client_lang('en_US'), 'en_US')
        self.assertEqual(sph_locale.get_client_lang(), 'en_US')
        self.assertTrue(re.search(sph_locale.button_pattern('confirm'), 'Confirm'))
        self.assertTrue(re.search(sph_locale.guard_pattern('costs'), 'Purchase'))
        self.assertTrue(sph_locale.page_keywords('trials'))

        with self.assertRaises(ValueError):
            sph_locale.set_client_lang('ko_KR')

    def test_custom_pack_registration_and_fallback(self):
        custom = sph_locale.ClientKeywordPack(
            lang='en_TEST',
            name='English Test',
            pages={'todo': ('Custom Todo',)},
            buttons={'confirm': '^Yes$'},
            guards={},
            dungeons={},
        )
        sph_locale.register_pack(custom)
        try:
            sph_locale.set_client_lang('en_TEST')
            self.assertEqual(sph_locale.page_keywords('todo'), ('Custom Todo',))
            self.assertEqual(sph_locale.button_pattern('confirm'), '^Yes$')
            # Fallback to zh_CN for keys missing in custom pack
            self.assertEqual(sph_locale.page_keywords('estate'), sph_locale.ZH_CN_PACK.pages['estate'])
            self.assertEqual(sph_locale.guard_pattern('costs'), sph_locale.ZH_CN_PACK.guards['costs'])
        finally:
            sph_locale.set_client_lang('zh_CN')
            sph_locale._PACKS.pop('en_TEST', None)


class TestI18nPrefsAndUI(unittest.TestCase):
    def setUp(self):
        i18n.set_lang('zh_CN')

    def tearDown(self):
        i18n.set_lang('zh_CN')

    def test_prefs_language_persistence_and_validation(self):
        with TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            p = prefs.load(cfg_dir)
            self.assertEqual(p.language, 'zh_CN')

            p.language = 'en_US'
            prefs.save(cfg_dir, p)
            loaded = prefs.load(cfg_dir)
            self.assertEqual(loaded.language, 'en_US')

            # Invalid language value ignored cleanly
            loaded.take({'language': 'invalid_XX'})
            self.assertEqual(loaded.language, 'en_US')

    def test_main_window_language_switch_and_reload(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtWidgets import QApplication
        from dragon.window import MainWindow

        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(paths, 'CONFIG', root / 'cfg'), \
                 mock.patch.object(paths, 'STATE', root / 'state'), \
                 mock.patch.object(paths, 'LOGS', root / 'logs'):
                win = MainWindow()
                win.setAttribute(Qt.WA_DontShowOnScreen)
                win.show()
                qt.processEvents()
                win.keys.stop()
                try:
                    # Default zh_CN
                    self.assertEqual(win.prefs.language, 'zh_CN')
                    self.assertEqual(win.sidebar.items['dragon'].caption.text(), '一条龙')
                    self.assertEqual(win.pages['dragon'].start_btn.text(), '开始一条龙')
                    self.assertEqual(win.pages['settings'].language_box.currentData(), 'zh_CN')

                    # Switch to English via SettingsPage combo box
                    settings = win.pages['settings']
                    en_idx = next(i for i in range(settings.language_box.count())
                                  if settings.language_box.itemData(i) == 'en_US')
                    settings.language_box.setCurrentIndex(en_idx)
                    qt.processEvents()

                    self.assertEqual(i18n.get_lang(), 'en_US')
                    self.assertEqual(win.prefs.language, 'en_US')
                    self.assertEqual(win.sidebar.items['dragon'].caption.text(), 'One-Click')
                    self.assertEqual(win.sidebar.items['settings'].caption.text(), 'Settings')
                    self.assertEqual(win.pages['dragon'].start_btn.text(), 'Start One-Click')
                    self.assertEqual(win.pages['dragon'].rows['training'].name_lbl.text(), 'Spend Stamina')
                    self.assertEqual(win.pages['settings'].export_diag_btn.text(), 'Export Bundle')
                    self.assertEqual(win.pages['about'].check_update_btn.text(), 'Check Updates')
                    self.assertEqual(win.pages['dragon'].overlay.windowTitle(), 'SPH Progress')
                    self.assertEqual(win.state.text(), 'Idle')

                    # Switch back to zh_CN
                    zh_idx = next(i for i in range(settings.language_box.count())
                                  if settings.language_box.itemData(i) == 'zh_CN')
                    settings.language_box.setCurrentIndex(zh_idx)
                    qt.processEvents()
                    self.assertEqual(win.sidebar.items['dragon'].caption.text(), '一条龙')
                    self.assertEqual(win.pages['dragon'].start_btn.text(), '开始一条龙')
                finally:
                    win.close()
                    win.deleteLater()
                    qt.sendPostedEvents(None, QEvent.DeferredDelete)

                # Verify persisted en_US loads directly on next launch
                p = prefs.load(root / 'cfg')
                p.language = 'en_US'
                prefs.save(root / 'cfg', p)
                win2 = MainWindow()
                win2.setAttribute(Qt.WA_DontShowOnScreen)
                win2.show()
                qt.processEvents()
                win2.keys.stop()
                try:
                    self.assertEqual(i18n.get_lang(), 'en_US')
                    self.assertEqual(win2.sidebar.items['tasks'].caption.text(), 'Solo Tasks')
                    self.assertEqual(win2.pages['logs'].copy_btn.text(), 'Copy')
                finally:
                    win2.close()
                    win2.deleteLater()
                    qt.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == '__main__':
    unittest.main()
