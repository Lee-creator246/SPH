"""识字。一张画面只认一次，之后按位置和内容查。"""
from __future__ import annotations

import os
import re
import threading
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterable

import cv2
import numpy as np

from .canvas import HEIGHT, WIDTH

os.environ['OPENVINO_TELEMETRY_OPTOUT'] = '1'       # OpenVINO 自带使用统计，会联网，关掉
Box = tuple[int, int, int, int]         # 左、上、右、下
FULL: Box = (0, 0, WIDTH, HEIGHT)


def tidy(text: str) -> str:
    """全角变半角，去掉空格。认出来的字标点时有时无，比较前先统一。"""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))


@dataclass(frozen=True)
class Word:
    text: str
    box: Box
    score: float = 1.

    @property
    def x(self) -> int:
        return (self.box[0] + self.box[2]) // 2

    @property
    def y(self) -> int:
        return (self.box[1] + self.box[3]) // 2

    def inside(self, box: Box) -> bool:
        return box[0] <= self.x < box[2] and box[1] <= self.y < box[3]


class Page:
    """一张 1280×720 的画面。第一次查文字时才识字。"""

    def __init__(self, image: np.ndarray, read: Callable[[np.ndarray], Iterable[Word]], at: float = 0.):
        self.image, self.at = image, at
        self._read, self._words = read, None
        self.full = image                   # 裁掉黑边、没有缩小的画面，认小图案时用

    @property
    def words(self) -> tuple[Word, ...]:
        if self._words is None:
            self._words = tuple(self._read(self.image))
        return self._words

    def gist(self, count: int) -> str:
        """画面上的前几处字，写进日志用。左下角的 UID 不写。"""
        return ' / '.join([w.text for w in self.words if w.text and not re.search(r'UID|\d{9}', w.text)][:count])

    def all(self, pattern: str, box: Box = FULL) -> list[Word]:
        """位置在 box 里、内容含有 pattern（正则）的字，从上到下、从左到右。"""
        hits = [w for w in self.words if w.inside(box) and re.search(pattern, w.text)]
        return sorted(hits, key=lambda w: (w.y // 8, w.x))

    def one(self, pattern: str, box: Box = FULL) -> Word | None:
        """正好一处才算。有两处时不知道该点哪个，当作没找到。"""
        hits = self.all(pattern, box)
        return hits[0] if len(hits) == 1 else None

    def has(self, pattern: str, box: Box = FULL) -> bool:
        return bool(self.all(pattern, box))

    def fraction(self, box: Box, most: int | None = None) -> tuple[int, int] | None:
        """读「42/240」这种数字。most 是分母应有的值，对不上就当没读到。"""
        for word in self.all(r'\d+/\d+', box):
            a, b = map(int, re.search(r'(\d+)/(\d+)', word.text).groups())
            if most is None or b == most:
                return a, b
        return None


def line(page: Page, box: Box, scale: float = 2.) -> str:
    """box 里只有一行字、位置又固定时用：不用先找字在哪，比整张识字准得多，也快。没把握返回空串。"""
    l, t, r, b = box
    if hasattr(page._read, 'line'):
        return page._read.line(cv2.resize(page.image[t:b, l:r], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC))
    return ''.join(w.text for w in sorted(closeup(page, box, scale).words, key=lambda w: w.x))


ZOOMS = (1., 1.5, 2., 3.)


def number(page: Page, box: Box, pattern: str) -> tuple[int, ...] | None:
    """读一行里的数字。放大几种倍数各读一遍，有两遍一样才算。"""
    seen: Counter = Counter()
    for zoom in ZOOMS:
        found = re.search(pattern, line(page, box, zoom))
        if found:
            value = tuple(int(n) for n in found.groups())
            seen[value] += 1
            if seen[value] == 2:
                return value
    return None


def closeup(page: Page, box: Box, scale: float = 2.) -> Page:
    """把一小块放大了再认一遍，坐标仍按整张画面算。小数字和图标挨在一起时，整张认容易错。"""
    l, t, r, b = box
    part = cv2.resize(page.image[t:b, l:r], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    def read(_):
        for word in page._read(part):
            x0, y0, x1, y1 = (round(v / scale) for v in word.box)
            yield Word(word.text, (l + x0, t + y0, l + x1, t + y1), word.score)
    return Page(page.image, read, page.at)


@contextmanager
def _small_cache():
    """OpenVINO 会为每种图片大小各存一份东西，识字的图片大小千变万化，跑久了要占几 GB。只让它留最近 50 份。

    onnxocr 没有留设置的地方，所以在它加载模型的时候把这一项加进去。
    """
    import openvino
    load = openvino.Core.compile_model

    def compile_model(core, model, device_name='CPU', config=None):
        return load(core, model, device_name, {**(config or {}), **({'CPU_RUNTIME_CACHE_CAPACITY': '50'} if device_name == 'CPU' else {})})
    openvino.Core.compile_model = compile_model
    try:
        yield
    finally:
        openvino.Core.compile_model = load


class Reader:
    """本机中文识字，只加载一次。几个线程同时用时排队。"""
    _engine = None
    _lock = threading.Lock()

    def __init__(self, floor: float = .6):
        self.floor = floor

    def _run(self, image: np.ndarray, **how):
        with Reader._lock:
            if Reader._engine is None:
                from onnxocr.onnx_paddleocr import ONNXPaddleOcr
                with _small_cache():
                    Reader._engine = ONNXPaddleOcr(use_openvino=True, use_angle_cls=False, det_limit_side_len=960)
            return Reader._engine.ocr(np.ascontiguousarray(image), cls=False, **how)[0] or []

    def line(self, image: np.ndarray) -> str:
        """整块就是一行字。"""
        (text, score), = self._run(image, det=False)[:1] or [('', 0.)]
        return tidy(text) if score >= .7 else ''

    def __call__(self, image: np.ndarray) -> list[Word]:
        rows = self._run(image)
        words = []
        for quad, (text, score) in rows:
            text = tidy(text)
            if text and score >= self.floor:
                quad = np.asarray(quad)
                (l, t), (r, b) = quad.min(0), quad.max(0)
                words.append(Word(text, (int(l), int(t), int(r), int(b)), float(score)))
        return words
