"""把任意大小的 16∶9 游戏画面换算成 1280×720，再把坐标换算回去。

后面所有代码只认 1280×720 的坐标。不是 16∶9 的窗口，游戏会加黑边；黑边以外按 16∶9 算。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

WIDTH, HEIGHT = 1280, 720
RATIO = WIDTH / HEIGHT
MIN_RATIO, MAX_RATIO = 4 / 3 - .02, 21 / 9 + .02    # 常见原生画面比例（4∶3 到 21∶9）


class BadSize(ValueError):
    """窗口太小，或比例不对又没有黑边。文字直接给用户看。"""


@dataclass(frozen=True)
class Canvas:
    left: int
    top: int
    width: int      # 有画面的部分，单位是窗口像素
    height: int

    @classmethod
    def fit(cls, image: np.ndarray) -> 'Canvas':
        h, w = image.shape[:2]
        if w < 960 or h < 540:
            raise BadSize(f'游戏窗口太小（{w} × {h}），请调到至少 1280 × 720')
        if abs(w / h - RATIO) < .01:
            return cls(0, 0, w, h)
        if w / h > RATIO:
            inner = round(h * RATIO)
            box = cls((w - inner) // 2, 0, inner, h)
            bars = image[:, :box.left], image[:, box.left + inner:]
        else:
            inner = round(w / RATIO)
            box = cls(0, (h - inner) // 2, w, inner)
            bars = image[:box.top], image[box.top + inner:]
        # 留两个像素的边：缩放时黑边和画面的交界会糊在一起
        if any(bar.size and np.percentile(bar, 98) > 16 for bar in bars):
            if MIN_RATIO <= w / h <= MAX_RATIO:
                return cls(0, 0, w, h)
            raise BadSize(f'游戏窗口是 {w} × {h}，请在游戏设置里改成 16∶9（例如 1920 × 1080）')
        return box

    @classmethod
    def whole(cls, image: np.ndarray) -> 'Canvas':
        """整个窗口都算，比例不对就拉一下。给启动器用：它不是 16∶9，但只认字不认图，拉一点没关系。"""
        h, w = image.shape[:2]
        if w < 400 or h < 200:
            raise BadSize(f'启动器窗口太小（{w} × {h}）')
        return cls(0, 0, w, h)

    def cut(self, image: np.ndarray) -> np.ndarray:
        """去掉黑边，大小不变。"""
        return image[self.top:self.top + self.height, self.left:self.left + self.width]

    def shrink(self, image: np.ndarray) -> np.ndarray:
        part = self.cut(image)
        if part.shape[:2] == (HEIGHT, WIDTH):
            return part.copy()
        method = cv2.INTER_AREA if self.width > WIDTH else cv2.INTER_CUBIC
        return cv2.resize(part, (WIDTH, HEIGHT), interpolation=method)

    def to_window(self, x: float, y: float) -> tuple[int, int]:
        """1280×720 里的一点，在窗口里是哪个像素。"""
        px = self.left + (x + .5) * self.width / WIDTH
        py = self.top + (y + .5) * self.height / HEIGHT
        return (min(max(int(px), self.left), self.left + self.width - 1),
                min(max(int(py), self.top), self.top + self.height - 1))
