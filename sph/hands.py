"""鼠标和键盘。发的是系统级的硬件扫描码，游戏必须在前台。

按键表和 SendInput 的写法改自 MurasakiYou/silver-palace-bureau 的 automation/core/inputs.py
（MIT，Copyright (c) 2026 Murasaki）。
"""
from __future__ import annotations

import ctypes
import logging
import random
import threading
import time
from ctypes import wintypes
from typing import Callable

from . import window

log = logging.getLogger('sph.hands')


class LostFocus(RuntimeError):
    """游戏不在前台了。这一下没有点出去。"""


KEYS = {'esc': 0x01, 'tab': 0x0F, 'enter': 0x1C, 'space': 0x39, 'shift': 0x2A, 'ctrl': 0x1D, 'alt': 0x38}
for _row, _first in (('1234567890', 0x02), ('qwertyuiop', 0x10), ('asdfghjkl', 0x1E), ('zxcvbnm', 0x2C)):
    KEYS.update({key: _first + i for i, key in enumerate(_row)})
KEYS.update({f'f{i}': 0x3A + i for i in range(1, 11)})
BUTTONS = {'left': (0x02, 0x04), 'right': (0x08, 0x10), 'middle': (0x20, 0x40)}
MOVE, WHEEL, DESK, ABSOLUTE = 0x01, 0x0800, 0x4000, 0x8000
GWL_EXSTYLE, WS_EX_TRANSPARENT = -20, 0x20
GA_ROOT, GW_HWNDPREV, DWMWA_CLOAKED = 2, 3, 14


class _Mouse(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('data', wintypes.DWORD),
                ('flags', wintypes.DWORD), ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD), ('flags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [('mouse', _Mouse), ('key', _Key)]


class _Input(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('data', _Either)]


class Win32Port:
    """真正发出去的那一层。测试时换成假的。"""

    def _send(self, item: _Input) -> None:
        if ctypes.WinDLL('user32').SendInput(1, ctypes.byref(item), ctypes.sizeof(_Input)) != 1:
            raise PermissionError('系统不让操作游戏，请用管理员权限打开 SPH')

    def key(self, name: str, down: bool) -> None:
        self._send(_Input(1, _Either(key=_Key(0, KEYS[name], 0x8 | (0 if down else 0x2), 0, 0))))

    def button(self, name: str, down: bool) -> None:
        self._send(_Input(0, _Either(mouse=_Mouse(0, 0, 0, BUTTONS[name][0 if down else 1], 0, 0))))

    def turn(self, dx: int, dy: int) -> None:
        self._send(_Input(0, _Either(mouse=_Mouse(dx, dy, 0, MOVE, 0, 0))))

    def wheel(self, notches: int) -> None:
        self._send(_Input(0, _Either(mouse=_Mouse(0, 0, (120 * notches) & 0xFFFFFFFF, WHEEL, 0, 0))))

    def move(self, x: int, y: int) -> None:
        metric = ctypes.WinDLL('user32').GetSystemMetrics
        left, top, w, h = (metric(i) for i in (76, 77, 78, 79))         # 几个屏幕合起来的范围
        px, py = round((x - left) * 65535 / max(1, w - 1)), round((y - top) * 65535 / max(1, h - 1))
        self._send(_Input(0, _Either(mouse=_Mouse(px, py, 0, MOVE | ABSOLUTE | DESK, 0, 0))))

    def where(self) -> tuple[int, int]:
        point = wintypes.POINT()
        ctypes.WinDLL('user32').GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    def ready(self, hwnd: int) -> bool:
        return window.in_front(hwnd)

    def origin(self, hwnd: int) -> tuple[int, int]:
        return window.client(hwnd)[:2]

    def bounds(self, hwnd: int) -> tuple[int, int, int, int]:
        return window.client(hwnd)

    def clear_at(self, hwnd: int, x: int, y: int) -> bool:
        """屏幕上的 (x, y) 没有被其他窗口挡住（鼠标穿透的悬浮层不算遮挡）。"""
        user32 = ctypes.WinDLL('user32')
        user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = (wintypes.POINT,), wintypes.HWND
        user32.GetAncestor.argtypes, user32.GetAncestor.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
        user32.IsChild.argtypes, user32.IsChild.restype = (wintypes.HWND, wintypes.HWND), wintypes.BOOL
        user32.GetWindowLongW.argtypes, user32.GetWindowLongW.restype = (wintypes.HWND, ctypes.c_int), wintypes.LONG
        user32.GetWindow.argtypes, user32.GetWindow.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
        user32.IsWindowVisible.argtypes, user32.IsWindowVisible.restype = (wintypes.HWND,), wintypes.BOOL
        user32.IsIconic.argtypes, user32.IsIconic.restype = (wintypes.HWND,), wintypes.BOOL
        user32.GetWindowRect.argtypes, user32.GetWindowRect.restype = (wintypes.HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL
        user32.GetWindowTextW.argtypes, user32.GetWindowTextW.restype = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int
        user32.GetClassNameW.argtypes, user32.GetClassNameW.restype = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int

        def belongs(handle: int) -> bool:
            return (handle == hwnd or user32.GetAncestor(handle, GA_ROOT) == hwnd
                    or bool(user32.IsChild(hwnd, handle)) or bool(user32.IsChild(handle, hwnd)))

        def transparent(handle: int) -> bool:
            return bool(user32.GetWindowLongW(handle, GWL_EXSTYLE) & WS_EX_TRANSPARENT)

        def report(blocker: int) -> bool:
            title, cls = ctypes.create_unicode_buffer(128), ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(blocker, title, 128)
            user32.GetClassNameW(blocker, cls, 128)
            log.warning('点击位置 (%d, %d) 被窗口遮挡：hwnd=%s title=%r class=%r', x, y, blocker, title.value, cls.value)
            return False

        hit = user32.WindowFromPoint(wintypes.POINT(x, y))
        if not hit:
            return False
        if belongs(hit):
            return True
        hit_root = user32.GetAncestor(hit, GA_ROOT) or hit
        if not (transparent(hit) or transparent(hit_root)):
            return report(hit)

        # 命中了鼠标穿透层（例如 SPH 自己的进度悬浮窗）：再沿 Z 序往上核对游戏上方有没有真正不穿透的遮挡窗口
        try:
            dwmapi = ctypes.WinDLL('dwmapi')
            dwmapi.DwmGetWindowAttribute.argtypes = (
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            )
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        except OSError:
            dwmapi = None

        root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        seen: set[int] = {hwnd, root}
        cur = user32.GetWindow(root, GW_HWNDPREV)
        rect = wintypes.RECT()
        while cur and cur not in seen and len(seen) < 512:
            seen.add(cur)
            if (not belongs(cur) and user32.IsWindowVisible(cur) and not user32.IsIconic(cur)
                    and not transparent(cur)):
                cloaked = wintypes.DWORD(0)
                if dwmapi is not None:
                    try:
                        dwmapi.DwmGetWindowAttribute(cur, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                    except Exception:
                        pass
                if not cloaked.value and user32.GetWindowRect(cur, ctypes.byref(rect)):
                    if rect.left <= x < rect.right and rect.top <= y < rect.bottom:
                        return report(cur)
            cur = user32.GetWindow(cur, GW_HWNDPREV)
        return True


class Hands:
    """按下去的都记着，停止、出错时一次松开。"""

    CLICK_RETRIES = 3
    IDLE_JITTER = 3
    IDLE_CHECKS = 6
    IDLE_STEP = 0.03

    def __init__(self, port=None, sleep: Callable[[float], object] = time.sleep, restore_cursor: bool = False):
        self.port = port or Win32Port()
        self.sleep = sleep                  # 换成能被「停止」打断的等待
        self.restore_cursor = restore_cursor
        self.held: set[tuple[str, str]] = set()
        self._lock = threading.RLock()

    def _guard(self, hwnd: int) -> None:
        if not self.port.ready(hwnd):
            self.release()
            raise LostFocus('游戏不在前台')

    def press(self, hwnd: int, name: str) -> None:
        with self._lock:
            self._guard(hwnd)
            kind = 'button' if name in BUTTONS else 'key'
            self.held.add((kind, name))     # 先记再按：按到一半出错也松得开
            getattr(self.port, kind)(name, True)

    def _inside(self, hwnd: int) -> None:
        """确保鼠标在游戏窗口内；在外面时先移到窗口中央，避免左键点到别的窗口。"""
        bounds = getattr(self.port, 'bounds', None)
        if not bounds:
            return
        left, top, w, h = bounds(hwnd)
        if w <= 0 or h <= 0:
            return
        cx, cy = self.port.where()
        if not (left <= cx < left + w and top <= cy < top + h):
            self.port.move(left + w // 2, top + h // 2)
            self.sleep(.02)

    def keep(self, hwnd: int, name: str) -> None:
        """一直按着。已经按着就只看看游戏还在不在前台。"""
        with self._lock:
            self._guard(hwnd)
            if not self.holding(name):
                if name == 'left':
                    self._inside(hwnd)
                self.press(hwnd, name)

    def holding(self, name: str) -> bool:
        return ('button' if name in BUTTONS else 'key', name) in self.held

    def lift(self, name: str) -> None:
        with self._lock:
            kind = 'button' if name in BUTTONS else 'key'
            if (kind, name) in self.held:
                getattr(self.port, kind)(name, False)
                self.held.discard((kind, name))

    def release(self) -> None:
        with self._lock:
            for kind, name in tuple(self.held):
                try:
                    getattr(self.port, kind)(name, False)
                except Exception:
                    pass                    # 一个松不开，也要接着松别的
                self.held.discard((kind, name))

    def tap(self, hwnd: int, name: str, hold: float | None = None) -> None:
        self.press(hwnd, name)
        try:
            self.sleep(random.uniform(.05, .09) if hold is None else hold)
        finally:
            self.lift(name)

    def _wait_cursor_idle(self, hwnd: int) -> tuple[int, int] | None:
        """等待用户鼠标停稳（抖动 <= IDLE_JITTER 像素）。超时仍未停稳返回 None。"""
        p0 = self.port.where()
        for _ in range(self.IDLE_CHECKS):
            self._guard(hwnd)
            self.sleep(self.IDLE_STEP)
            p1 = self.port.where()
            if abs(p1[0] - p0[0]) <= self.IDLE_JITTER and abs(p1[1] - p0[1]) <= self.IDLE_JITTER:
                return p1
            p0 = p1
        return None

    def click(self, hwnd: int, x: int, y: int, button: str = 'left') -> None:
        """x、y 是窗口里的像素。移过去停一下再按，冲突时温和重试最多 3 次，点完还原光标位置。"""
        self._guard(hwnd)
        left, top = self.port.origin(hwnd)
        sx, sy = left + x, top + y
        check = getattr(self.port, 'clear_at', None)
        if check and not check(hwnd, sx, sy):
            self.release()
            raise LostFocus('点击位置被其他窗口遮挡')

        last_pos = (sx, sy)
        for attempt in range(self.CLICK_RETRIES):
            self._guard(hwnd)
            idle_pos = self._wait_cursor_idle(hwnd)
            if idle_pos is None:
                if attempt < self.CLICK_RETRIES - 1:
                    self.sleep(0.1)
                    continue
                log.warning('用户正在移动鼠标，放弃本次点击')
                self.release()
                raise LostFocus('鼠标被移开了')
            orig_x, orig_y = idle_pos
            self.port.move(sx, sy)
            self.sleep(random.uniform(.05, .09))
            cx, cy = self.port.where()
            last_pos = (cx, cy)
            if abs(cx - sx) > self.IDLE_JITTER or abs(cy - sy) > self.IDLE_JITTER:
                if attempt < self.CLICK_RETRIES - 1:
                    self.sleep(0.1)
                    continue
                log.warning('鼠标落点偏差：目标=(%d, %d) 实际=(%d, %d)', sx, sy, cx, cy)
                self.release()
                raise LostFocus('鼠标被移开了')     # 用户正在用鼠标，这一下不点
            if check and not check(hwnd, cx, cy):
                self.release()
                raise LostFocus('点击位置被其他窗口遮挡')
            self.tap(hwnd, button)
            if self.restore_cursor:
                try:
                    self.sleep(0.06)
                    if self.port.ready(hwnd):
                        ax, ay = self.port.where()
                        rx, ry = orig_x + (ax - cx), orig_y + (ay - cy)
                        if (rx, ry) != (ax, ay):
                            self.port.move(rx, ry)
                except Exception:
                    pass
            return
        log.warning('鼠标落点偏差：目标=(%d, %d) 实际=(%d, %d)', sx, sy, last_pos[0], last_pos[1])
        self.release()
        raise LostFocus('鼠标被移开了')

    def drag(self, hwnd: int, start: tuple[int, int], end: tuple[int, int]) -> None:
        """按住左键慢慢拖过去。拖太快游戏会当成点一下。"""
        self._guard(hwnd)
        left, top = self.port.origin(hwnd)
        self.port.move(left + start[0], top + start[1])
        self.sleep(.08)
        self.press(hwnd, 'left')
        try:
            self.sleep(.15)
            for i in range(1, 13):
                self._guard(hwnd)
                self.port.move(*(left + round(start[0] + (end[0] - start[0]) * i / 12),
                                 top + round(start[1] + (end[1] - start[1]) * i / 12)))
                self.sleep(.02)
            self.sleep(.15)
        finally:
            self.lift('left')

    def turn(self, hwnd: int, dx: int, dy: int = 0, whole: bool = False) -> None:
        """转视角。平时分成小段；whole 是一次发完，旅馆里要量准转了多少度时用（分段发，游戏有时会重复计数）。"""
        self._guard(hwnd)
        if whole:
            self.port.turn(dx, dy)
            return
        steps = max(1, max(abs(dx), abs(dy)) // 60)
        for i in range(steps):
            self._guard(hwnd)
            self.port.turn(dx * (i + 1) // steps - dx * i // steps, dy * (i + 1) // steps - dy * i // steps)
            self.sleep(.008)

    def wheel(self, hwnd: int, notches: int, x: int, y: int) -> None:
        """滚轮只对鼠标底下的列表起作用，所以先移过去。"""
        self._guard(hwnd)
        left, top = self.port.origin(hwnd)
        self.port.move(left + x, top + y)
        self.sleep(.05)
        for _ in range(abs(notches)):
            self._guard(hwnd)
            self.port.wheel(1 if notches > 0 else -1)
            self.sleep(.04)
