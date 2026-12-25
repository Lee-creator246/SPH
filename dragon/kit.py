"""界面上反复用的小部件：文字、图标、按钮、开关、下拉框。颜色和画法都在 skin.py。"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStyle, QStyleOptionButton,
                               QVBoxLayout)
from qfluentwidgets import CheckBox, ComboBox, ScrollArea, SpinBox, SwitchButton, setCustomStyleSheet

from . import skin
from .skin import colors, font

__all__ = ['Button', 'Check', 'Choice', 'Glyph', 'Mark', 'NavItem', 'Number', 'caption', 'colors', 'font', 'glyph', 'label',
           'layout', 'rule', 'scroll', 'surface', 'toggle']


# ---- 排版 ----

def layout(parent, horizontal: bool = False, margins=(0, 0, 0, 0), gap: int = 0):
    made = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    made.setSpacing(gap)
    made.setContentsMargins(*margins)
    return made


def surface(name: str = 'panel') -> QFrame:
    """一块底板，样子由 skin 按名字决定。"""
    made = QFrame()
    made.setObjectName(name)
    return made


def rule(box) -> None:
    line = surface('divider')
    line.setFixedHeight(1)
    box.addWidget(line)


def scroll() -> ScrollArea:
    """只能上下滚的区域，内容放进 widget()。"""
    area, inside = ScrollArea(), surface('clear')
    area.setObjectName('scroll')
    area.setWidget(inside)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setFrameShape(QFrame.NoFrame)
    for part in (inside, area.viewport()):
        part.setAutoFillBackground(False)
    return area


# ---- 文字 ----

class Line(QLabel):
    """只有一行，放不下就用省略号，完整的字在悬停提示里。"""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text: str):
        self.setToolTip(text)
        super().setText(text)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setPen(self.palette().windowText().color())
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(self.font()).elidedText(self.text(), Qt.ElideRight, self.width()))


class Paragraph(QLabel):
    """会换行的说明。Qt 在滚动区域里常把高度算小，最后一行被切掉，所以按现在的宽度自己定高度。"""

    def __init__(self):
        super().__init__()
        self.setWordWrap(True)

    def settle(self):
        if not self.isVisible() or self.width() < 40:
            return
        room = QRect(0, 0, self.contentsRect().width(), 10_000)
        need = self.fontMetrics().boundingRect(room, Qt.TextWordWrap, self.text()).height() if self.text() else 0
        extra = self.height() - self.contentsRect().height()
        self.setMinimumHeight(need + extra + (2 if need else 0))

    def setText(self, text: str):
        super().setText(text)
        self.settle()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.settle()

    def showEvent(self, event):
        super().showEvent(event)
        self.settle()


FIXED = {'count': 18, 'chip': 21}       # 小标签的高度


def label(text: str = '', size: int = 14, bold: bool = False, ink: str = 'text', wrap: bool = False, elide: bool = False) -> QLabel:
    """一段文字。ink 是颜色的名字，由 skin 的样式表决定。"""
    made = Line() if elide else Paragraph() if wrap else QLabel()
    made.setAttribute(Qt.WA_TransparentForMouseEvents)
    made.setTextFormat(Qt.PlainText)
    made.setFont(font(size, bold))
    made.setProperty('ink', ink)
    if elide:
        made.setMinimumHeight(size + 6)
    if ink in FIXED:
        made.setFixedHeight(FIXED[ink])
        made.setAlignment(Qt.AlignCenter)
    made.setText(text)
    return made


def caption(text: str = '') -> QLabel:
    return label(text, 13, ink='dim', wrap=True)


# ---- 图标和按钮 ----

def glyph(icon, color: str, size: int) -> QPixmap:
    """单色图标，按两倍大小画，高分屏上不糊。"""
    wide = size * 2
    made = icon.icon(color=QColor(colors().get(color, color))).pixmap(QSize(wide, wide))
    made.setDevicePixelRatio(made.width() / size if made.width() else 2)
    return made


class Glyph(QLabel):
    def __init__(self, icon, color: str = 'ink', size: int = 16):
        super().__init__()
        self.symbol, self.tint = icon, color
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.refresh()

    def refresh(self):
        self.setPixmap(glyph(self.symbol, self.tint, self.width()))


class Button(QPushButton):
    """kind 决定样子：go、power 是画出来的牌子，其他的由样式表管。"""

    def __init__(self, kind: str, text: str = '', icon=None, slot=None, height: int = 34):
        super().__init__(text)
        self.kind, self.symbol = kind, icon
        self.tone = 'dark' if kind == 'power' else 'main'
        self.tint = 'goink' if kind == 'go' else 'ink'
        self.setProperty('kind', kind)
        self.setFixedHeight(height)
        self.setFont(font(13))
        self.setIconSize(QSize(14, 14))
        self.setCursor(Qt.PointingHandCursor)
        if slot:
            self.clicked.connect(lambda *_: slot())
        self.refresh()

    def refresh(self):
        self.setIcon(QIcon(glyph(self.symbol, self.tint, 16)) if self.symbol else QIcon())

    def set_tone(self, tone: str):
        """main、dark、red、green，只对画出来的牌子有用。"""
        self.tone = tone
        self.tint = 'goink' if tone == 'main' else '#ffffff'
        self.setProperty('tone', tone)
        self.style().unpolish(self)
        self.style().polish(self)
        self.refresh()
        self.update()

    def paintEvent(self, event):
        if self.kind in ('go', 'power'):
            option = QStyleOptionButton()
            self.initStyleOption(option)
            p = QPainter(self)
            skin.paint_plate(p, self.rect(), self.tone, enabled=self.isEnabled(), down=self.isDown(),
                             hover=bool(option.state & QStyle.State_MouseOver))
            p.end()
        super().paintEvent(event)


class NavItem(Button):
    """侧边栏的一行：图标和名字，收起来时只剩图标。"""

    def __init__(self, title: str, icon):
        super().__init__('nav', height=48)
        self.caption = label(title, 15, True, ink='nightdim')
        self.caption.setFont(font(15, True, serif=True))
        self.glyph = Glyph(icon, '#aab6d6', 17)
        self.setAccessibleName(title)
        self.setCheckable(True)
        row = layout(self, True, (18, 0, 30, 0), 12)
        row.addWidget(self.glyph)
        row.addWidget(self.caption, 1)
        self.toggled.connect(self.recolor)

    def set_title(self, title: str):
        self.caption.setText(title)
        self.setAccessibleName(title)
        if not self.caption.isVisible():
            self.setToolTip(title)

    def fit(self, folded: bool):
        self.caption.setVisible(not folded)
        self.layout().setContentsMargins(*((0, 0, 0, 0) if folded else (18, 0, 30, 0)))
        self.setToolTip(self.accessibleName() if folded else '')

    def recolor(self, *_):
        on = self.isChecked()
        self.glyph.tint = '#1c46c0' if on else '#c4d3ff'
        self.glyph.refresh()
        self.caption.setStyleSheet('color:' + ('#0b1330' if on else '#eef2ff'))

    def paintEvent(self, _event):
        skin.paint_nav(QPainter(self), self.rect(), on=self.isChecked(), hover=self.underMouse(), focus=self.hasFocus())


# ---- 设置用的控件 ----

def toggle(checked: bool, title: str) -> SwitchButton:
    """拉杆样子的开关，不带文字。title 给读屏软件和悬停提示用。"""
    made = SwitchButton()
    made.setOnText('')
    made.setOffText('')
    made.label.hide()
    made.hBox.setSpacing(0)
    made.setFixedWidth(46)
    made.setChecked(checked)
    made.setToolTip(title)
    lever = made.indicator
    for part in (made, lever):
        part.setAccessibleName(title)
    lever._drawBackground = lambda p: skin.paint_lever(p, lever.rect(), lever.sliderX, lever.isChecked(),
                                                       lever.isEnabled(), lever.underMouse())
    lever._drawCircle = lambda p: None      # 滑块已经和底一起画好了
    return made


class Choice(ComboBox):
    """下拉框。放不下时用省略号收尾，完整文字在悬停提示里。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        setCustomStyleSheet(self, *skin.control_sheets('ComboBox'))

    def setText(self, text):
        super().setText(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        full = self.currentText()
        self.setToolTip(full)
        # 左边留白和右边的箭头一共占 44 像素
        QPushButton.setText(self, self.fontMetrics().elidedText(full, Qt.ElideRight, self.width() - 44))

    def _createComboMenu(self):
        menu = super()._createComboMenu()
        setCustomStyleSheet(menu, *skin.menu_sheets())
        return menu


class Number(SpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        setCustomStyleSheet(self, *skin.control_sheets('SpinBox'))

    def snug(self):
        """刚好放得下最大的那个数，不让最后一位被上下按钮挡住。两个按钮和内边距共占 104。"""
        text = max((self.prefix() + self.textFromValue(v) + self.suffix() for v in (self.minimum(), self.maximum())), key=len)
        self.ensurePolished()
        self.setFixedWidth(104 + self.fontMetrics().horizontalAdvance(text))


class Check(CheckBox):
    """带文字的勾选框，样子和一条龙清单里的一样。"""

    def paintEvent(self, _event):
        p = QPainter(self)
        skin.paint_tick(p, 0, (self.height() - 26) / 2, self.isChecked(), enabled=self.isEnabled(),
                        focus=self.hasFocus(), hover=self.underMouse())
        p.setOpacity(1 if self.isEnabled() else .5)
        p.setPen(QColor(colors()['ink']))
        p.setFont(self.font())
        p.drawText(self.rect().adjusted(30, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())

    def sizeHint(self):
        return QSize(38 + self.fontMetrics().horizontalAdvance(self.text()), 28)

    minimumSizeHint = sizeHint

    def hitButton(self, pos):
        return self.rect().contains(pos)


class Mark(QLabel):
    """侧边栏左上角的四角星。"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(24, 24)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor('#dfc78e'))
        painter.drawEllipse(self.rect().adjusted(5, 5, -6, -6))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#f6ebca'))
        skin.star(painter, 12, 12, 11)


