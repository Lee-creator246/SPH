"""主窗口：左边是导航，右边是页面。快捷键、主题和各页面共用的东西也在这里。"""
from __future__ import annotations

import ctypes
import sys
import time

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import FluentIcon as Icon, Theme, isDarkTheme, setTheme, setThemeColor
from qframelesswindow import FramelessWindow

from . import i18n, paths, prefs as prefs_store, skin, updater, version
from .i18n import t
from .controller import Controller
from .helpers import Helpers
from .kit import Button, Glyph, Mark, NavItem, colors, label, layout

F8, F10, F12 = 0x77, 0x79, 0x7B
WIDE, NARROW = 204, 64              # 侧边栏展开和收起时的宽度
FOLD_BELOW = 1080                   # 窗口比这窄就自动收起侧边栏
THEMES = {'dark': Theme.DARK, 'light': Theme.LIGHT, 'system': Theme.AUTO}


class Hotkeys(QTimer):
    """在游戏里也要能按 F8、F10、F12，所以直接看键盘状态。"""

    pressed = Signal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setInterval(28)
        self.held = {F8: False, F10: False, F12: False}
        self.timeout.connect(self.look)

    @staticmethod
    def down(key: int) -> bool:
        return sys.platform == 'win32' and bool(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000)

    def look(self):
        for key, before in self.held.items():
            now = self.held[key] = self.down(key)
            if now and not before:
                self.pressed.emit(key)


class Sidebar(skin.NightWall):
    def __init__(self, window: 'MainWindow'):
        super().__init__()
        self.window_ = window
        self.items: dict[str, NavItem] = {}
        self.folded = False
        column = layout(self, margins=(0, 8, 1, 10))
        head = layout(None, True, (18, 0, 14, 0), 9)
        self.mark = Mark()
        self.name = label('SPH', 20, ink='night')
        self.name.setFont(skin.latin('caps', 21))
        self.fold_btn = Button('fold', '', Icon.LAYOUT, self.toggle, 28)
        self.fold_btn.setFixedWidth(28)
        self.fold_btn.tint = '#c4d3ff'
        self.fold_btn.refresh()
        self.fold_btn.setAccessibleName(t('app.sidebar.fold'))
        self.fold_btn.setToolTip(t('app.sidebar.fold'))
        head.addWidget(self.mark)
        head.addWidget(self.name, 1)
        head.addWidget(self.fold_btn)
        column.addLayout(head)
        self.gap = QWidget()                # 艺术字画在这一块的背景上
        column.addWidget(self.gap)
        self.top, self.low = (layout(None, margins=(9, 3, 8, 3), gap=3) for _ in range(2))
        column.addLayout(self.top)
        column.addStretch()
        # 正在跑的东西从哪一页都能停
        self.power = Button('power', '', Icon.PAUSE_BOLD, window.halt, 42)
        self.power.set_tone('red')
        self.power.hide()
        holder = layout(None, margins=(14, 0, 14, 8))
        holder.addWidget(self.power)
        column.addLayout(holder)
        column.addLayout(self.low)
        self.fold(False)

    def add(self, key: str, title: str, icon, low: bool = False):
        item = self.items[key] = NavItem(title, icon)
        item.clicked.connect(lambda *_: self.window_.open_page(key))
        (self.low if low else self.top).addWidget(item)

    def toggle(self):
        self.fold(not self.folded)
        self.window_.place_title()

    def fold(self, on: bool):
        self.folded = on
        self.setFixedWidth(NARROW if on else WIDE)
        self.gap.setFixedHeight(10 if on else 68)
        self.mark.setVisible(not on)
        self.name.setVisible(not on)
        for item in self.items.values():
            item.fit(on)
        self.show_power(self.power.toolTip())

    def pick(self, key: str):
        for k, item in self.items.items():
            item.setChecked(k == key)

    def retranslate(self):
        fold_tip = t('app.sidebar.fold')
        self.fold_btn.setAccessibleName(fold_tip)
        self.fold_btn.setToolTip(fold_tip)
        for key, nav_key in (
                ('dragon', 'nav.dragon'),
                ('tasks', 'nav.tasks'),
                ('logs', 'nav.logs'),
                ('settings', 'nav.settings'),
                ('about', 'nav.about')):
            if key in self.items:
                self.items[key].set_title(t(nav_key))

    def show_power(self, text: str):
        """空的就藏起来。"""
        self.power.setToolTip(text)
        self.power.setAccessibleName(text)
        self.power.setText('' if self.folded else text)
        self.power.setVisible(bool(text))


class MainWindow(FramelessWindow):
    pref_changed = Signal(str)
    noted = Signal(str)             # 「日志」页的一行
    update_checked = Signal(object)  # 检查更新结果（UpdateResult）

    def __init__(self, make_toolbox=None, icon: str = ''):
        super().__init__()
        self.prefs = prefs_store.load(paths.CONFIG)
        i18n.set_lang(self.prefs.language)
        setTheme(THEMES[self.prefs.theme])
        setThemeColor(skin.ACCENT, save=False)
        self.setObjectName('shell')
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle(t('app.title', version=version.NAME))
        if icon:
            self.setWindowIcon(QIcon(icon))
        self.setMinimumSize(960, 640)

        self.helpers = Helpers(self.prefs, parent=self)
        self.dragon = Controller(self, make_toolbox)
        self.pages: dict[str, QWidget] = {}
        self.wide = True

        root = layout(self, True)
        self.sidebar = Sidebar(self)
        root.addWidget(self.sidebar)
        right = QWidget()
        root.addWidget(right, 1)
        self.content = skin.Stage()
        self.content.setObjectName('content')
        # 标题栏那一条也用同一张背景，所以把页面放进 Stage 里、上面空出来
        layout(right).addWidget(self.content)
        self.content.setContentsMargins(0, 44, 0, 0)
        self._build_title()
        self._build_pages()

        self.helpers.said.connect(self.note)
        self.helpers.changed.connect(self.refresh)
        self.keys = Hotkeys(self)
        self.keys.pressed.connect(self._on_key)
        self.keys.timeout.connect(self.dragon.watch)
        self.files = QTimer(self)           # 调试用的暂停文件
        self.files.timeout.connect(self.dragon.remote)
        self.dress()
        room = self.screen().availableGeometry()
        self.resize(min(1300, room.width()), min(880, room.height()))
        self.move(max(room.left(), room.center().x() - self.width() // 2),
                  max(room.top(), room.center().y() - self.height() // 2))
        self.open_page('dragon')
        self.apply_debug_overlay(self.prefs.debug_overlay)
        self._unsub_lang = i18n.on_lang_change(self._on_lang_changed)
        self.refresh()

    # ---- 搭起来 ----
    def _build_title(self):
        bar = self.titleBar
        bar.setFixedHeight(44)
        self.state = label('', 12, True, ink='dim')
        words = layout(None, True, (18, 0, 0, 0), 14)
        words.addWidget(label(f'SPH  {version.NAME}', 12, True, ink='dim'))
        words.addWidget(self.state)
        bar.hBoxLayout.insertLayout(0, words)

    def _build_pages(self):
        from .about import AboutPage
        from .journal import JournalPage
        from .page import DragonPage
        from .settings import SettingsPage
        from .solo import SoloPage
        for key, title, icon, low, make in (
                ('dragon', t('nav.dragon'), Icon.PLAY_SOLID, False, lambda: DragonPage(self, self.dragon)),
                ('tasks', t('nav.tasks'), Icon.MIX_VOLUMES, False, lambda: SoloPage(self, self.pages['dragon'])),
                ('logs', t('nav.logs'), Icon.DOCUMENT, False, lambda: JournalPage(self)),
                ('settings', t('nav.settings'), Icon.SETTING, True, lambda: SettingsPage(self)),
                ('about', t('nav.about'), Icon.INFO, True, lambda: AboutPage(self))):
            self.sidebar.add(key, title, icon, low)
            self.pages[key] = make()
            self.content.addWidget(self.pages[key])

    @property
    def solo(self):
        return self.pages.get('tasks')

    def open_page(self, key: str):
        self.content.setCurrentWidget(self.pages[key])
        self.sidebar.pick(key)

    # ---- 主题 ----
    def dress(self):
        """按现在的主题重新上色。"""
        self._dark = isDarkTheme()          # 先记下：换样式表会再触发 changeEvent
        self.setStyleSheet(skin.stylesheet(colors()))
        for part in self.findChildren(Glyph):
            part.refresh()
        for part in self.findChildren(Button):
            part.refresh()
        for item in self.sidebar.items.values():
            item.recolor()
        ink = colors()['ink']
        for button in (self.titleBar.minBtn, self.titleBar.maxBtn, self.titleBar.closeBtn):
            button.setNormalColor(ink)
            if button is not self.titleBar.closeBtn:
                button.setHoverColor(ink)
                button.setPressedColor(ink)
                button.setHoverBackgroundColor(colors()['hover'])
        for page in self.pages.values():
            if hasattr(page, 'apply_theme'):
                page.apply_theme()

    def changeEvent(self, event):
        super().changeEvent(event)
        # 跟随系统时，系统换了深浅色
        if event.type() == QEvent.PaletteChange and getattr(self, '_dark', None) not in (None, isDarkTheme()):
            self.dress()

    # ---- 设置 ----
    def set_pref(self, name: str, value):
        if getattr(self.prefs, name) == value:
            return
        setattr(self.prefs, name, value)
        prefs_store.save(paths.CONFIG, self.prefs)
        if name == 'theme':
            setTheme(THEMES[value])
            self.dress()
        elif name == 'language':
            i18n.set_lang(value)
        elif name == 'debug_overlay':
            self.apply_debug_overlay(bool(value))
        self.helpers.refresh()
        self.pref_changed.emit(name)

    def _on_lang_changed(self, _lang: str):
        self.retranslate()

    def retranslate(self):
        """切换语言后刷新窗口、侧边栏、所有页面和悬浮层文案。"""
        self.setWindowTitle(t('app.title', version=version.NAME))
        self.sidebar.retranslate()
        for page in self.pages.values():
            if hasattr(page, 'retranslate'):
                page.retranslate()
        self.refresh()

    def apply_debug_overlay(self, enabled: bool):
        """同步调试识别框悬浮层模式（兼容旧版 overlay）。"""
        dragon_page = self.pages.get('dragon')
        overlay = getattr(dragon_page, 'overlay', None)
        if overlay is None:
            return
        set_mode = getattr(overlay, 'set_mode', None)
        if callable(set_mode):
            try:
                set_mode('debug_boxes' if enabled else 'status')
            except Exception:
                pass

    def toggle_debug_overlay(self):
        """切换调试识别框悬浮层（F12 或设置开关）。"""
        self.set_pref('debug_overlay', not self.prefs.debug_overlay)

    def check_updates(self, *, opener=None):
        """非阻塞检查 GitHub Releases 更新，结果通过 update_checked 信号回到主线程。"""
        return updater.check_updates_async(self.update_checked.emit, opener=opener)

    def export_diagnostic_bundle(self, out_path=None):
        """一键导出诊断包（延迟导入 dragon.evidence.export_diagnostic_zip）。"""
        try:
            from . import evidence
            fn = getattr(evidence, 'export_diagnostic_zip', None)
            if not callable(fn):
                return None, t('app.diag.unsupported')
            result_path = fn(out_path) if out_path is not None else fn()
            return result_path, ''
        except Exception as exc:
            return None, t('app.diag.failed', error=exc)

    # ---- 状态 ----
    def refresh(self):
        """启停以后，标题栏、侧边栏和单项任务页跟着变。"""
        solo = self.solo
        running = self.dragon.active
        helping = solo.power_title() if solo is not None else ''
        self.state.setText(
            t('app.state.paused') if self.dragon.paused
            else t('app.state.running') if running
            else t('app.state.helping') if helping
            else t('app.state.idle'))
        self.sidebar.show_power(helping or (t('app.power.stop_f8') if running else ''))
        if solo is not None:
            solo.follow_helpers()

    def note(self, text: str):
        self.noted.emit(f'{time.strftime("%H:%M:%S")}  {text}')

    def nudge(self):
        """任务做完，任务栏图标闪一下。"""
        QApplication.alert(self)

    # ---- 停和暂停 ----
    def halt(self):
        """F8 和侧边栏的停止：只负责停，不会开始任何东西。"""
        if self.dragon.active:
            self.pages['dragon']._on_stop_clicked()
        if self.helpers.active:
            self.helpers.stop()
            self.note(t('app.state.stopped'))
        self.refresh()

    def _on_key(self, key: int):
        if key == F8:
            self.halt()
        elif key == F12:
            self.toggle_debug_overlay()
        elif self.dragon.active:
            self.dragon.pause_key.emit()

    # ---- 窗口 ----
    def showEvent(self, event):
        super().showEvent(event)
        self.keys.start()
        self.files.start(500)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, 'sidebar'):
            return
        wide = self.width() >= FOLD_BELOW
        if wide != self.wide:               # 只在跨过这条线时动，平时听用户的
            self.wide = wide
            self.sidebar.fold(not wide)
        self.place_title()

    def place_title(self):
        """标题栏只盖住右边，侧边栏要能点。"""
        side = self.sidebar.width()
        self.titleBar.move(side, 0)
        self.titleBar.resize(self.width() - side, self.titleBar.height())
        self.titleBar.raise_()

    def closeEvent(self, event):
        if getattr(self, '_unsub_lang', None):
            self._unsub_lang()
            self._unsub_lang = None
        self.keys.stop()
        self.files.stop()
        self.helpers.shutdown()
        self.dragon.shutdown()
        event.accept()
