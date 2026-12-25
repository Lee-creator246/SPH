"""一条龙运行时盖在游戏画面上的进度（类似 BetterGI 的提示）。

- 半透明、鼠标穿透、从不抢焦点：游戏一直是最前面的窗口，点击会穿过它落到游戏上。
- 脚本截的是游戏窗口自己的画面（WGC），这层提示不会被截进去，不影响识别。
- 只在一条龙运行中、游戏窗口在最前面时显示，跟着游戏窗口移动；放在画面左侧中间，避开小地图和底部按钮。
"""
from collections import deque
import ctypes
from ctypes import wintypes
import sys

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QWidget

from sph import window

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000
HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOACTIVATE = 0x10
SWP_SHOWWINDOW = 0x40
HINT = 'F10 暂停 / 继续 · F8 立即停止'

_USER32 = None
if sys.platform == 'win32':
    _USER32 = ctypes.WinDLL('user32', use_last_error=True)
    _USER32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT)
    _USER32.SetWindowPos.restype = wintypes.BOOL
    _USER32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    _USER32.GetWindowRect.restype = wintypes.BOOL
    _USER32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    _USER32.GetWindowLongW.restype = wintypes.LONG
    _USER32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    _USER32.SetWindowLongW.restype = wintypes.LONG


def game_rect():
    """游戏客户区在屏幕上的位置（物理像素）；游戏不在最前面、最小化或找不到时返回 None。"""
    try:
        hwnd = window.find_game()
        return window.client(hwnd) if hwnd and window.in_front(hwnd) else None
    except Exception:
        return None


class Overlay(QWidget):
    LINES = 4

    def __init__(self, locate=game_rect):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
                         | Qt.NoDropShadowWindowHint)
        self.setWindowTitle('SPH 进度')
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.locate = locate
        self.active = False
        self.name = '一条龙'
        self.title = ''
        self.state = ''
        self.lines = deque(maxlen=self.LINES)
        self.placed = None
        self.timer = QTimer(self)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self.follow)
        self.big = QFont()
        self.big.setPixelSize(15)
        self.big.setBold(True)
        self.small = QFont()
        self.small.setPixelSize(12)

    # 一条龙页面调用 ------------------------------------------------------
    def begin(self, name='一条龙'):
        self.active = True
        self.name = name
        self.title, self.state = name, '运行中'
        self.lines.clear()
        self.timer.start()
        self.follow()

    def step(self, name):
        self.title = f'{self.name} · {name}' if name else self.name
        self.update()

    def note(self, text):
        if self.active and text:
            self.lines.append(text)
            self.update()

    def set_paused(self, paused):
        self.state = '已暂停 · 按 F10 接着做' if paused else '运行中'
        self.update()

    def end(self, text):
        if not self.active:
            return
        self.state = '已结束'
        self.note(text)
        QTimer.singleShot(5000, self._finish)

    def dispose(self):
        """主窗口关闭时调用：不再跟随，立即关掉。"""
        self.active = False
        self.timer.stop()
        self.close()

    def _finish(self):
        if self.state == '已结束':
            self.active = False
            self.timer.stop()
            self.hide()

    # 跟着游戏窗口 --------------------------------------------------------
    def size_for(self, width):
        """按字体算出需要的高度（逻辑像素）。"""
        rows = QFontMetrics(self.big).height() * 2 + QFontMetrics(self.small).height() * (self.LINES + 1)
        return width, rows + 24

    def follow(self):
        rect = self.locate() if self.active else None
        if rect is None:
            if self.isVisible():
                self.hide()
            return
        x, y, w, h = rect
        ratio = self.devicePixelRatioF() or 1.0
        width, height = self.size_for(max(320, int(w * .30 / ratio)))
        place = (x + 16, y + int(h * .40), int(width * ratio), int(height * ratio))
        if not self.isVisible():
            # 先告诉 Qt 位置再显示，否则第一次显示时会被放到屏幕正中（2026-12-17 实机压在了 CLICK TO START 上）
            self.setGeometry(int(place[0] / ratio), int(place[1] / ratio), width, height)
            self.show()
            self._click_through()
        self.placed = place
        now = self.actual()
        if now is None or any(abs(a - b) > 2 for a, b in zip(now, place)):
            try:
                # 用物理像素定位，避免高分屏缩放算错位置；每次都和实际位置核对，被挪走就挪回来
                if _USER32 is not None:
                    _USER32.SetWindowPos(int(self.winId()), HWND_TOPMOST, *place,
                                         SWP_NOACTIVATE | SWP_SHOWWINDOW)
            except Exception:
                pass

    def actual(self):
        """窗口现在实际的位置（物理像素）；拿不到时返回 None。"""
        try:
            if _USER32 is None:
                return None
            rect = wintypes.RECT()
            if not _USER32.GetWindowRect(int(self.winId()), ctypes.byref(rect)):
                return None
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            return None

    def _click_through(self):
        """再确认一次：鼠标穿透、不激活、不占任务栏。"""
        try:
            if _USER32 is None:
                return
            hwnd = int(self.winId())
            style = _USER32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _USER32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_LAYERED
                                   | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    # 画 -----------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(QColor(205, 181, 124, 150))
        p.setBrush(QColor(8, 12, 26, 185))
        p.drawRect(box)
        left, top, width = 12, 10, self.width() - 24
        big = QFontMetrics(self.big)
        small = QFontMetrics(self.small)
        p.setFont(self.big)
        p.setPen(QColor(255, 255, 255))
        p.drawText(left, top + big.ascent(), big.elidedText(self.title, Qt.ElideRight, width))
        top += big.height()
        paused = self.state.startswith('已暂停')
        p.setPen(QColor(255, 196, 92) if paused else QColor(120, 214, 170))
        p.drawText(left, top + big.ascent(), big.elidedText(self.state, Qt.ElideRight, width))
        top += big.height() + 2
        p.setFont(self.small)
        p.setPen(QColor(230, 232, 236))
        for line in self.lines:
            p.drawText(left, top + small.ascent(), small.elidedText(line, Qt.ElideRight, width))
            top += small.height()
        p.setPen(QColor(160, 166, 178))
        p.drawText(left, self.height() - 10 - small.descent(), small.elidedText(HINT, Qt.ElideRight, width))
        p.end()
