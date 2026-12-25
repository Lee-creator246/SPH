"""一条龙的「暂停 / 继续」。不能导入 PySide6。"""
from __future__ import annotations

import ctypes
import logging
import threading
import time


def slept() -> float:
    """开机以来一共睡眠了多少秒：总时间减去醒着的时间。查不到按没睡过算。"""
    try:
        kernel = ctypes.WinDLL('kernel32')          # 自己开一份，不改大家共用的返回类型
        kernel.GetTickCount64.restype = ctypes.c_ulonglong
        awake = ctypes.c_ulonglong()
        if not kernel.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return 0.
        return kernel.GetTickCount64() / 1000 - awake.value / 1e7
    except Exception:
        return 0.


class Pause:
    """工作线程每次看画面、动手以前都先经过 hold()；暂停时停在那里，点「继续」后从原处接着做。

    停住前先做 before 里登记的事（松开按住的键）。界面线程从不在这里等。
    电脑睡眠也当成暂停：醒来后先松开按键，睡掉的时间不算进任何期限。
    """

    def __init__(self):
        self._go = threading.Event()
        self._go.set()
        self._lock = threading.Lock()
        self._since: float | None = None
        self._total = 0.
        self._slept = slept()
        self.before: list = []

    def pause(self) -> None:
        with self._lock:
            if self._since is None:
                self._since = time.monotonic()
                self._go.clear()

    def resume(self) -> None:
        with self._lock:
            if self._since is not None:
                self._total += time.monotonic() - self._since
                self._since = None
            self._go.set()

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    def total(self) -> float:
        """到现在一共暂停了多少秒，包括正在暂停的和电脑睡眠的。"""
        self.woke()
        with self._lock:
            return self._total + (time.monotonic() - self._since if self._since is not None else 0.)

    def _release(self) -> None:
        for release in tuple(self.before):
            try:
                release()
            except Exception:
                pass

    def woke(self) -> float:
        """上次看过以后电脑睡了多久，并把它算进暂停的时间。"""
        now = slept()
        with self._lock:
            gone, self._slept = now - self._slept, now
            if gone < 2:
                return 0.
            if self._since is None:         # 正在暂停的那段本来就算着
                self._total += gone
        return gone

    def hold(self) -> None:
        if threading.current_thread() is threading.main_thread():
            return
        if self.woke():
            logging.warning('电脑刚从睡眠中醒来，重新识别画面')
            self._release()
        if self._go.is_set():
            return
        self._release()
        self._go.wait()                     # 叫停时控制器会先 resume()，不会一直卡在这里


PAUSE = Pause()
