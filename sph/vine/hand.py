"""认手牌：点数靠左上角的字形，花色靠牌面中间图案的颜色，选没选中靠牌有没有抬起来。

点数的字形图 ranks.png 来自 Gloaming02/silverpalace-auto（MIT，见 sph/licenses/silverpalace-auto.txt），识别是自己写的。
坐标按 1920×1080 写，因为字形图是这个大小。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

RANKS = '23456789TJQKA'
SIZE = 1920, 1080
MIDDLE = 969                # 整排牌的中线
WIDTH, TOP, LIFT = 110, 806, 67
GROWN = 1.14                # 抬起来的牌会放大一点
SURE = .72                  # 点数的把握：像不像
AHEAD = .08                 # 比第二像的多出多少才算


@dataclass(frozen=True)
class Card:
    face: str               # 点数 + 花色，例如 TY。花色 Y 月、B 雪、R 蔷薇、G 羽毛
    x: int                  # 点这里（1280×720 的坐标）
    y: int
    raised: bool


@lru_cache(1)
def _strip() -> np.ndarray:
    data = np.fromfile(Path(__file__).with_name('ranks.png'), np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)


@lru_cache(8)
def _glyphs_at(scale: float) -> dict[str, np.ndarray]:
    strip = _strip()
    out = {}
    for i, rank in enumerate(RANKS):
        cell = strip[:, 36 * i:36 * i + 36]
        if scale != 1.:
            cell = cv2.resize(cell, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        out[rank] = cv2.GaussianBlur(cell, (3, 3), 0)
    return out


@lru_cache(1)
def glyphs() -> dict[str, tuple[np.ndarray, np.ndarray]]:
    small, big = _glyphs_at(1.), _glyphs_at(GROWN)
    return {rank: (small[rank], big[rank]) for rank in RANKS}


def places(count: int) -> list[float]:
    """count 张牌各自的左边缘。八张以内一张挨一张，再多就叠起来。"""
    step = WIDTH + .8 if count <= 8 else (916 - WIDTH) / (count - 1)
    left = MIDDLE - (step * (count - 1) + WIDTH) / 2
    return [left + step * i for i in range(count)]


def _match_rank_detail(ink: np.ndarray, templates: dict[str, np.ndarray]) -> tuple[str, float, str]:
    h, w = ink.shape[:2]
    scores = []
    for rank, tpl in templates.items():
        if tpl.shape[0] <= h and tpl.shape[1] <= w:
            scores.append((float(cv2.matchTemplate(ink, tpl, cv2.TM_CCOEFF_NORMED).max()), rank))
    if len(scores) < 2:
        return '', 0., ''
    scores.sort(reverse=True)
    best, second = scores[:2]
    sure = best[0] >= SURE and best[0] - second[0] >= AHEAD
    return (best[1] if sure else ''), best[0], best[1]


def _match_rank(ink: np.ndarray, templates: dict[str, np.ndarray]) -> tuple[str, float]:
    rank, score, _ = _match_rank_detail(ink, templates)
    return rank, score


def _extract_ink(patch: np.ndarray) -> np.ndarray | None:
    if patch.size == 0:
        return None
    ink = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    paper = np.percentile(ink, 85)
    if paper < 70:                          # 没有白底，不是牌
        return None
    ink = np.where(ink < paper * .52, 255, 0).astype(np.uint8)
    return cv2.GaussianBlur(ink, (3, 3), 0)


def _match_scales(ink: np.ndarray, scales: tuple[float, ...]) -> tuple[str, float, str]:
    top_score, top_cand = 0., ''
    for scale in scales:
        rank, score, cand = _match_rank_detail(ink, _glyphs_at(scale))
        if rank:
            return rank, score, cand
        if score > top_score:
            top_score, top_cand = score, cand
    return '', top_score, top_cand


def rank_at(image: np.ndarray, x: float, y: float, raised: bool, step: float = WIDTH) -> tuple[str, float]:
    """(x, y) 是牌的左上角。未抬起且遮挡较小时用旋转 180° 的右下角互相印证，双角冲突则判未知。"""
    ix, iy = round(x), round(y)
    tl_patch = image[max(0, iy - 6):iy + 56, max(0, ix - 14):ix + 58]
    tl_ink = _extract_ink(tl_patch)
    if tl_ink is None:
        return '', 0.
    scales = (GROWN, 1.06, 1.20) if raised else (1., 1.06, GROWN)
    tl_rank, tl_score, tl_cand = _match_scales(tl_ink, scales)

    # 未抬起且未严重叠压时，尝试用右下角（旋转 180°）做双角印证
    if not raised and step >= WIDTH * .9:
        br_y1, br_y2 = iy + 114, iy + 176
        br_x1, br_x2 = ix + WIDTH - 58, ix + WIDTH + 14
        if br_y2 <= image.shape[0] and br_x2 <= image.shape[1] and br_x1 >= 0:
            br_ink = _extract_ink(image[br_y1:br_y2, br_x1:br_x2])
            if br_ink is not None:
                br_rot = cv2.rotate(br_ink, cv2.ROTATE_180)
                br_rank, br_score, _ = _match_scales(br_rot, (1., 1.06))
                if tl_rank and br_rank and br_rank != tl_rank:
                    return '', 0.           # 双角明确冲突，拒绝猜测
                if not tl_rank and br_rank and br_rank == tl_cand and tl_score >= SURE - .06:
                    return br_rank, max(tl_score, br_score)

    return tl_rank, tl_score


def _vote_suit_patch(patch: np.ndarray, thresholds=((70, 60, .6), (35, 50, .65))) -> str:
    if patch.size == 0:
        return ''
    hue, colour, light = (c.astype(int) for c in cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)))
    for min_sat, min_px, share in thresholds:
        strong = (colour > min_sat) & (light > 30)
        chosen = hue[strong]
        if len(chosen) < min_px:
            continue
        votes = {'R': ((chosen < 9) | (chosen > 160)).sum(), 'Y': ((chosen > 13) & (chosen < 33)).sum(),
                 'G': ((chosen > 60) & (chosen < 96)).sum(), 'B': ((chosen > 100) & (chosen < 130)).sum()}
        name = max(votes, key=votes.get)
        if votes[name] >= share * len(chosen):
            return name
    return ''


def suit_at(image: np.ndarray, x: float, y: float, step: float) -> str:
    """牌面中间图案的颜色：三区投票（至少两区一致）优先，稀疏时回退整块高置信判定。"""
    x, y = round(x), round(y)
    patch = image[y + 60:y + 145, x + 12:x + round(min(step, WIDTH)) - 8]
    if patch.size == 0:
        return ''
    h = patch.shape[0]
    if h >= 36:
        step_h = h // 3
        zone_votes = [
            _vote_suit_patch(patch[i * step_h:(i + 1) * step_h if i < 2 else h], ((70, 20, .6), (35, 16, .65)))
            for i in range(3)
        ]
        valid = [v for v in zone_votes if v]
        if len(valid) >= 2:
            top_suit, top_cnt = Counter(valid).most_common(1)[0]
            if top_cnt >= 2:
                return top_suit
            return ''                       # 多个区域明确给出不同花色，拒绝猜测
    return _vote_suit_patch(patch)


def vote_hand(frames: Sequence[list[Card] | None], min_frames: int = 3, quorum: float = 0.7) -> list[Card] | None:
    """多帧手牌多数决：至少 min_frames 帧有效、各帧张数一致，且每格达到 quorum 占比才采信。"""
    valid = [f for f in frames if f]
    if len(valid) < min_frames:
        return None
    count = len(valid[0])
    if any(len(f) != count for f in valid):
        return None
    need = quorum * len(valid)
    consensus: list[Card] = []
    for i in range(count):
        tally = Counter((f[i].face, f[i].raised) for f in valid)
        (face, raised), hits = tally.most_common(1)[0]
        if hits + 1e-9 < need:
            return None
        latest = next(f[i] for f in reversed(valid) if f[i].face == face and f[i].raised == raised)
        consensus.append(latest)
    return consensus


def read_hand(image: np.ndarray, count: int) -> list[Card] | None:
    """认出 count 张牌；有一张没把握就返回 None，不猜。image 是裁掉黑边的画面。"""
    if not 1 <= count <= 12:
        return None
    if image.shape[1::-1] != SIZE:
        image = cv2.resize(image, SIZE, interpolation=cv2.INTER_AREA if image.shape[1] > SIZE[0] else cv2.INTER_CUBIC)
    spots, cards = places(count), []
    step = spots[1] - spots[0] if count > 1 else WIDTH
    for x in spots:
        down = rank_at(image, x, TOP, False, step)
        up = rank_at(image, x - 6, TOP - LIFT, True, step)
        if bool(down[0]) == bool(up[0]) and abs(down[1] - up[1]) < .1:
            return None
        raised = up[1] > down[1]
        rank = (up if raised else down)[0]
        suit = suit_at(image, x - 6 * raised, TOP - LIFT * raised, step)
        if not rank or not suit:
            return None
        cards.append(Card(rank + suit, round((x + min(step, WIDTH) / 2) / 1.5), round((TOP + 100) / 1.5), raised))
    return cards
