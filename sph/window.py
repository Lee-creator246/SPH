"""找游戏窗口、看它在不在前台、把它切到前台。

改自 MurasakiYou/silver-palace-bureau 的 automation/core/window.py（MIT，Copyright (c) 2026 Murasaki）。
只问系统窗口的信息，不打开游戏进程的内存。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import PureWindowsPath

WINDOWS = sys.platform == 'win32'
GAME_CLASS, GAME_TITLE = 'UnrealWindow', 'silverpalace'
GAME_EXE = 'silverpalaceclient-win64-shipping.exe'
LAUNCHER_TITLES = ('白银之城', 'silverpalace')
QUERY = 0x1000                      # 只能问名字和权限，读不到内存
GW_OWNER = 4

if WINDOWS:
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _SIGNATURES = (
        (user32.EnumWindows, (ENUM, wintypes.LPARAM), wintypes.BOOL),
        (user32.GetClassNameW, (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int),
        (user32.GetWindowTextW, (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int),
        (user32.IsWindowVisible, (wintypes.HWND,), wintypes.BOOL),
        (user32.IsWindow, (wintypes.HWND,), wintypes.BOOL),
        (user32.IsIconic, (wintypes.HWND,), wintypes.BOOL),
        (user32.GetClientRect, (wintypes.HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL),
        (user32.GetWindowRect, (wintypes.HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL),
        (user32.ClientToScreen, (wintypes.HWND, ctypes.POINTER(wintypes.POINT)), wintypes.BOOL),
        (user32.PostMessageW, (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM), wintypes.BOOL),
        (user32.GetForegroundWindow, (), wintypes.HWND),
        (user32.SetForegroundWindow, (wintypes.HWND,), wintypes.BOOL),
        (user32.BringWindowToTop, (wintypes.HWND,), wintypes.BOOL),
        (user32.ShowWindow, (wintypes.HWND, ctypes.c_int), wintypes.BOOL),
        (user32.GetWindowThreadProcessId, (wintypes.HWND, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD),
        (user32.GetWindow, (wintypes.HWND, wintypes.UINT), wintypes.HWND),
        (user32.AttachThreadInput, (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL), wintypes.BOOL),
        (kernel32.GetCurrentThreadId, (), wintypes.DWORD),
        (kernel32.GetCurrentProcess, (), wintypes.HANDLE),
        (kernel32.OpenProcess, (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE),
        (kernel32.CloseHandle, (wintypes.HANDLE,), wintypes.BOOL),
        (kernel32.QueryFullProcessImageNameW,
         (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)), wintypes.BOOL),
        (advapi32.OpenProcessToken, (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)), wintypes.BOOL),
        (advapi32.GetTokenInformation, (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)), wintypes.BOOL),
    )
    for _call, _args, _result in _SIGNATURES:
        _call.argtypes, _call.restype = _args, _result
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))       # Per-Monitor V2，独立跑脚本时像素也对得上
    except Exception:
        try:
            ctypes.WinDLL('shcore').SetProcessDpiAwareness(2)
        except Exception:
            pass


def _text(call, hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    call(hwnd, buffer, 256)
    return buffer.value


def pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def exe_of(pid: int) -> str:
    handle = kernel32.OpenProcess(QUERY, False, pid)
    if not handle:
        return ''
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        done = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return PureWindowsPath(buffer.value).name.lower() if done else ''
    finally:
        kernel32.CloseHandle(handle)


def is_game(hwnd: int) -> bool:
    if not (hwnd and user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd)):
        return False
    if _text(user32.GetClassNameW, hwnd) != GAME_CLASS:
        return False
    if _text(user32.GetWindowTextW, hwnd).replace(' ', '').lower() != GAME_TITLE:
        return False
    return exe_of(pid_of(hwnd)) == GAME_EXE


def is_launcher(hwnd: int) -> bool:
    """官方启动器的主窗口。标题和类名的写法参考 MaaSP 的 agent/win32_utils.py（MIT，Copyright (c) 2024 MaaXYZ）。"""
    if not (hwnd and user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd)):
        return False
    if not _text(user32.GetClassNameW, hwnd).startswith('Qt'):
        return False
    if _text(user32.GetWindowTextW, hwnd).replace(' ', '').lower() not in LAUNCHER_TITLES:
        return False
    return exe_of(pid_of(hwnd)).startswith('silverpalacelauncher')


def _all(test) -> list[int]:
    found: list[int] = []

    def visit(hwnd, _):
        if test(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(ENUM(visit), 0)
    return found


def find_launcher() -> int:
    """启动器窗口，开了几个时取最大的（小的是它的提示框）。缩到右下角托盘里时返回 0，再运行一次启动器就会出来。"""
    if not WINDOWS:
        return 0
    return max(_all(is_launcher), key=lambda hwnd: (lambda box: box[2] * box[3])(client(hwnd)), default=0)


def find_launcher_modal(launcher_hwnd: int) -> int:
    """启动器弹出的独立子提示框（如 -25 获取配置异常）。没有时返回 0。"""
    if not WINDOWS or not launcher_hwnd:
        return 0
    owner_pid = pid_of(launcher_hwnd)
    if not owner_pid:
        return 0

    def is_modal(hwnd: int) -> bool:
        if hwnd == launcher_hwnd or not (hwnd and user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd)):
            return False
        if pid_of(hwnd) != owner_pid and user32.GetWindow(hwnd, GW_OWNER) != launcher_hwnd:
            return False
        _, _, w, h = client(hwnd)
        return w >= 120 and h >= 60

    return max(_all(is_modal), key=lambda hwnd: (lambda box: box[2] * box[3])(client(hwnd)), default=0)


def game_windows() -> list[int]:
    """所有可见的游戏主窗口句柄，用来区分「没开」和「同时有多个（如旧客户端还在退出）」。"""
    if not WINDOWS:
        return []
    return _all(is_game)


def find_game() -> int:
    """游戏窗口。没开，或同时开了多个不同进程（不知道该用哪个），都返回 0。"""
    found = game_windows()
    if not found:
        return 0
    if len(found) == 1:
        return found[0]
    pids = {pid_of(hwnd) for hwnd in found}
    if len(pids) == 1:
        return max(found, key=lambda hwnd: (lambda box: box[2] * box[3])(client(hwnd)))
    return 0


def minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


def client(hwnd: int) -> tuple[int, int, int, int]:
    """窗口里面那块（不含标题栏）在屏幕上的左、上、宽、高。"""
    rect, corner = wintypes.RECT(), wintypes.POINT(0, 0)
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    user32.ClientToScreen(hwnd, ctypes.byref(corner))
    return corner.x, corner.y, rect.right, rect.bottom


def in_front(hwnd: int) -> bool:
    return bool(hwnd) and user32.GetForegroundWindow() == hwnd and not minimized(hwnd)


def bring_front(hwnd: int) -> bool:
    """系统不让后台程序抢前台，先和当前前台的线程接上再切。"""
    if in_front(hwnd):
        return True
    me = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    joined = bool(other) and other != me and user32.AttachThreadInput(me, other, True)
    try:
        if minimized(hwnd):
            user32.ShowWindow(hwnd, 9)          # 还原
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if joined:
            user32.AttachThreadInput(me, other, False)
    for _ in range(20):                         # 切过去要一点时间
        if in_front(hwnd):
            return True
        time.sleep(.05)
    return False


def close(hwnd: int) -> None:
    """和点右上角的叉一样，由程序自己收尾。"""
    user32.PostMessageW(hwnd, 0x0010, 0, 0)


def _elevated(process: int) -> bool:
    token, value, size = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD()
    if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
        return True                             # 不让看，说明权限比我们高
    try:
        advapi32.GetTokenInformation(token, 20, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(size))
        return bool(value.value)
    finally:
        kernel32.CloseHandle(token)


def out_of_reach(hwnd: int) -> bool:
    """游戏是管理员权限、我们不是：点了也没用，要提醒用户用管理员打开。"""
    if not (hwnd and user32.IsWindow(hwnd)):
        return False
    if _elevated(kernel32.GetCurrentProcess()):
        return False
    pid = pid_of(hwnd)
    if not pid:
        return False
    handle = kernel32.OpenProcess(QUERY, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        return _elevated(handle)
    finally:
        kernel32.CloseHandle(handle)
