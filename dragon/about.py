"""关于页：这是什么、风险、参考过的项目、更新记录。"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QWidget
from qfluentwidgets import FluentIcon as Icon

from . import paths, skin, version
from .kit import Button, Choice, caption, font, label, layout, rule, scroll, surface

# 名字、用在哪里、地址、许可证
CREDITS = (
    ('MaaSP', '查找启动器的办法', 'YXHXianYu/MaaSP', 'MIT'),
    ('silver-palace-bureau', '页面和战斗识别的思路', 'MurasakiYou/silver-palace-bureau', 'MIT'),
    ('sp-auto-coffee', '咖啡工坊的配方和算法', 'Qian0318/sp-auto-coffee', 'MIT'),
    ('silverpalace-auto', '红藤秘弈的规则', 'Gloaming02/silverpalace-auto', 'MIT'),
    ('windows-capture', '截取游戏窗口的画面', 'NiiightmareXD/windows-capture', 'MIT'),
    ('PyQt-Fluent-Widgets', '界面控件', 'zhiyiYo/PyQt-Fluent-Widgets', 'GPL-3.0'),
    ('OK-SP', '最早的版本以它为底子，现在的代码已经重写', 'Els00Qan/ok-sp', '没有许可证'),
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
    def __init__(self, window):
        super().__init__()
        outer = layout(self, margins=(16, 14, 16, 14))
        frame = skin.Frame()
        outer.addWidget(frame)
        root = layout(frame, margins=(24, 16, 14, 14), gap=12)
        root.addWidget(skin.Banner('关于', 'About'))
        area = scroll()
        root.addWidget(area, 1)
        self.body = layout(area.widget(), margins=(0, 0, 10, 8), gap=14)
        self.body.setAlignment(Qt.AlignTop)

        box = self.section(f'SPH · Silver Palace Helper　{version.NAME}')
        box.addWidget(caption('《白银之城》的日常助手：看屏幕认页面，再像人一样点鼠标、按键盘。不改游戏文件，不读游戏内存。'))
        box.addSpacing(8)

        box = self.section('使用前请知道')
        box.addWidget(label('SPH 是玩家自己做的第三方工具，与《白银之城》官方无关。', 14, True, wrap=True))
        box.addSpacing(4)
        box.addWidget(caption('游戏的公平运营声明不允许使用自动化工具，用了有可能被处罚，甚至封号。用不用由你决定，后果也由你承担。'
                              'SPH 免费，任何收费的都不是我们发的。'))
        box.addSpacing(8)

        box = self.section('更新记录')
        self.notes = dict(releases())
        self.pick = Choice()
        self.pick.setAccessibleName('选择版本')
        self.pick.addItems(list(self.notes))
        self.pick.setFixedWidth(320)
        self.text = label('', 13, wrap=True)
        self.pick.currentTextChanged.connect(lambda head: self.text.setText(self.notes.get(head, '')))
        self.text.setText(next(iter(self.notes.values()), '没有找到更新记录。'))
        box.addWidget(self.pick)
        box.addSpacing(8)
        box.addWidget(self.text)
        box.addSpacing(8)

        box = self.section('参考过的项目')
        for n, (name, used, repo, licence) in enumerate(CREDITS):
            if n:
                rule(box)
            line = layout(None, True, (0, 9, 0, 9), 12)
            texts = layout(None, gap=2)
            texts.addWidget(label(name, 14, True))
            texts.addWidget(label(f'{used} · {licence}', 12, ink='dim', wrap=True))
            line.addLayout(texts, 1)
            line.addWidget(Button('secondary', '打开', Icon.LINK, lambda at=repo: self.browse(at), 30), 0, Qt.AlignVCenter)
            box.addLayout(line)

    def section(self, title: str):
        card = surface('inset')
        box = layout(card, margins=(18, 12, 18, 6), gap=2)
        name = label(title, 16)
        name.setFont(font(16, True, serif=True))
        box.addWidget(name)
        box.addSpacing(6)
        self.body.addWidget(card)
        return box

    @staticmethod
    def browse(repo: str):
        QDesktopServices.openUrl(QUrl(f'https://github.com/{repo}'))
