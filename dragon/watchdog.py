"""每步失败策略、卡住检测（画面指纹 + 重复点击上限）与 `--from` 切片。不能导入 PySide6。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time
from typing import Any, Callable, Iterable, Sequence, TypeVar

import numpy as np

VALID_ON_FAIL = ('stop', 'skip', 'continue')
T = TypeVar('T')


class StuckError(Exception):
    """画面长时间无变化，或同一/交替目标被重复点击超过上限。"""


@dataclass(frozen=True)
class StepPolicy:
    """单步执行与失败策略。"""
    on_fail: str = 'continue'         # 'stop' | 'skip' | 'continue'
    max_retries: int = 1              # 花资源的步骤强制为 0
    timeout_min: float | None = None  # None 时沿用 catalog.StepSpec.timeout_min
    spends_resource: bool = False
    stuck_window_s: float = 180.0     # <=0 关闭画面静止检测
    depends_on: tuple[str, ...] = ()  # on_fail='skip' 时，依赖这些步骤的后续步骤会被跳过

    def __post_init__(self) -> None:
        if self.on_fail not in VALID_ON_FAIL:
            raise ValueError(f'无效的失败策略：{self.on_fail!r}，可选：{", ".join(VALID_ON_FAIL)}')

    def effective_retries(self) -> int:
        return 0 if self.spends_resource else max(0, int(self.max_retries))


def fingerprint(
    frame: np.ndarray,
    size: tuple[int, int] = (32, 18),
    ignore: Sequence[tuple[float, float, float, float]] = (),
) -> np.ndarray:
    """将 BGR/RGB/灰度帧缩放为 32x18 灰度块均值指纹（纯 numpy，不依赖 cv2）。"""
    img = np.asarray(frame, dtype=np.float32)
    if img.ndim == 3:
        img = img[..., :3].mean(axis=2)
    elif img.ndim != 2:
        raise ValueError(f'不支持的帧维度：{img.shape}')
    h, w = img.shape
    if h == 0 or w == 0:
        raise ValueError('空画面无法计算指纹')
    if ignore:
        img = img.copy()
        for x0, y0, x1, y1 in ignore:
            img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)] = 0.0
    sw, sh = size
    ys = np.linspace(0, h, sh + 1).astype(int)
    xs = np.linspace(0, w, sw + 1).astype(int)
    out = np.empty((sh, sw), dtype=np.float32)
    for i in range(sh):
        y0, y1 = int(ys[i]), max(int(ys[i + 1]), int(ys[i]) + 1)
        for j in range(sw):
            x0, x1 = int(xs[j]), max(int(xs[j + 1]), int(xs[j]) + 1)
            out[i, j] = float(img[y0:y1, x0:x1].mean())
    return out


class StuckDetector:
    """画面静止检测 + 同目标/交替双目标重复点击上限检测。"""

    def __init__(
        self,
        window_s: float = 180.0,
        *,
        diff_threshold: float = 2.0,
        same_click_limit: int = 12,
        alt_click_limit: int = 6,
        click_tolerance: int = 12,
        size: tuple[int, int] = (32, 18),
        ignore: Sequence[tuple[float, float, float, float]] = (),
        now: Callable[[], float] = time.monotonic,
    ):
        self.window_s = float(window_s)
        self.diff_threshold = float(diff_threshold)
        self.same_click_limit = max(1, int(same_click_limit))
        self.alt_click_limit = max(1, int(alt_click_limit))
        self.click_tolerance = max(0, int(click_tolerance))
        self.size = size
        self.ignore = tuple(ignore)
        self._now = now
        self._ref: np.ndarray | None = None
        self._since: float | None = None
        cap = max(self.same_click_limit, self.alt_click_limit * 2) + 4
        self._clicks: deque[Any] = deque(maxlen=cap)

    def reset(self) -> None:
        self._ref = None
        self._since = None
        self._clicks.clear()

    def reset_visual(self) -> None:
        self._ref = None
        self._since = None

    def feed_frame(self, frame: np.ndarray | None, now: float | None = None) -> float:
        """喂入一帧画面；返回已连续无变化的秒数，超时则抛出 StuckError。"""
        if frame is None:
            return 0.0
        cur = self._now() if now is None else float(now)
        fp = fingerprint(frame, size=self.size, ignore=self.ignore)
        if self._ref is None or self._since is None:
            self._ref = fp
            self._since = cur
            return 0.0
        diff = float(np.abs(fp - self._ref).mean())
        if diff >= self.diff_threshold:
            self._ref = fp
            self._since = cur
            return 0.0
        unchanged = max(0.0, cur - self._since)
        if self.window_s > 0 and unchanged >= self.window_s:
            raise StuckError(f'画面连续 {unchanged:.0f} 秒未变化（平均差 {diff:.2f} < {self.diff_threshold}）')
        return unchanged

    def check(self, frame: np.ndarray | None = None, now: float | None = None) -> float:
        return self.feed_frame(frame, now=now)

    def _normalize_target(self, target: Any) -> Any:
        if isinstance(target, (tuple, list)) and len(target) == 2:
            x, y = int(round(target[0])), int(round(target[1]))
            # 落在容差范围内的坐标视为同一目标
            for prev in reversed(self._clicks):
                if isinstance(prev, tuple) and len(prev) == 2:
                    if abs(prev[0] - x) <= self.click_tolerance and abs(prev[1] - y) <= self.click_tolerance:
                        return prev
            return (x, y)
        return str(target)

    def record_click(self, target: Any) -> None:
        """记录一次点击目标；同一目标连续点击或双目标交替点击超限时抛出 StuckError。"""
        key = self._normalize_target(target)
        self._clicks.append(key)

        # 1) 同一目标连续点击 >= same_click_limit 次
        if len(self._clicks) >= self.same_click_limit:
            tail = list(self._clicks)[-self.same_click_limit:]
            if all(x == key for x in tail):
                raise StuckError(f'连续点击同一目标 {self.same_click_limit} 次：{key}')

        # 2) 两个不同目标交替点击各 alt_click_limit 次（共 2 * alt_click_limit 次）
        alt_len = self.alt_click_limit * 2
        if len(self._clicks) >= alt_len:
            tail = list(self._clicks)[-alt_len:]
            a, b = tail[0], tail[1]
            if a != b and all(tail[i] == (a if i % 2 == 0 else b) for i in range(alt_len)):
                raise StuckError(f'在两个目标间交替重复点击各 {self.alt_click_limit} 次：{a} / {b}')


def plan_from(
    items: Sequence[T],
    start_from: str | None,
    *,
    key: Callable[[T], str] = lambda x: getattr(x, 'id', str(x)),
    always_run: Iterable[str] = ('launch',),
) -> list[tuple[T, bool]]:
    """返回 [(item, should_run)]。start_from 之前的步骤标为跳过，always_run 中的除外。"""
    if not start_from:
        return [(item, True) for item in items]
    ids = [key(item) for item in items]
    if start_from not in ids:
        raise ValueError(f'没有这个步骤：{start_from}，可选：{", ".join(ids)}')
    cut = ids.index(start_from)
    keep = set(always_run)
    return [(item, idx >= cut or key(item) in keep) for idx, item in enumerate(items)]
