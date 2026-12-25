"""关于页：这是什么、风险、参考过的项目、更新记录。"""
from __future__ import annotations

import re
import threading

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QWidget
from qfluentwidgets import FluentIcon as Icon

from . import paths, skin, updater, version
from .i18n import t
from .kit import Button, Choice, Glyph, caption, colors, font, label, layout, rule, scroll, surface

# 名字、说明键、地址、许可证（空字符串表示无许可证）
CREDITS = (
    ('MaaSP', 'about.credits.maasp', 'YXHXianYu/MaaSP', 'MIT'),
    ('silver-palace-bureau', 'about.credits.bureau', 'MurasakiYou/silver-palace-bureau', 'MIT'),
    ('sp-auto-coffee', 'about.credits.coffee', 'Qian0318/sp-auto-coffee', 'MIT'),
    ('silverpalace-auto', 'about.credits.vine', 'Gloaming02/silverpalace-auto', 'MIT'),
    ('windows-capture', 'about.credits.capture', 'NiiightmareXD/windows-capture', 'MIT'),
    ('PyQt-Fluent-Widgets', 'about.credits.fluent', 'zhiyiYo/PyQt-Fluent-Widgets', 'GPL-3.0'),
    ('OK-SP', 'about.credits.oksp', 'Els00Qan/ok-sp', ''),
)


def releases() -> list[tuple[str, str]]:
    """更新记录按版本分开：（版本，内容）。"""
    try:
        text = (paths.ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
    except OSError:
        return []
    parts = re.split(r'^## +', text, flags=re.M)[1:]
    return [(head.strip(), body.strip()) for head, _, body in (part.partition('\n') for part in parts) if body.strip()]


class AboutPage(QWidget):
    _dl_progress = Signal(int, int)
    _dl_done = Signal(object, str)

    def __init__(self, window):
        super().__init__()
        self.window_ = window
        self._release_url = ''
        self._download_info = ('', '', 0)
        self._downloading = False
        self._last_update_result = None
        self._credit_rows: list[tuple[object, object, str, str]] = []
        outer = layout(self, margins=(16, 14, 16, 14))
        frame = skin.Frame()
        outer.addWidget(frame)
        root = layout(frame, margins=(24, 16, 14, 14), gap=12)
        self.banner = skin.Banner(t('about.banner'), 'About')
        root.addWidget(self.banner)
        area = scroll()
        root.addWidget(area, 1)
        self.body = layout(area.widget(), margins=(0, 0, 10, 8), gap=14)
        self.body.setAlignment(Qt.AlignTop)

        box, _ = self.section(f'{t("app.brand_full")}　{version.NAME}')
        self.intro_lbl = caption(t('about.intro'))
        box.addWidget(self.intro_lbl)
        box.addSpacing(8)
        update_bar = layout(None, True, (0, 2, 0, 4), 10)
        self.check_update_btn = Button('secondary', t('settings.update.check_btn'), Icon.SYNC, self.check_update, 32)
        self.check_update_btn.setAccessibleName(t('settings.update.check_btn'))
        self.update_status_lbl = label('', 12, ink='dim', wrap=True)
        update_bar.addWidget(self.check_update_btn, 0, Qt.AlignVCenter)
        update_bar.addWidget(self.update_status_lbl, 1, Qt.AlignVCenter)
        box.addLayout(update_bar)

        self.update_banner = QFrame()
        self.update_banner.setObjectName('aboutUpdateBanner')
        banner_row = layout(self.update_banner, True, (12, 8, 12, 8), 10)
        banner_row.addWidget(Glyph(Icon.INFO, 'gold', 16), 0, Qt.AlignVCenter)
        banner_texts = layout(None, gap=2)
        self.update_banner_title = label('', 13, True, ink='gold', wrap=True)
        self.update_banner_notes = label('', 12, ink='dim', wrap=True)
        banner_texts.addWidget(self.update_banner_title)
        banner_texts.addWidget(self.update_banner_notes)
        banner_row.addLayout(banner_texts, 1)
        self.download_update_btn = Button('secondary', t('settings.update.install_btn'), Icon.DOWNLOAD, self.download_and_update, 30)
        self.download_update_btn.setAccessibleName(t('settings.update.install_btn'))
        self.download_update_btn.hide()
        banner_row.addWidget(self.download_update_btn, 0, Qt.AlignVCenter)
        self.open_release_btn = Button('secondary', t('about.open_release'), Icon.LINK, self.open_release_page, 30)
        self.open_release_btn.setAccessibleName(t('about.open_release'))
        banner_row.addWidget(self.open_release_btn, 0, Qt.AlignVCenter)
        self.update_banner.hide()
        box.addWidget(self.update_banner)
        box.addSpacing(8)
        window.update_checked.connect(self._on_update_result)
        self._dl_progress.connect(self._on_download_progress)
        self._dl_done.connect(self._on_download_done)

        box, self.notice_title = self.section(t('about.notice.title'))
        self.notice_lead = label(t('about.notice.lead'), 14, True, wrap=True)
        box.addWidget(self.notice_lead)
        box.addSpacing(4)
        self.notice_body = caption(t('about.notice.body'))
        box.addWidget(self.notice_body)
        box.addSpacing(8)

        box, self.changelog_title = self.section(t('about.changelog.title'))
        self.notes = dict(releases())
        self.pick = Choice()
        self.pick.setAccessibleName(t('about.changelog.pick'))
        self.pick.addItems(list(self.notes))
        self.pick.setFixedWidth(320)
        self.text = label('', 13, wrap=True)
        self.pick.currentTextChanged.connect(lambda head: self.text.setText(self.notes.get(head, '')))
        self.text.setText(next(iter(self.notes.values()), t('about.changelog.empty')))
        box.addWidget(self.pick)
        box.addSpacing(8)
        box.addWidget(self.text)
        box.addSpacing(8)

        box, self.credits_title = self.section(t('about.credits.title'))
        for n, (name, used_key, repo, licence) in enumerate(CREDITS):
            if n:
                rule(box)
            line = layout(None, True, (0, 9, 0, 9), 12)
            texts = layout(None, gap=2)
            texts.addWidget(label(name, 14, True))
            desc = label(f'{t(used_key)} · {licence or t("about.credits.no_license")}', 12, ink='dim', wrap=True)
            texts.addWidget(desc)
            line.addLayout(texts, 1)
            open_btn = Button('secondary', t('common.open'), Icon.LINK, lambda at=repo: self.browse(at), 30)
            line.addWidget(open_btn, 0, Qt.AlignVCenter)
            self._credit_rows.append((desc, open_btn, used_key, licence))
            box.addLayout(line)

    def section(self, title: str):
        card = surface('inset')
        box = layout(card, margins=(18, 12, 18, 6), gap=2)
        name = label(title, 16)
        name.setFont(font(16, True, serif=True))
        box.addWidget(name)
        box.addSpacing(6)
        self.body.addWidget(card)
        return box, name

    def retranslate(self):
        self.banner.set_text(t('about.banner'))
        self.intro_lbl.setText(t('about.intro'))
        self.check_update_btn.setText(t('settings.update.check_btn'))
        self.check_update_btn.setAccessibleName(t('settings.update.check_btn'))
        self.download_update_btn.setText(t('settings.update.install_btn'))
        self.download_update_btn.setAccessibleName(t('settings.update.install_btn'))
        self.open_release_btn.setText(t('about.open_release'))
        self.open_release_btn.setAccessibleName(t('about.open_release'))
        self.notice_title.setText(t('about.notice.title'))
        self.notice_lead.setText(t('about.notice.lead'))
        self.notice_body.setText(t('about.notice.body'))
        self.changelog_title.setText(t('about.changelog.title'))
        self.pick.setAccessibleName(t('about.changelog.pick'))
        if not self.notes:
            self.text.setText(t('about.changelog.empty'))
        self.credits_title.setText(t('about.credits.title'))
        for desc, open_btn, used_key, licence in self._credit_rows:
            desc.setText(f'{t(used_key)} · {licence or t("about.credits.no_license")}')
            open_btn.setText(t('common.open'))
        if self._last_update_result is not None:
            self._on_update_result(self._last_update_result)

    def check_update(self):
        self.check_update_btn.setEnabled(False)
        self.update_status_lbl.setText(t('settings.update.checking'))
        self.update_banner.hide()
        self.window_.check_updates()

    def _on_update_result(self, result):
        self._last_update_result = result
        self.check_update_btn.setEnabled(not self._downloading)
        if result.status == 'update_available':
            self._release_url = result.html_url
            self._download_info = result.best_download() if hasattr(result, 'best_download') else ('', '', 0)
            self.update_status_lbl.setText(t('about.update.short_available', latest=result.latest_version))
            self.update_banner_title.setText(
                t('settings.update.available', latest=result.latest_version, current=result.current_version))
            summary = result.notes.splitlines()[0].strip() if result.notes else t('about.update.default_notes')
            self.update_banner_notes.setText(summary)
            self.download_update_btn.setVisible(bool(self._download_info[1]))
            self.update_banner.show()
        elif result.status == 'up_to_date':
            self._release_url = ''
            self._download_info = ('', '', 0)
            self.download_update_btn.hide()
            self.update_status_lbl.setText(t('about.update.up_to_date', current=result.current_version))
            self.update_banner.hide()
        else:
            self._release_url = ''
            self._download_info = ('', '', 0)
            self.download_update_btn.hide()
            self.update_status_lbl.setText(result.error or t('settings.update.failed'))
            self.update_banner.hide()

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

    def apply_theme(self):
        c = colors()
        self.update_banner.setStyleSheet(
            f'#aboutUpdateBanner {{background:{c["chip"]}; border:1px solid {c["gold"]}; border-radius:2px}}')

    @staticmethod
    def browse(repo: str):
        QDesktopServices.openUrl(QUrl(f'https://github.com/{repo}'))
