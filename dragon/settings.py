"""设置页：外观、语言、启动游戏、战斗习惯。每个任务自己的设置在一条龙和单项任务里。"""
from __future__ import annotations

import threading

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QWidget
from qfluentwidgets import FluentIcon as Icon

from sph import install

from . import paths, skin, updater
from .i18n import LANG_LABELS, SUPPORTED_LANGS, t
from .journal import open_folder
from .kit import Button, Choice, caption, font, label, layout, rule, scroll, surface, toggle

THEMES = (('dark', 'settings.theme.dark'), ('light', 'settings.theme.light'), ('system', 'settings.theme.system'))
LANGUAGES = tuple((code, LANG_LABELS[code]) for code in SUPPORTED_LANGS)
AFTER_RUN_CHOICES = (
    ('none', 'settings.after_run.none'),
    ('close_game', 'settings.after_run.close_game'),
    ('exit', 'settings.after_run.exit'),
    ('shutdown', 'settings.after_run.shutdown'),
    ('hibernate', 'settings.after_run.hibernate'),
    ('sleep', 'settings.after_run.sleep'),
)
ON_FAIL_CHOICES = (
    ('stop', 'settings.on_fail.stop'),
    ('skip', 'settings.on_fail.skip'),
    ('continue', 'settings.on_fail.continue'),
)


def row(box, title: str, hint: str, widget: QWidget, first: bool = False):
    """一行设置：左边说明，右边控件。"""
    if not first:
        rule(box)
    line = layout(None, True, (0, 11, 0, 11), 14)
    texts = layout(None, gap=3)
    title_lbl = label(title, 14, True, wrap=True)
    texts.addWidget(title_lbl)
    hint_lbl = None
    if hint:
        hint_lbl = label(hint, 12, ink='dim', wrap=True)
        texts.addWidget(hint_lbl)
    line.addLayout(texts, 1)
    line.addWidget(widget, 0, Qt.AlignVCenter)
    box.addLayout(line)
    return title_lbl, hint_lbl


def switch(window, name: str, title: str):
    """连着某个设置的开关。别的页面改了同一个设置，这里跟着变。"""
    made = toggle(getattr(window.prefs, name), title)
    made.checkedChanged.connect(lambda on: window.set_pref(name, bool(on)))

    def follow(changed: str):
        if changed == name and made.isChecked() != getattr(window.prefs, name):
            with QSignalBlocker(made):
                made.setChecked(getattr(window.prefs, name))
    window.pref_changed.connect(follow)
    return made


def _refill_choice(box: Choice, entries: tuple[tuple[str, str], ...], current_value: str, *, translate_label: bool = True):
    vals = [v for v, _ in entries]
    idx = vals.index(current_value) if current_value in vals else 0
    with QSignalBlocker(box):
        box.clear()
        for val, key_or_text in entries:
            box.addItem(t(key_or_text) if translate_label else key_or_text, userData=val)
        box.setCurrentIndex(idx)


class SettingsPage(QWidget):
    _dl_progress = Signal(int, int)
    _dl_done = Signal(object, str)

    def __init__(self, window):
        super().__init__()
        self.window_ = window
        self._section_titles: list[tuple[object, str]] = []
        self._row_labels: list[tuple[object, object, str, str]] = []
        self._last_update_result = None
        self._download_info = ('', '', 0)
        self._downloading = False
        outer = layout(self, margins=(16, 14, 16, 14))
        frame = skin.Frame()
        outer.addWidget(frame)
        root = layout(frame, margins=(24, 16, 14, 14), gap=12)
        self.banner = skin.Banner(t('settings.banner'), 'Settings')
        root.addWidget(self.banner)
        self.intro_lbl = caption(t('settings.intro'))
        root.addWidget(self.intro_lbl)
        area = scroll()
        root.addWidget(area, 1)
        self.body = layout(area.widget(), margins=(0, 0, 10, 8), gap=14)
        self.body.setAlignment(Qt.AlignTop)

        box = self.section('settings.section.launch')
        self.launcher_btn = Button('secondary', t('settings.launcher.pick_btn'), Icon.FOLDER, self.pick_launcher, 32)
        self.launcher_lbl = label('', 12, ink='dim', wrap=True)
        self._add_row(box, 'settings.launcher.title', 'settings.launcher.hint', self.launcher_btn, True)
        box.addWidget(self.launcher_lbl)
        box.addSpacing(10)
        self.monthly_switch = switch(window, 'monthly', t('settings.monthly.title'))
        self._add_row(box, 'settings.monthly.title', 'settings.monthly.hint', self.monthly_switch)

        box = self.section('settings.section.combat')
        self.guard_switch = switch(window, 'guard', t('settings.guard.title'))
        self._add_row(box, 'settings.guard.title', 'settings.guard.hint', self.guard_switch, True)
        self.dodge_switch = switch(window, 'dodge', t('settings.dodge.title'))
        self._add_row(box, 'settings.dodge.title', 'settings.dodge.hint', self.dodge_switch)

        box = self.section('settings.section.run')
        self.after_run_box = Choice()
        self.after_run_box.setAccessibleName(t('settings.after_run.title'))
        _refill_choice(self.after_run_box, AFTER_RUN_CHOICES, window.prefs.after_run)
        self.after_run_box.setFixedWidth(180)
        self.after_run_box.currentIndexChanged.connect(
            lambda _: window.set_pref('after_run', self.after_run_box.currentData()))
        self._add_row(box, 'settings.after_run.title', 'settings.after_run.hint', self.after_run_box, True)

        self.on_fail_box = Choice()
        self.on_fail_box.setAccessibleName(t('settings.on_fail.title'))
        _refill_choice(self.on_fail_box, ON_FAIL_CHOICES, window.prefs.on_fail)
        self.on_fail_box.setFixedWidth(180)
        self.on_fail_box.currentIndexChanged.connect(
            lambda _: window.set_pref('on_fail', self.on_fail_box.currentData()))
        self._add_row(box, 'settings.on_fail.title', 'settings.on_fail.hint', self.on_fail_box)

        self.debug_overlay_switch = switch(window, 'debug_overlay', t('settings.debug_overlay.label'))
        self._add_row(box, 'settings.debug_overlay.title', 'settings.debug_overlay.hint', self.debug_overlay_switch)

        box = self.section('settings.section.diag_update')
        self.export_diag_btn = Button('secondary', t('settings.diag.btn'), Icon.SHARE, self.export_diagnostic, 32)
        self.export_diag_btn.setAccessibleName(t('settings.diag.btn'))
        self.diag_status_lbl = label('', 12, ink='dim', wrap=True)
        self._add_row(box, 'settings.diag.title', 'settings.diag.hint', self.export_diag_btn, True)
        box.addWidget(self.diag_status_lbl)
        box.addSpacing(8)

        self.check_update_btn = Button('secondary', t('settings.update.check_btn'), Icon.SYNC, self.check_update, 32)
        self.check_update_btn.setAccessibleName(t('settings.update.check_btn'))
        self.download_update_btn = Button('secondary', t('settings.update.install_btn'), Icon.DOWNLOAD, self.download_and_update, 32)
        self.download_update_btn.setAccessibleName(t('settings.update.install_btn'))
        self.download_update_btn.hide()
        self.open_release_btn = Button('secondary', t('settings.update.download_btn'), Icon.LINK, self.open_release_page, 32)
        self.open_release_btn.setAccessibleName(t('settings.update.download_btn'))
        self.open_release_btn.hide()
        self._release_url = ''
        update_btns = QWidget()
        btn_row = layout(update_btns, True, gap=8)
        btn_row.addWidget(self.check_update_btn)
        btn_row.addWidget(self.download_update_btn)
        btn_row.addWidget(self.open_release_btn)
        self.update_status_lbl = label('', 12, ink='dim', wrap=True)
        self._add_row(box, 'settings.update.title', 'settings.update.hint', update_btns)
        box.addWidget(self.update_status_lbl)
        box.addSpacing(8)

        window.update_checked.connect(self._on_update_result)
        window.pref_changed.connect(self._on_pref_changed)
        self._dl_progress.connect(self._on_download_progress)
        self._dl_done.connect(self._on_download_done)

        box = self.section('settings.section.appearance')
        self.theme = Choice()
        self.theme.setAccessibleName(t('settings.theme.title'))
        _refill_choice(self.theme, THEMES, window.prefs.theme)
        self.theme.setFixedWidth(160)
        self.theme.currentIndexChanged.connect(lambda _: window.set_pref('theme', self.theme.currentData()))
        self._add_row(box, 'settings.theme.title', '', self.theme, True)

        self.language_box = Choice()
        self.language_box.setAccessibleName(t('settings.language.title'))
        _refill_choice(self.language_box, LANGUAGES, window.prefs.language, translate_label=False)
        self.language_box.setFixedWidth(160)
        self.language_box.currentIndexChanged.connect(
            lambda _: window.set_pref('language', self.language_box.currentData()))
        self._add_row(box, 'settings.language.title', 'settings.language.hint', self.language_box)

        box = self.section('settings.section.hotkeys')
        for n, (key, desc_key) in enumerate((('F8', 'settings.hotkey.f8'),
                                             ('F10', 'settings.hotkey.f10'),
                                             ('F12', 'settings.hotkey.f12'))):
            chip = label(key, 13, True, ink='chip')
            chip.setAlignment(Qt.AlignCenter)
            chip.setFixedSize(52, 26)
            self._add_row(box, desc_key, '', chip, n == 0)
        self.show_launcher()

    def section(self, title_key: str):
        card = surface('inset')
        box = layout(card, margins=(18, 12, 18, 6))
        name = label(t(title_key), 16)
        name.setFont(font(16, True, serif=True))
        box.addWidget(name)
        self.body.addWidget(card)
        self._section_titles.append((name, title_key))
        return box

    def _add_row(self, box, title_key: str, hint_key: str, widget: QWidget, first: bool = False):
        title_lbl, hint_lbl = row(box, t(title_key), t(hint_key) if hint_key else '', widget, first)
        self._row_labels.append((title_lbl, hint_lbl, title_key, hint_key))

    def retranslate(self):
        self.banner.set_text(t('settings.banner'))
        self.intro_lbl.setText(t('settings.intro'))
        for lbl, key in self._section_titles:
            lbl.setText(t(key))
        for title_lbl, hint_lbl, title_key, hint_key in self._row_labels:
            title_lbl.setText(t(title_key))
            if hint_lbl is not None and hint_key:
                hint_lbl.setText(t(hint_key))
        self.launcher_btn.setText(t('settings.launcher.pick_btn'))
        self.export_diag_btn.setText(t('settings.diag.btn'))
        self.export_diag_btn.setAccessibleName(t('settings.diag.btn'))
        self.check_update_btn.setText(t('settings.update.check_btn'))
        self.check_update_btn.setAccessibleName(t('settings.update.check_btn'))
        self.download_update_btn.setText(t('settings.update.install_btn'))
        self.download_update_btn.setAccessibleName(t('settings.update.install_btn'))
        self.open_release_btn.setText(t('settings.update.download_btn'))
        self.open_release_btn.setAccessibleName(t('settings.update.download_btn'))
        self.after_run_box.setAccessibleName(t('settings.after_run.title'))
        _refill_choice(self.after_run_box, AFTER_RUN_CHOICES, self.window_.prefs.after_run)
        self.on_fail_box.setAccessibleName(t('settings.on_fail.title'))
        _refill_choice(self.on_fail_box, ON_FAIL_CHOICES, self.window_.prefs.on_fail)
        self.theme.setAccessibleName(t('settings.theme.title'))
        _refill_choice(self.theme, THEMES, self.window_.prefs.theme)
        self.language_box.setAccessibleName(t('settings.language.title'))
        _refill_choice(self.language_box, LANGUAGES, self.window_.prefs.language, translate_label=False)
        self.show_launcher()
        if self._last_update_result is not None:
            self._on_update_result(self._last_update_result)

    def show_launcher(self):
        chosen = self.window_.prefs.launcher
        if chosen and install.find(chosen, ()) is None:
            self.launcher_lbl.setText(t('settings.launcher.missing', path=chosen))
        else:
            self.launcher_lbl.setText(t('settings.launcher.using', path=chosen) if chosen else t('settings.launcher.auto'))

    def pick_launcher(self):
        path, _ = QFileDialog.getOpenFileName(
            self.window_,
            t('settings.launcher.dialog_title'),
            self.window_.prefs.launcher,
            t('settings.launcher.dialog_filter'),
        )
        if not path:
            return
        if install.find(path, ()) is None:
            self.launcher_lbl.setText(t('settings.launcher.invalid'))
            return
        self.window_.set_pref('launcher', path)
        self.show_launcher()

    def _on_pref_changed(self, name: str):
        if name == 'after_run':
            vals = [v for v, _ in AFTER_RUN_CHOICES]
            if self.window_.prefs.after_run in vals:
                with QSignalBlocker(self.after_run_box):
                    self.after_run_box.setCurrentIndex(vals.index(self.window_.prefs.after_run))
        elif name == 'on_fail':
            vals = [v for v, _ in ON_FAIL_CHOICES]
            if self.window_.prefs.on_fail in vals:
                with QSignalBlocker(self.on_fail_box):
                    self.on_fail_box.setCurrentIndex(vals.index(self.window_.prefs.on_fail))
        elif name == 'language':
            vals = [v for v, _ in LANGUAGES]
            if self.window_.prefs.language in vals:
                with QSignalBlocker(self.language_box):
                    self.language_box.setCurrentIndex(vals.index(self.window_.prefs.language))

    def export_diagnostic(self):
        path, err = self.window_.export_diagnostic_bundle()
        if err or path is None:
            self.diag_status_lbl.setText(err or t('settings.diag.failed'))
            return
        self.diag_status_lbl.setText(t('settings.diag.exported', path=path))
        open_folder(path.parent)

    def check_update(self):
        self.check_update_btn.setEnabled(False)
        self.update_status_lbl.setText(t('settings.update.checking'))
        self.download_update_btn.hide()
        self.open_release_btn.hide()
        self.window_.check_updates()

    def _on_update_result(self, result):
        self._last_update_result = result
        self.check_update_btn.setEnabled(not self._downloading)
        if result.status == 'update_available':
            self._release_url = result.html_url
            self._download_info = result.best_download() if hasattr(result, 'best_download') else ('', '', 0)
            self.update_status_lbl.setText(
                t('settings.update.available', latest=result.latest_version, current=result.current_version))
            self.download_update_btn.setVisible(bool(self._download_info[1]))
            self.open_release_btn.show()
        elif result.status == 'up_to_date':
            self._release_url = ''
            self._download_info = ('', '', 0)
            self.download_update_btn.hide()
            self.update_status_lbl.setText(t('settings.update.up_to_date', current=result.current_version))
            self.open_release_btn.hide()
        else:
            self._release_url = ''
            self._download_info = ('', '', 0)
            self.download_update_btn.hide()
            self.update_status_lbl.setText(result.error or t('settings.update.failed'))
            self.open_release_btn.hide()

    def download_and_update(self):
        name, url, size = self._download_info
        if not url or self._downloading:
            return
        self._downloading = True
        self.download_update_btn.setEnabled(False)
        self.check_update_btn.setEnabled(False)
        dest = paths.HOME / 'runtime' / 'updates' / (name or 'SPH-update.zip')

        def _worker():
            try:
                saved = updater.download_update(
                    url,
                    dest,
                    expected_size=size,
                    on_progress=lambda d, tot: self._dl_progress.emit(d, tot),
                )
                self._dl_done.emit(saved, '')
            except Exception as exc:
                self._dl_done.emit(None, str(exc))

        threading.Thread(target=_worker, name='sph-update-dl', daemon=True).start()

    def _on_download_progress(self, downloaded: int, total: int):
        done_mb = f'{downloaded / (1024 * 1024):.1f}'
        if total > 0:
            total_mb = f'{total / (1024 * 1024):.1f}'
            self.update_status_lbl.setText(t('settings.update.downloading', done=done_mb, total=total_mb))
        else:
            self.update_status_lbl.setText(t('settings.update.downloading_unknown', done=done_mb))

    def _on_download_done(self, saved_path, err: str):
        self._downloading = False
        if err or saved_path is None:
            self.download_update_btn.setEnabled(True)
            self.check_update_btn.setEnabled(True)
            self.update_status_lbl.setText(t('settings.update.download_failed', error=err or ''))
            return
        inst_dir, exe = updater.detect_install_dir()
        if exe is not None and str(saved_path).lower().endswith('.zip'):
            try:
                updater.launch_updater(saved_path, install_dir=inst_dir, relaunch=True)
            except Exception as exc:
                self.download_update_btn.setEnabled(True)
                self.check_update_btn.setEnabled(True)
                self.update_status_lbl.setText(t('settings.update.download_failed', error=str(exc)))
                return
            self.update_status_lbl.setText(t('settings.update.applying'))
            self.window_.close()
        else:
            self.download_update_btn.setEnabled(True)
            self.check_update_btn.setEnabled(True)
            self.update_status_lbl.setText(t('settings.update.downloaded_dev', path=saved_path))

    def open_release_page(self):
        if self._release_url:
            QDesktopServices.openUrl(QUrl(self._release_url))
