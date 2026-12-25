"""设置页：外观、启动游戏、战斗习惯。每个任务自己的设置在一条龙和单项任务里。"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QFileDialog, QWidget
from qfluentwidgets import FluentIcon as Icon

from sph import install

from . import skin
from .kit import Button, Choice, caption, font, label, layout, rule, scroll, surface, toggle

THEMES = (('dark', '深色'), ('light', '浅色'), ('system', '跟随系统'))


def row(box, title: str, hint: str, widget: QWidget, first: bool = False):
    """一行设置：左边说明，右边控件。"""
    if not first:
        rule(box)
    line = layout(None, True, (0, 11, 0, 11), 14)
    texts = layout(None, gap=3)
    texts.addWidget(label(title, 14, True, wrap=True))
    if hint:
        texts.addWidget(label(hint, 12, ink='dim', wrap=True))
    line.addLayout(texts, 1)
    line.addWidget(widget, 0, Qt.AlignVCenter)
    box.addLayout(line)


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


class SettingsPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_ = window
        outer = layout(self, margins=(16, 14, 16, 14))
        frame = skin.Frame()
        outer.addWidget(frame)
        root = layout(frame, margins=(24, 16, 14, 14), gap=12)
        root.addWidget(skin.Banner('设置', 'Settings'))
        root.addWidget(caption('改了马上生效，自动保存。每个任务自己的设置在「一条龙」和「单项任务」里。'))
        area = scroll()
        root.addWidget(area, 1)
        self.body = layout(area.widget(), margins=(0, 0, 10, 8), gap=14)
        self.body.setAlignment(Qt.AlignTop)

        box = self.section('启动游戏')
        self.launcher_btn = Button('secondary', '选择位置', Icon.FOLDER, self.pick_launcher, 32)
        self.launcher_lbl = label('', 12, ink='dim', wrap=True)
        row(box, '官方启动器', '自动从系统里找。找不到，或者装了几个时，在这里选 Launcher.exe。', self.launcher_btn, True)
        box.addWidget(self.launcher_lbl)
        box.addSpacing(10)
        row(box, '自动领小月卡', '进游戏时弹出小月卡就领掉。没买的不受影响。', switch(window, 'monthly', '自动领小月卡'))

        box = self.section('战斗')
        row(box, '自动化解', '敌人的攻击可以化解时，自动按化解。', switch(window, 'guard', '自动化解'), True)
        row(box, '自动闪避', '来不及化解的攻击，往旁边闪。', switch(window, 'dodge', '自动闪避'))

        box = self.section('外观')
        self.theme = Choice()
        self.theme.setAccessibleName('主题')
        for value, text in THEMES:
            self.theme.addItem(text, userData=value)
        self.theme.setCurrentIndex([v for v, _ in THEMES].index(window.prefs.theme))
        self.theme.setFixedWidth(160)
        self.theme.currentIndexChanged.connect(lambda _: window.set_pref('theme', self.theme.currentData()))
        row(box, '主题', '', self.theme, True)

        box = self.section('按键')
        for n, (key, what) in enumerate((('F8', '立即停下，不会开始任何东西。在游戏里也能按。'),
                                         ('F10', '暂停或继续一条龙、单项任务（暂停时会先松开按住的键）。'))):
            chip = label(key, 13, True, ink='chip')
            chip.setAlignment(Qt.AlignCenter)
            chip.setFixedSize(52, 26)
            row(box, what, '', chip, n == 0)
        self.show_launcher()

    def section(self, title: str):
        card = surface('inset')
        box = layout(card, margins=(18, 12, 18, 6))
        name = label(title, 16)
        name.setFont(font(16, True, serif=True))
        box.addWidget(name)
        self.body.addWidget(card)
        return box

    def show_launcher(self):
        chosen = self.window_.prefs.launcher
        if chosen and install.find(chosen, ()) is None:
            self.launcher_lbl.setText(f'选过的启动器不在了，会自动找：{chosen}')
        else:
            self.launcher_lbl.setText(f'现在用：{chosen}' if chosen else '现在：自动找')

    def pick_launcher(self):
        path, _ = QFileDialog.getOpenFileName(self.window_, '选择《白银之城》官方启动器', self.window_.prefs.launcher,
                                              '启动器 (*.exe)')
        if not path:
            return
        if install.find(path, ()) is None:
            self.launcher_lbl.setText('这不是《白银之城》的启动器，请选 Launcher.exe。')
            return
        self.window_.set_pref('launcher', path)
        self.show_launcher()
