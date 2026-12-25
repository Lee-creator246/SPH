"""旅馆战斗里的助战：左下角圆球上有次数，就按 2、3、4 让队友放奇袭。

圆球里的罗马数字是现在能放几次，没有数字就放不了（2026-12-22 看过 66 张战斗画面）。
"""
from __future__ import annotations

import time

import cv2
import numpy as np

from ..game import Game
from ..reading import Page

CENTRE = 139, 596
GAP, GIVE_UP = 1., 6                        # 两次之间至少隔多久；连着几次没反应就不再按


def charges(image: np.ndarray) -> int | None:
    """圆球里的数字：0 到 3。被特效盖住或读不清是 None。"""
    x, y = CENTRE
    ball = cv2.cvtColor(image[y - 25:y + 26, x - 25:x + 26], cv2.COLOR_BGR2HSV)
    digit = ball[11:40, 8:43]
    white = (digit[..., 1] < 75) & (digit[..., 2] > 170)
    share = float(white.mean())
    if share < .02:                         # 没有数字，但看得见蓝色的水
        water = (ball[..., 0] > 85) & (ball[..., 0] < 105) & (ball[..., 1] > 90) & (ball[..., 2] > 60)
        return 0 if .05 < water[8:43, 8:43].mean() < .95 else None
    if not .08 < share < .38:               # 攒满一次时会闪白
        return None
    edges = np.diff(np.pad(white[9:21].astype(np.int8), ((0, 0), (1, 1))), axis=1)
    strokes = int(np.median((edges == 1).sum(axis=1)))
    return strokes if strokes in (1, 2, 3) and abs(share - (.045 + .083 * strokes)) < .05 else None


class Assist:
    def __init__(self, game: Game):
        self.game = game
        self.next, self.failed, self.at, self.before, self.seen = 0, 0, -99., None, None

    def __call__(self, page: Page) -> None:
        """看一眼，连着两眼次数一样、又有次数就按。三名队友轮流。"""
        if self.failed >= GIVE_UP:
            return
        now, count = time.monotonic(), charges(page.image)
        steady, self.seen = count is not None and count == self.seen, count
        if count is None:
            return
        if self.before is not None:
            if count < self.before:
                self.before, self.failed = None, 0
            elif now - self.at >= GAP:
                self.before, self.failed = None, self.failed + 1
                if self.failed >= GIVE_UP:
                    self.game.ctx.note('助战一直没反应，这一局不再按')
                    return
        if self.before is None and count and steady and now - self.at >= GAP:
            self.game.tap('234'[self.next % 3])
            self.next, self.at, self.before = self.next + 1, now, count
