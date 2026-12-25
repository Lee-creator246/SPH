"""日志页：一条龙、单项任务和帮手做的每一步。"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QWidget
from qfluentwidgets import FluentIcon as Icon

from . import paths, skin
from .i18n import t
from .kit import Button, caption, colors, font, layout

LINES = 2000        # 页面上最多留这么多行，完整的在文件里


def open_folder(folder: Path) -> str:
    """在资源管理器里打开。返回没打开的原因。"""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
    except (OSError, AttributeError):
        return t('logs.open_failed', folder=folder)
    return ''


class JournalPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_ = window
        outer = layout(self, margins=(16, 14, 16, 14))
        frame = skin.Frame()
        outer.addWidget(frame)
        root = layout(frame, margins=(24, 16, 20, 18), gap=10)
        head = layout(None, True, gap=8)
        self.banner = skin.Banner(t('logs.banner'), 'Journal')
        head.addWidget(self.banner, 1)
        self.copy_btn = Button('secondary', t('logs.btn.copy'), Icon.COPY, self.copy, 30)
        self.folder_btn = Button('secondary', t('logs.btn.folder'), Icon.FOLDER, lambda: self.open(paths.LOGS), 30)
        self.fail_btn = Button('secondary', t('logs.btn.fail_shots'), Icon.PHOTO, lambda: self.open(paths.FAIL), 30)
        for btn in (self.copy_btn, self.folder_btn, self.fail_btn):
            head.addWidget(btn)
        root.addLayout(head)
        self.hint = caption(t('logs.hint'))
        root.addWidget(self.hint)
        self.text = QPlainTextEdit()
        self.text.setObjectName('journal')
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(LINES)
        self.text.setFont(font(13))
        self.text.setAccessibleName(t('logs.banner'))
        self.text.setPlaceholderText(t('logs.placeholder'))
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        root.addWidget(self.text, 1)
        window.noted.connect(self.text.appendPlainText)

    def retranslate(self):
        self.banner.set_text(t('logs.banner'))
        self.copy_btn.setText(t('logs.btn.copy'))
        self.folder_btn.setText(t('logs.btn.folder'))
        self.fail_btn.setText(t('logs.btn.fail_shots'))
        self.hint.setText(t('logs.hint'))
        self.text.setAccessibleName(t('logs.banner'))
        self.text.setPlaceholderText(t('logs.placeholder'))

    def copy(self):
        QApplication.clipboard().setText(self.text.toPlainText())
        self.hint.setText(t('logs.copied'))

    def open(self, folder: Path):
        if why := open_folder(folder):
            self.hint.setText(why)

    def apply_theme(self):
        c = colors()
        self.text.setStyleSheet(
            f'#journal {{background:{c["inset"]}; border:1px solid {c["edge"]}; color:{c["ink"]}; padding:10px}}'
            'QScrollBar:vertical {background:transparent; width:6px; margin:0px}'
            f'QScrollBar::handle:vertical {{background:{c["edge"]}; border-radius:3px; min-height:24px}}'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0px}'
            'QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent}')
