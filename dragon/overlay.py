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
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from sph import window
from sph.boxes import BUS, BoxBus, CANONICAL_H, CANONICAL_W

from .i18n import t, tr_text

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
VK_F12 = 0x7B
HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOACTIVATE = 0x10
SWP_SHOWWINDOW = 0x40
HINT = 'F10 暂停 / 继续 · F8 立即停止 · F12 切换悬浮层'
MODES = ('off', 'status', 'debug_boxes')
MODE_LABELS = {'off': '隐藏', 'status': '状态栏', 'debug_boxes': '识别框调试'}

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
    _USER32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
    _USER32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _USER32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    _USER32.GetAsyncKeyState.restype = ctypes.c_short


def game_rect():
    """游戏客户区在屏幕上的位置（物理像素）；游戏不在最前面、最小化或找不到时返回 None。"""
    try:
        hwnd = window.find_game()
        return window.client(hwnd) if hwnd and window.in_front(hwnd) else None
    except Exception:
        return None


class Overlay(QWidget):
    LINES = 4
    STATUS_INTERVAL_MS = 400
    DEBUG_INTERVAL_MS = 60

    def __init__(self, locate=game_rect, bus: BoxBus | None = None, mode: str = 'status', hotkey: bool = True):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
                         | Qt.NoDropShadowWindowHint)
        self.setWindowTitle(t('overlay.window_title'))
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.locate = locate
        self.bus = bus if bus is not None else BUS
        self.mode = mode if mode in MODES else 'status'
        self.hotkey_enabled = hotkey
        self._f12_down = False
        self.capture_excluded = False
        self._card_rect: tuple[int, int, int, int] | None = None
        self.active = False
        self.name = t('nav.dragon')
        self.title = ''
        self.state = ''
        self._state_kind = ''
        self.lines = deque(maxlen=self.LINES)
        self.placed = None
        self.timer = QTimer(self)
        self.timer.setInterval(self.DEBUG_INTERVAL_MS if self.mode == 'debug_boxes' else self.STATUS_INTERVAL_MS)
        self.timer.timeout.connect(self.follow)
        self.big = QFont()
        self.big.setPixelSize(15)
        self.big.setBold(True)
        self.small = QFont()
        self.small.setPixelSize(12)

    # 模式切换（off / status / debug_boxes）------------------------------
    def set_mode(self, mode: str) -> str:
        """设置悬浮层显示模式：'off' / 'status' / 'debug_boxes'。"""
        if mode not in MODES:
            raise ValueError(f'未知悬浮层模式：{mode!r}（可选：{MODES}）')
        self.mode = mode
        self.timer.setInterval(self.DEBUG_INTERVAL_MS if mode == 'debug_boxes' else self.STATUS_INTERVAL_MS)
        self.follow()
        self.update()
        return self.mode

    def cycle_mode(self) -> str:
        """循环切换模式：status -> debug_boxes -> off -> status。"""
        idx = MODES.index(self.mode)
        return self.set_mode(MODES[(idx + 1) % len(MODES)])

    def poll_hotkey(self) -> bool:
        """轮询全局 F12 按键（上升沿触发模式循环）。"""
        if not self.hotkey_enabled or _USER32 is None:
            return False
        try:
            pressed = bool(_USER32.GetAsyncKeyState(VK_F12) & 0x8000)
        except Exception:
            return False
        triggered = pressed and not self._f12_down
        self._f12_down = pressed
        if triggered:
            self.cycle_mode()
        return triggered

    # 一条龙页面调用 ------------------------------------------------------
    def begin(self, name=None):
        self.active = True
        self.name = t('nav.dragon') if name is None else tr_text(name)
        self._state_kind = 'running'
        self.title, self.state = self.name, t('overlay.state.running')
        self.lines.clear()
        self.timer.start()
        self.follow()

    def step(self, name):
        shown = tr_text(name) if name else ''
        self.title = f'{self.name} · {shown}' if shown else self.name
        self.update()

    def note(self, text):
        if self.active and text:
            self.lines.append(text)
            self.update()

    def set_paused(self, paused):
        self._state_kind = 'paused' if paused else 'running'
        self.state = t('overlay.state.paused') if paused else t('overlay.state.running')
        self.update()

    def end(self, text):
        if not self.active:
            return
        self._state_kind = 'ended'
        self.state = t('overlay.state.ended')
        self.note(text)
        QTimer.singleShot(5000, self._finish)

    def retranslate(self):
        self.setWindowTitle(t('overlay.window_title'))
        if self._state_kind == 'paused':
            self.state = t('overlay.state.paused')
        elif self._state_kind == 'running':
            self.state = t('overlay.state.running')
        elif self._state_kind == 'ended':
            self.state = t('overlay.state.ended')
        self.update()

    def dispose(self):
        """主窗口关闭时调用：不再跟随，立即关掉。"""
        self.active = False
        self.timer.stop()
        self.close()

    def _finish(self):
        if self._state_kind == 'ended' or self.state == t('overlay.state.ended'):
            self.active = False
            self.timer.stop()
            self.hide()

    # 跟着游戏窗口 --------------------------------------------------------
    def size_for(self, width):
        """按字体算出需要的高度（逻辑像素）。"""
        rows = QFontMetrics(self.big).height() * 2 + QFontMetrics(self.small).height() * (self.LINES + 1)
        return width, rows + 24

    def follow(self):
        if self.active:
            self.poll_hotkey()
        if not self.active or self.mode == 'off':
            if self.isVisible():
                self.hide()
            return
        rect = self.locate()
        if rect is None:
            if self.isVisible():
                self.hide()
            return
        x, y, w, h = rect
        ratio = self.devicePixelRatioF() or 1.0
        card_w, card_h = self.size_for(max(320, int(w * .30 / ratio)))
        if self.mode == 'debug_boxes':
            place = (x, y, w, h)
            logic_w, logic_h = max(1, int(w / ratio)), max(1, int(h / ratio))
            self._card_rect = (int(16 / ratio), int(h * .40 / ratio), card_w, card_h)
        else:
            place = (x + 16, y + int(h * .40), int(card_w * ratio), int(card_h * ratio))
            logic_w, logic_h = card_w, card_h
            self._card_rect = None
        if not self.isVisible():
            # 先告诉 Qt 位置再显示，否则第一次显示时会被放到屏幕正中（2026-12-17 实机压在了 CLICK TO START 上）
            self.setGeometry(int(place[0] / ratio), int(place[1] / ratio), logic_w, logic_h)
            self.show()
            self._click_through()
        elif self.placed != place:
            self.setGeometry(int(place[0] / ratio), int(place[1] / ratio), logic_w, logic_h)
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
        if self.mode == 'debug_boxes':
            self.update()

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

    def _exclude_from_capture(self) -> bool:
        """设置 WDA_EXCLUDEFROMCAPTURE，确保悬浮层与识别框绝不被 WGC/BitBlt 截入画面。"""
        try:
            if _USER32 is None:
                return False
            ok = bool(_USER32.SetWindowDisplayAffinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE))
            self.capture_excluded = ok
            return ok
        except Exception:
            self.capture_excluded = False
            return False

    def _click_through(self):
        """再确认一次：鼠标穿透、不激活、不占任务栏、且不被截屏捕获。"""
        try:
            if _USER32 is None:
                return
            hwnd = int(self.winId())
            style = _USER32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _USER32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_LAYERED
                                   | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass
        self._exclude_from_capture()

    # 画 -----------------------------------------------------------------
    def _paint_card(self, p: QPainter, card: QRectF):
        p.setPen(QColor(205, 181, 124, 150))
        p.setBrush(QColor(8, 12, 26, 185))
        p.drawRect(card)
        left, top, width = int(card.left()) + 12, int(card.top()) + 10, max(40, int(card.width()) - 24)
        big = QFontMetrics(self.big)
        small = QFontMetrics(self.small)
        p.setFont(self.big)
        p.setPen(QColor(255, 255, 255))
        p.drawText(left, top + big.ascent(), big.elidedText(self.title, Qt.ElideRight, width))
        top += big.height()
        paused = self._state_kind == 'paused' or self.state.startswith('已暂停') or self.state.startswith('Paused')
        p.setPen(QColor(255, 196, 92) if paused else QColor(120, 214, 170))
        p.drawText(left, top + big.ascent(), big.elidedText(self.state, Qt.ElideRight, width))
        top += big.height() + 2
        p.setFont(self.small)
        p.setPen(QColor(230, 232, 236))
        for line in self.lines:
            p.drawText(left, top + small.ascent(), small.elidedText(line, Qt.ElideRight, width))
            top += small.height()
        p.setPen(QColor(160, 166, 178))
        p.drawText(left, int(card.bottom()) - 10 - small.descent(),
                   small.elidedText(t('overlay.hint'), Qt.ElideRight, width))

    def _paint_debug_boxes(self, p: QPainter):
        boxes, aim = self.bus.snapshot()
        sx = self.width() / float(CANONICAL_W)
        sy = self.height() / float(CANONICAL_H)
        small = QFontMetrics(self.small)
        p.setFont(self.small)

        for box in boxes:
            color = QColor(box.color)
            if not color.isValid():
                color = QColor('#00e676')
            fill = QColor(color)
            fill.setAlpha(28)
            rect = QRectF(box.x1 * sx, box.y1 * sy, max(2.0, box.w * sx), max(2.0, box.h * sy))
            p.setPen(QPen(color, 2.0))
            p.setBrush(fill)
            p.drawRect(rect)

            tag = f'{box.label} {box.score:.2f}'
            tw = small.horizontalAdvance(tag) + 8
            th = small.height() + 4
            tx = max(2.0, min(self.width() - tw - 2.0, rect.left()))
            ty = rect.top() - th - 2.0
            if ty < 2.0:
                ty = rect.top() + 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(8, 12, 26, 210))
            p.drawRect(QRectF(tx, ty, tw, th))
            p.setPen(color)
            p.drawText(int(tx) + 4, int(ty) + 2 + small.ascent(), tag)

        if aim is not None:
            ax, ay = aim[0] * sx, aim[1] * sy
            cross_color = QColor('#ffd54f')
            p.setPen(QPen(cross_color, 1.8))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(ax - 8, ay - 8, 16, 16))
            p.drawLine(int(ax - 14), int(ay), int(ax + 14), int(ay))
            p.drawLine(int(ax), int(ay - 14), int(ax), int(ay + 14))

    def paintEvent(self, _event):
        if self.mode == 'off':
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.mode == 'debug_boxes':
            self._paint_debug_boxes(p)
            if self._card_rect is not None:
                cx, cy, cw, ch = self._card_rect
                card = QRectF(cx, cy, cw, ch).adjusted(.5, .5, -.5, -.5)
            else:
                cw, ch = self.size_for(min(max(240, int(self.width() * .30)), max(240, self.width() - 24)))
                card = QRectF(12, int(self.height() * .40), cw, ch).adjusted(.5, .5, -.5, -.5)
            self._paint_card(p, card)
        else:
            card = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            self._paint_card(p, card)
        p.end()
