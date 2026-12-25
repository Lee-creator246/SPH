"""截游戏窗口的画面。

首选 windows-capture（MIT）包装的系统截图接口：游戏一出新画面就送来，被别的窗口挡住也能截。
它用不了时改用 PrintWindow，写法改自 MurasakiYou/silver-palace-bureau 的 automation/core/capture.py
（MIT，Copyright (c) 2026 Murasaki）。
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from typing import Callable, Protocol

import numpy as np

from . import window

log = logging.getLogger('sph.capture')


class NoPicture(RuntimeError):
    """现在截不到能用的画面。不要点任何东西，等一会儿再试。"""


class Source(Protocol):
    name: str
    def next(self, newer_than: float, timeout: float) -> tuple[np.ndarray, float] | None: ...
    def close(self) -> None: ...


class StreamSource:
    """系统送来的画面流。只留最新一张。"""
    name = '系统截图'

    def __init__(self, hwnd: int):
        from windows_capture import WindowsCapture
        self._news = threading.Condition()
        self._image: np.ndarray | None = None
        self._at, self._closed, self._stale_since = 0., False, 0.
        self._inset = None
        self.hwnd = hwnd
        feed = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd)

        @feed.event
        def on_frame_arrived(frame, control):
            image = np.ascontiguousarray(frame.frame_buffer[:, :, :3])      # 复制一份，原来那块马上会被重用
            with self._news:
                self._image, self._at, self._stale_since = image, time.monotonic(), 0.
                self._news.notify_all()

        @feed.event
        def on_closed():
            with self._news:
                self._closed = True
                self._news.notify_all()

        self._control = feed.start_free_threaded()

    def next(self, newer_than, timeout):
        # 静态窗口（启动器、菜单）不会一直重绘，只要流还活着，等够 newer_than 再稍等一小会儿仍无新帧，最新那张就是当下画面；
        # 但如果连续超过 Camera.STALE 秒都等不到比 newer_than 更新的帧，视为截图流卡死，交给 Camera 重连或回退 PrintWindow。
        with self._news:
            if self._image is None:
                self._news.wait_for(lambda: self._closed or self._image is not None and self._at > newer_than, timeout)
            elif self._at <= newer_than:
                wait = min(timeout, max(0., newer_than - time.monotonic()) + .25)
                self._news.wait_for(lambda: self._closed or self._at > newer_than, wait)
            if self._closed or self._image is None:
                return None
            now = time.monotonic()
            if self._at <= newer_than:
                if now < newer_than:
                    return None
                if newer_than > 0.:
                    if not self._stale_since:
                        self._stale_since = now
                    elif now - self._stale_since >= Camera.STALE:
                        raise NoPicture('截图流长时间无新画面')
            else:
                self._stale_since = 0.
            image = self._image
        return self._inside(image), time.monotonic()

    def _inside(self, image: np.ndarray) -> np.ndarray:
        """送来的画面带标题栏和边框，切掉。"""
        x, y, w, h = window.client(self.hwnd)
        if w < 8 or h < 8:
            raise NoPicture('窗口已最小化或无效')
        if image.shape[:2] == (h, w):
            return image
        rect = wintypes.RECT()
        # 看得见的边框（不含阴影），和送来的画面一样大
        done = ctypes.WinDLL('dwmapi').DwmGetWindowAttribute(wintypes.HWND(self.hwnd), 9, ctypes.byref(rect),
                                                             ctypes.sizeof(rect))
        if done:
            window.user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
        left, top = max(0, x - rect.left), max(0, y - rect.top)
        part = image[top:top + h, left:left + w]
        if part.shape[:2] != (h, w):
            raise NoPicture('窗口大小正在变')
        return part

    def close(self):
        try:
            self._control.stop()
        except Exception:
            log.debug('截图流已经停了', exc_info=True)


class PrintSource:
    """让窗口把自己画到一张图上。慢一些，但不挑系统版本。"""
    name = '窗口绘制'

    class _Header(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('width', wintypes.LONG), ('height', wintypes.LONG),
                    ('planes', wintypes.WORD), ('bits', wintypes.WORD), ('compression', wintypes.DWORD),
                    ('bytes', wintypes.DWORD), ('xppm', wintypes.LONG), ('yppm', wintypes.LONG),
                    ('used', wintypes.DWORD), ('important', wintypes.DWORD), ('colors', wintypes.DWORD * 3)]

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.gdi = gdi = ctypes.WinDLL('gdi32')
        self.user = user = ctypes.WinDLL('user32')
        handle, number = ctypes.c_void_p, ctypes.c_int
        for call, args, result in (
                (user.GetDC, (handle,), handle), (user.ReleaseDC, (handle, handle), number),
                (user.PrintWindow, (handle, handle, wintypes.UINT), wintypes.BOOL),
                (gdi.CreateCompatibleDC, (handle,), handle),
                (gdi.CreateCompatibleBitmap, (handle, number, number), handle),
                (gdi.SelectObject, (handle, handle), handle), (gdi.DeleteObject, (handle,), wintypes.BOOL),
                (gdi.DeleteDC, (handle,), wintypes.BOOL),
                (gdi.GetDIBits, (handle, handle, wintypes.UINT, wintypes.UINT, handle, handle, wintypes.UINT), number)):
            call.argtypes, call.restype = args, result

    def next(self, newer_than, timeout):
        early = newer_than - time.monotonic()
        if early > timeout:
            time.sleep(max(0., timeout))
            return None
        if early > 0:
            time.sleep(early)                       # 现画现截，等到时间就行
        _, _, w, h = window.client(self.hwnd)
        if w < 8 or h < 8:
            return None
        screen = self.user.GetDC(self.hwnd)
        canvas = self.gdi.CreateCompatibleDC(screen)
        bitmap = self.gdi.CreateCompatibleBitmap(screen, w, h)
        before = self.gdi.SelectObject(canvas, bitmap)
        try:
            if not self.user.PrintWindow(self.hwnd, canvas, 1 | 2):     # 只要里面那块，连显卡画的也要
                return None
            self.gdi.SelectObject(canvas, before)                       # 取像素前要先放下
            head = self._Header(size=40, width=w, height=-h, planes=1, bits=32)
            image = np.empty((h, w, 4), np.uint8)
            if not self.gdi.GetDIBits(canvas, bitmap, 0, h, image.ctypes.data, ctypes.byref(head), 0):
                return None
            return image[:, :, :3].copy(), time.monotonic()
        finally:
            self.gdi.SelectObject(canvas, before)
            self.gdi.DeleteObject(bitmap)
            self.gdi.DeleteDC(canvas)
            self.user.ReleaseDC(self.hwnd, screen)

    def close(self):
        pass


class Camera:
    """要一张画面。首选方式坏了就换备用的，过一阵再试首选的。"""
    RETRY = 20.         # 用备用方式多少秒后，再试一次首选方式
    STALE = 4.          # 多久没有新画面，就重新连接

    def __init__(self, sources: tuple[Callable[[int], Source], ...] = (StreamSource, PrintSource)):
        self._makers = sources
        self._source: Source | None = None
        self._rank, self._hwnd, self._since = 0, 0, 0.

    @property
    def method(self) -> str:
        return self._source.name if self._source else ''

    def close(self) -> None:
        if self._source:
            self._source.close()
        self._source = None

    def _open(self, hwnd: int, rank: int) -> None:
        self.close()
        self._source = self._makers[rank](hwnd)
        self._rank, self._hwnd, self._since = rank, hwnd, time.monotonic()

    def shoot(self, hwnd: int, newer_than: float = 0., timeout: float = 1.) -> tuple[np.ndarray, float]:
        """比 newer_than 更新的一张画面，和它到手的时间。点完以后用点击的时间当 newer_than，就不会看到旧画面。"""
        now = time.monotonic()
        if self._source and (hwnd != self._hwnd or self._rank and now - self._since > self.RETRY):
            self.close()
        ranks = [self._rank] if self._source else []
        ranks += [r for r in range(len(self._makers)) if r not in ranks]
        why = ''
        for rank in ranks:
            try:
                if not self._source or self._rank != rank:
                    self._open(hwnd, rank)
                got = self._source.next(newer_than, timeout)
                if got is None:
                    raise NoPicture('没有新画面')
                if got[0][::16, ::16].max() < 4:
                    raise NoPicture('画面全黑')
                return got
            except Exception as error:
                why = str(error) or type(error).__name__
                log.info('%s截不到：%s', self.method or f'方式 {rank + 1} ', why)
                self.close()
        raise NoPicture(f'截不到游戏画面（{why}）')
