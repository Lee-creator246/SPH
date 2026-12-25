"""日志页：一条龙、单项任务和帮手做的每一步。"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QWidget
from qfluentwidgets import FluentIcon as Icon

from . import paths, skin
from .kit import Button, caption, colors, font, layout

LINES = 2000        # 页面上最多留这么多行，完整的在文件里


def open_folder(folder: Path) -> str:
    """在资源管理器里打开。返回没打开的原因。"""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
    except (OSError, AttributeError):
        return f'没能打开文件夹：{folder}'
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
        head.addWidget(skin.Banner('日志', 'Journal'), 1)
        for text, icon, slot in (('复制', Icon.COPY, self.copy), ('日志文件夹', Icon.FOLDER, lambda: self.open(paths.LOGS)),
                                 ('出错截图', Icon.PHOTO, lambda: self.open(paths.FAIL))):
            head.addWidget(Button('secondary', text, icon, slot, 30))
        root.addLayout(head)
        self.hint = caption('打开 SPH 以后的全部过程。截图里的 UID 和昵称会自动涂黑，发给别人前还是请看一眼。')
        root.addWidget(self.hint)
        self.text = QPlainTextEdit()
        self.text.setObjectName('journal')
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(LINES)
        self.text.setFont(font(13))
        self.text.setAccessibleName('日志内容')
        self.text.setPlaceholderText('还没有记录')
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        root.addWidget(self.text, 1)
        window.noted.connect(self.text.appendPlainText)

    def copy(self):
        QApplication.clipboard().setText(self.text.toPlainText())
        self.hint.setText('已复制全部日志。')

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
