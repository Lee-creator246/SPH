"""量镜头真的转了多少度：拿转之前和转之后的两张画面，对上同样的景物，算方向差。

同样的鼠标移动量，镜头不一定转同样多：Windows 开着「提高指针精确度」、又切走过窗口时，会多转约 4 倍
（2026-12-23 实机量过 40 多次，只有这两种）。所以不能用写死的比例，每次转完都量。
"""
from __future__ import annotations

import cv2
import numpy as np

FOCAL = 1150.           # 1280 宽的画面里，一弧度约这么多像素（一屏约 58 度）
NORMAL, FAST = 290., 67.        # 鼠标移动这么多，镜头转 1 度
ENOUGH, SPREAD, WIDE = 10, 1.5, 50      # 至少几处对得上；各处相差几度以内；转得再多两张画面就没有重叠了
STILL = 1.5             # 两眼相差不到这么多，算镜头停稳了

MASK = np.zeros((720, 1280), np.uint8)
MASK[20:460, 215:] = 255        # 去掉界面和人物
MASK[:60, 1150:] = 0
MASK[110:, 330:570] = 0
SMALL = cv2.resize(MASK, (160, 90), interpolation=cv2.INTER_NEAREST) > 0


def degrees(x: float, at: float = 640) -> float:
    """画面上从 at 到 x 是多少度，向右为正。"""
    return float(np.degrees(np.arctan((x - 640) / FOCAL) - np.arctan((at - 640) / FOCAL)))


def small(image: np.ndarray) -> np.ndarray:
    """给「停稳没有」用的小图，去掉人物和界面。"""
    out = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA)
    return np.where(SMALL, out, 0).astype(np.int16)


def same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.abs(small(a) - small(b)).mean() < STILL)


def scale(sent: float, real: float | None) -> float | None:
    """量出来的度数符合哪一种比例。两种都不像就是量错了，返回 None（人贴着墙和花盆时会这样）。"""
    if real is None or real * sent <= 0 or abs(real) < 1:
        return None
    best = min((NORMAL, FAST), key=lambda k: abs(np.log(sent / real / k)))
    return best if abs(np.log(sent / real / best)) < .3 else None


def turned(before: np.ndarray, after: np.ndarray) -> float | None:
    """向右转了多少度，对不上就返回 None。"""
    orb = cv2.ORB_create(2500, fastThreshold=5)
    light = cv2.createCLAHE(3, (8, 8))              # 旅馆很暗，先提亮，能对上的景物多得多
    (a, da), (b, db) = (orb.detectAndCompute(light.apply(cv2.cvtColor(i, cv2.COLOR_BGR2GRAY)), MASK) for i in (before, after))
    if da is None or db is None or len(a) < ENOUGH or len(b) < ENOUGH:
        return None
    pairs = [(a[m.queryIdx].pt, b[m.trainIdx].pt) for m, *rest in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2)
             if rest and m.distance < .8 * rest[0].distance]
    if len(pairs) < ENOUGH:
        return None
    one, two = (np.array(side) for side in zip(*pairs))

    def way(p):
        return np.degrees(np.arctan2(p[:, 0] - 640, FOCAL))

    def tall(p):
        return np.degrees(np.arctan2(p[:, 1] - 360, np.hypot(FOCAL, p[:, 0] - 640)))
    gap = (way(one) - way(two))[np.abs(tall(one) - tall(two)) < 1.2]        # 只左右转，高低不该变
    # 对错的散在各处，对的挤在一起：每个角度数一数有几处支持，要比别处明显多
    votes = np.array([np.count_nonzero(np.abs(gap - v) < SPREAD) for v in range(-WIDE, WIDE + 1)])
    best = int(np.argmax(votes))
    other = np.delete(votes, slice(max(0, best - 4), best + 5)).max()
    if votes[best] < ENOUGH or votes[best] < 2.5 * other:
        return None
    return float(np.median(gap[np.abs(gap - (best - WIDE)) < SPREAD]))
