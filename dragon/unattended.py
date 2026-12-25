"""无人值守运行时基础能力：单实例锁、防睡眠、统一退出码、结束后动作与从指定步骤起跑。

纯标准库实现，不导入 PySide6，不依赖 ok-script。
"""
from __future__ import annotations

import ctypes
import enum
import logging
import os
import subprocess
import sys
import time
import types
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence, TypeVar

log = logging.getLogger('dragon.unattended')
IS_WINDOWS = sys.platform == 'win32'

# ───────────────────────── 统一退出码 ─────────────────────────
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_PARTIAL = 2
EXIT_STUCK = 3
EXIT_ALREADY_RUNNING = 4
EXIT_BAD_ARGS = 5
EXIT_STOPPED = 6


class ExitCode(enum.IntEnum):
    OK = EXIT_OK
    FAIL = EXIT_FAIL
    PARTIAL = EXIT_PARTIAL
    STUCK = EXIT_STUCK
    ALREADY_RUNNING = EXIT_ALREADY_RUNNING
    BAD_ARGS = EXIT_BAD_ARGS
    STOPPED = EXIT_STOPPED


_OK_STATUSES = frozenset({'ok', 'done'})
_SKIP_STATUSES = frozenset({'skipped', 'skip'})
_PARTIAL_STATUSES = frozenset({'partial'})
_FAIL_STATUSES = frozenset({'failed', 'fail', 'retry', 'not_run'})
_STOP_STATUSES = frozenset({'stopped'})
_STUCK_STATUSES = frozenset({'stuck'})


def _status_name(value: Any) -> str:
    if value is None:
        return ''
    inner = getattr(value, 'status', value)
    raw = getattr(inner, 'value', inner)
    return str(raw).strip().lower()


def classify_exit_code(
    outcome: Any = None,
    *,
    results: Mapping[str, Any] | None = None,
    status: Any = None,
    stuck: bool = False,
    stopped: bool = False,
    bad_args: bool = False,
    already_running: bool = False,
    launch_ok: bool | None = None,
) -> int:
    """把队列结果统一归类到 EXIT_*（0~6）。"""
    if already_running:
        return EXIT_ALREADY_RUNNING
    if bad_args:
        return EXIT_BAD_ARGS
    if stuck or (outcome is not None and bool(getattr(outcome, 'stuck', False))):
        return EXIT_STUCK

    if outcome is not None:
        if status is None:
            status = getattr(outcome, 'status', None)
        if results is None:
            results = getattr(outcome, 'results', None)

    st = _status_name(status)
    if stopped or st in _STOP_STATUSES:
        return EXIT_STOPPED
    if st in _STUCK_STATUSES:
        return EXIT_STUCK
    if launch_ok is False:
        return EXIT_FAIL

    if isinstance(results, Mapping) and results:
        oks = 0
        skips = 0
        partials = 0
        fails = 0
        for step_id, res in results.items():
            rst = _status_name(res)
            res_data = getattr(res, 'data', None)
            if rst in _STOP_STATUSES:
                return EXIT_STOPPED
            if rst in _STUCK_STATUSES or (isinstance(res_data, Mapping) and bool(res_data.get('stuck'))):
                return EXIT_STUCK
            if step_id == 'launch' and rst in _FAIL_STATUSES:
                return EXIT_FAIL
            if rst in _OK_STATUSES:
                oks += 1
            elif rst in _SKIP_STATUSES:
                skips += 1
            elif rst in _PARTIAL_STATUSES:
                partials += 1
            elif rst in _FAIL_STATUSES:
                fails += 1

        if fails:
            return EXIT_PARTIAL if (oks or partials) else EXIT_FAIL
        if partials:
            return EXIT_PARTIAL
        if oks or skips:
            return EXIT_OK

    if st in _OK_STATUSES or st in _SKIP_STATUSES:
        return EXIT_OK
    if st in _PARTIAL_STATUSES:
        return EXIT_PARTIAL
    if st in _FAIL_STATUSES:
        return EXIT_FAIL
    return EXIT_FAIL if outcome is not None else EXIT_OK


# ───────────────────────── 单实例锁 ─────────────────────────
DEFAULT_MUTEX_NAME = r'Local\SPH-OneDragon-Run'
_ERROR_ALREADY_EXISTS = 183


class AlreadyRunning(RuntimeError):
    """已有另一条龙实例正在运行。"""


class SingleInstance:
    """Windows 命名 Mutex 单实例锁（非 Windows 退化为文件锁），支持上下文管理器与测试替身。"""

    def __init__(
        self,
        name: str = DEFAULT_MUTEX_NAME,
        *,
        enabled: bool = True,
        backend: Callable[[str], tuple[bool, Callable[[], None]]] | None = None,
    ):
        self.name = self._normalize_name(name)
        self.enabled = enabled
        self._backend = backend
        self._handle: Any = None
        self._k32: Any = None
        self._fd: int | None = None
        self._custom_release: Callable[[], None] | None = None
        self._acquired = False

    @staticmethod
    def _normalize_name(name: str) -> str:
        cleaned = (name or DEFAULT_MUTEX_NAME).strip()
        if cleaned.startswith(('Local\\', 'Global\\')):
            return cleaned
        return f'Local\\{cleaned}'

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        if self._acquired:
            return True
        if not self.enabled:
            self._acquired = True
            return True
        if self._backend is not None:
            ok, releaser = self._backend(self.name)
            if ok:
                self._custom_release = releaser
                self._acquired = True
            return bool(ok)
        if IS_WINDOWS:
            from ctypes import wintypes

            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.CreateMutexW(None, False, self.name)
            err = ctypes.get_last_error()
            if not handle:
                raise ctypes.WinError(err)
            if err == _ERROR_ALREADY_EXISTS:
                k32.CloseHandle(handle)
                return False
            self._handle = handle
            self._k32 = k32
            self._acquired = True
            return True

        import fcntl
        import tempfile

        safe = self.name.replace('\\', '_').replace('/', '_')
        path = os.path.join(tempfile.gettempdir(), f'{safe}.lock')
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        self._acquired = True
        return True

    def release(self) -> None:
        if self._custom_release is not None:
            releaser, self._custom_release = self._custom_release, None
            try:
                releaser()
            except Exception:
                pass
        if self._handle is not None and self._k32 is not None:
            handle, self._handle = self._handle, None
            try:
                self._k32.CloseHandle(handle)
            except Exception:
                pass
            self._k32 = None
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                os.close(fd)
            except OSError:
                pass
        self._acquired = False

    def __enter__(self) -> 'SingleInstance':
        if not self.acquire():
            raise AlreadyRunning(self.name)
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.release()
        return False


# ───────────────────────── 防系统睡眠 ─────────────────────────
_POWER_REQUEST_CONTEXT_VERSION = 0
_POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x00000001
_POWER_REQUEST_DISPLAY_REQUIRED = 0
_POWER_REQUEST_SYSTEM_REQUIRED = 1
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class KeepAwake:
    """运行期间阻止系统休眠：优先 PowerCreateRequest，失败回退 SetThreadExecutionState。"""

    def __init__(
        self,
        reason: str = 'SPH 一条龙运行中',
        *,
        display: bool = False,
        enabled: bool = True,
        kernel32: Any = None,
    ):
        self.reason = reason
        self.display = display
        self.enabled = enabled
        self._injected_k32 = kernel32
        self._k32: Any = None
        self._ctx: Any = None
        self._handle: Any = None
        self._fallback = False
        self._mode = 'noop'

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def active(self) -> bool:
        return self._mode != 'noop'

    def acquire(self) -> bool:
        if self.active:
            return True
        if not self.enabled or (not IS_WINDOWS and self._injected_k32 is None):
            return False

        from ctypes import wintypes

        class _REASON_CONTEXT(ctypes.Structure):
            _fields_ = [
                ('Version', wintypes.ULONG),
                ('Flags', wintypes.DWORD),
                ('SimpleReasonString', wintypes.LPWSTR),
            ]

        k32 = self._injected_k32 or ctypes.WinDLL('kernel32', use_last_error=True)
        self._k32 = k32
        self._ctx = _REASON_CONTEXT(
            _POWER_REQUEST_CONTEXT_VERSION,
            _POWER_REQUEST_CONTEXT_SIMPLE_STRING,
            self.reason,
        )

        # 优先使用 PowerCreateRequest + PowerSetRequest
        try:
            if self._injected_k32 is None:
                k32.PowerCreateRequest.argtypes = (ctypes.POINTER(_REASON_CONTEXT),)
                k32.PowerCreateRequest.restype = wintypes.HANDLE
                k32.PowerSetRequest.argtypes = (wintypes.HANDLE, ctypes.c_int)
                k32.PowerSetRequest.restype = wintypes.BOOL
                k32.PowerClearRequest.argtypes = (wintypes.HANDLE, ctypes.c_int)
                k32.PowerClearRequest.restype = wintypes.BOOL
                k32.CloseHandle.argtypes = (wintypes.HANDLE,)
                k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.PowerCreateRequest(ctypes.byref(self._ctx))
            if handle and handle != _INVALID_HANDLE_VALUE:
                ok = bool(k32.PowerSetRequest(handle, _POWER_REQUEST_SYSTEM_REQUIRED))
                if ok and self.display:
                    k32.PowerSetRequest(handle, _POWER_REQUEST_DISPLAY_REQUIRED)
                if ok:
                    self._handle = handle
                    self._mode = 'power_request'
                    log.info('已阻止系统睡眠（PowerRequest）')
                    return True
                k32.CloseHandle(handle)
        except Exception as exc:
            log.debug('PowerRequest 不可用，回退 SetThreadExecutionState: %s', exc)

        # 回退到 SetThreadExecutionState
        try:
            if self._injected_k32 is None:
                k32.SetThreadExecutionState.argtypes = (wintypes.DWORD,)
                k32.SetThreadExecutionState.restype = wintypes.DWORD
            flags = _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | (_ES_DISPLAY_REQUIRED if self.display else 0)
            res = k32.SetThreadExecutionState(flags)
            if res:
                self._fallback = True
                self._mode = 'execution_state'
                log.info('已阻止系统睡眠（SetThreadExecutionState）')
                return True
        except Exception as exc:
            log.warning('防睡眠设置失败: %s', exc)
        return False

    def release(self) -> None:
        if self._handle is not None and self._k32 is not None:
            handle, self._handle = self._handle, None
            try:
                self._k32.PowerClearRequest(handle, _POWER_REQUEST_SYSTEM_REQUIRED)
                if self.display:
                    self._k32.PowerClearRequest(handle, _POWER_REQUEST_DISPLAY_REQUIRED)
            except Exception:
                pass
            try:
                self._k32.CloseHandle(handle)
            except Exception:
                pass
        if self._fallback and self._k32 is not None:
            self._fallback = False
            try:
                self._k32.SetThreadExecutionState(_ES_CONTINUOUS)
            except Exception:
                pass
        self._mode = 'noop'
        self._ctx = None

    def __enter__(self) -> 'KeepAwake':
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.release()
        return False


# ───────────────────────── 结束后动作 ─────────────────────────
AFTER_RUN_ACTIONS = ('none', 'close_game', 'exit', 'shutdown', 'sleep', 'hibernate')


class FinishAction(str, enum.Enum):
    NONE = 'none'
    CLOSE_GAME = 'close_game'
    EXIT = 'exit'
    SHUTDOWN = 'shutdown'
    SLEEP = 'sleep'
    HIBERNATE = 'hibernate'


@dataclass(frozen=True)
class FinishResult:
    action: str
    executed: bool
    skipped_reason: str = ''
    detail: str = ''


def normalize_after_run(value: str | FinishAction | None) -> str:
    if value is None:
        return FinishAction.NONE.value
    raw = value.value if isinstance(value, FinishAction) else str(value).strip().lower()
    if not raw:
        return FinishAction.NONE.value
    if raw not in AFTER_RUN_ACTIONS:
        raise ValueError(f'不支持的结束后动作：{value}（可选：{", ".join(AFTER_RUN_ACTIONS)}）')
    return raw


def close_game_graceful(
    timeout: float = 12.0,
    *,
    close_fn: Callable[[], bool] | None = None,
) -> bool:
    """温和关闭游戏窗口（发送 WM_CLOSE，不强杀）。"""
    if close_fn is not None:
        return bool(close_fn())
    if not IS_WINDOWS:
        return False
    try:
        from sph import window
    except Exception:
        return False
    hwnds = window.game_windows()
    if not hwnds:
        return True
    for hwnd in hwnds:
        try:
            window.close(hwnd)
        except Exception:
            pass
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if not window.game_windows():
            return True
        time.sleep(0.3)
    return not window.game_windows()


def schedule_shutdown(
    seconds: int = 60,
    *,
    reason: str = '',
    runner: Callable[..., Any] = subprocess.run,
) -> bool:
    """安排 Windows 倒计时关机，可用 cancel_shutdown() 或 shutdown /a 取消。"""
    if not IS_WINDOWS and runner is subprocess.run:
        return False
    delay = max(0, int(seconds))
    msg = reason or f'SPH 一条龙已完成，{delay} 秒后关机。取消：运行 --cancel-shutdown 或 shutdown /a'
    res = runner(['shutdown', '/s', '/t', str(delay), '/c', msg], capture_output=True, text=True)
    return getattr(res, 'returncode', 1) == 0


def cancel_shutdown(*, runner: Callable[..., Any] = subprocess.run) -> bool:
    """取消待执行的 Windows 倒计时关机。"""
    if not IS_WINDOWS and runner is subprocess.run:
        return False
    res = runner(['shutdown', '/a'], capture_output=True, text=True)
    return getattr(res, 'returncode', 1) == 0


def trigger_sleep(*, powrprof: Any = None) -> bool:
    """让系统进入睡眠（Suspend）。"""
    if not IS_WINDOWS and powrprof is None:
        return False
    dll = powrprof or ctypes.WinDLL('PowrProf', use_last_error=True)
    return bool(dll.SetSuspendState(False, False, False))


def trigger_hibernate(
    *,
    powrprof: Any = None,
    runner: Callable[..., Any] = subprocess.run,
) -> bool:
    """让系统进入休眠（Hibernate）。"""
    if not IS_WINDOWS and powrprof is None and runner is subprocess.run:
        return False
    if powrprof is not None:
        return bool(powrprof.SetSuspendState(True, False, False))
    res = runner(['shutdown', '/h'], capture_output=True, text=True)
    return getattr(res, 'returncode', 1) == 0


def run_finish_action(
    action: str | FinishAction | None,
    exit_code: int,
    *,
    shutdown_seconds: int = 60,
    allow_on_fail: bool = False,
    close_game_fn: Callable[[], bool] | None = None,
    exit_fn: Callable[[int], Any] | None = None,
    runner: Callable[..., Any] = subprocess.run,
    powrprof: Any = None,
) -> FinishResult:
    """按退出码和设置执行结束后动作。关机/睡眠/休眠默认只在退出码为 0 或 2 时触发。"""
    act = normalize_after_run(action)
    if act == FinishAction.NONE.value:
        return FinishResult(act, False, skipped_reason='none')

    if act == FinishAction.CLOSE_GAME.value:
        ok = close_game_graceful(close_fn=close_game_fn)
        return FinishResult(act, True, detail='已尝试关闭游戏' if ok else '游戏可能未完全关闭')

    if act == FinishAction.EXIT.value:
        close_game_graceful(close_fn=close_game_fn)
        if exit_fn is not None:
            exit_fn(int(exit_code))
        return FinishResult(act, True, detail='已退出')

    # shutdown / sleep / hibernate 仅在成功(0)或部分成功(2)时执行，失败/卡住/停止保留现场
    eligible = int(exit_code) in (EXIT_OK, EXIT_PARTIAL) or allow_on_fail
    if not eligible:
        log.info('退出码 %s 不触发 %s，保留现场', exit_code, act)
        return FinishResult(act, False, skipped_reason=f'exit_code={int(exit_code)}')

    close_game_graceful(close_fn=close_game_fn)

    if act == FinishAction.SHUTDOWN.value:
        ok = schedule_shutdown(shutdown_seconds, runner=runner)
        return FinishResult(act, ok, detail=f'{max(0, int(shutdown_seconds))} 秒后关机' if ok else '关机命令失败')

    if act == FinishAction.SLEEP.value:
        ok = trigger_sleep(powrprof=powrprof)
        return FinishResult(act, ok, detail='已触发睡眠' if ok else '睡眠命令失败')

    if act == FinishAction.HIBERNATE.value:
        ok = trigger_hibernate(powrprof=powrprof, runner=runner)
        return FinishResult(act, ok, detail='已触发休眠' if ok else '休眠命令失败')

    return FinishResult(act, False, skipped_reason='unknown')


# ───────────────────────── 从指定步骤起跑 ─────────────────────────
T = TypeVar('T')


def _item_id(item: Any) -> str:
    if isinstance(item, str):
        return item
    return str(getattr(item, 'id', ''))


def _resolve_step_alias(start_step: str) -> set[str]:
    """返回可匹配的步骤标识集合（支持步骤 id 与中文显示名）。"""
    raw = start_step.strip()
    candidates = {raw, raw.lower()}
    try:
        from .catalog import STEPS

        for spec in STEPS:
            if spec.id.lower() == raw.lower() or spec.name == raw:
                candidates.add(spec.id)
                candidates.add(spec.id.lower())
    except Exception:
        pass
    return candidates


def plan_from(
    items: Sequence[T],
    start_step: str | None,
    *,
    preserve: Iterable[str] = (),
) -> list[T]:
    """从指定步骤开始切片队列（包含该步骤及其后续步骤）。

    - `start_step` 为空或 None 时原样返回 `list(items)`。
    - `items` 元素可以是 `QueueItem`、`StepSpec`（有 `.id` 属性）或步骤 id 字符串。
    - `preserve` 可选指定必须保留在切片前面的步骤 id（例如 `('launch',)`）。
    - 找不到 `start_step` 时抛出 `ValueError`。
    """
    seq = list(items)
    if not start_step or not str(start_step).strip():
        return seq

    targets = _resolve_step_alias(str(start_step))
    idx = -1
    for i, item in enumerate(seq):
        iid = _item_id(item)
        if iid in targets or iid.lower() in targets:
            idx = i
            break
    if idx < 0:
        raise ValueError(f'未知的起始步骤：{start_step}')

    tail = seq[idx:]
    if not preserve:
        return tail

    keep_ids = {str(x).strip().lower() for x in preserve if str(x).strip()}
    tail_ids = {_item_id(x).lower() for x in tail}
    prefix = [item for item in seq[:idx] if _item_id(item).lower() in keep_ids and _item_id(item).lower() not in tail_ids]
    return prefix + tail


class _CallableUnattendedModule(types.ModuleType):
    """兼容 app.py 里的 dragon.unattended(argv) 调用（避免子模块同名遮蔽 __init__.py 里的函数）。"""

    def __call__(self, argv: Sequence[str]) -> bool:
        from .cli import parse

        return parse(list(argv)[1:]).run


sys.modules[__name__].__class__ = _CallableUnattendedModule
