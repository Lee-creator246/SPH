"""在旅馆房间里走到能按 F 的地方：开战的沙漏、随机事件、回血桌、店主、退房处。

红色沙漏的图和找法来自 MurasakiYou/silver-palace-bureau 的 automation/tasks/hilbert_vision.py
（MIT，Copyright (c) 2026 Murasaki）。
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from .. import pages
from ..game import Game, Stuck
from ..reading import Box, Page, closeup
from ..walking import picture
from . import gauge, sight
from .crossing import Crossing

KEEPER = '补给商店'
SIGNS: Box = (28, 0, 1255, 470)
PERSON, AHEAD = 440, 590                    # 人物在画面偏左，近处的东西要对到人物身前
_glass: list[np.ndarray] = []


class GiveUp(Exception):
    """这件事做不成。做不成也能接着打的，外面记一句就行。"""


class Lost(Stuck):
    """这一间走不下去，可以保留进度退出去重来。"""


def exit_glow(page: Page) -> tuple[int, int] | None:
    """远处的退房门：字小得读不出，但门发着蓝光。返回门牌大概的位置，只在找退房门时用。"""
    mask = cv2.inRange(cv2.cvtColor(page.image, cv2.COLOR_BGR2HSV), (102, 70, 130), (122, 255, 255))
    mask[:60] = mask[470:] = 0
    mask[330:, :400] = 0                    # 左下角的头像
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    stats = cv2.connectedComponentsWithStats(mask)[2]
    found = [(area, x + w // 2, y - 26) for x, y, w, h, area in stats[1:].tolist()
             if area >= 250 and h >= 26 and 1.05 <= h / w <= 3 and area > .55 * w * h]
    return max(found)[1:] if found else None


def glass(page: Page) -> tuple[int, int] | None:
    """开战用的红色沙漏。"""
    if not _glass:
        whole = cv2.cvtColor(picture('hotel_glass'), cv2.COLOR_BGR2GRAY)
        _glass.extend(cv2.resize(whole, (round(h * .585), h), interpolation=cv2.INTER_AREA)
                      for h in (80, 100, 126, 152, 188, 235))
    half = cv2.resize(page.image, (640, 360), interpolation=cv2.INTER_AREA)
    gray, best = cv2.cvtColor(half, cv2.COLOR_BGR2GRAY), (.61, None)
    for shape in _glass:
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, shape, cv2.TM_CCOEFF_NORMED))
        h, w = shape.shape
        if score > best[0]:
            b, g, r = cv2.split(half[y:y + h, x:x + w].astype(np.int16))
            pink = (r >= 165) & (r - b > 32) & (b > 85) & (b >= g - 4) & (r - g >= 45)
            if min(pink[:h // 2].mean(), pink[h // 2:].mean()) > .12:
                best = score, (2 * x + w, 2 * y + h)
    return best[1]


def exit_aim(y: int) -> int:
    """远处的退房门放在画面中间，否则会被人物的头挡住；走近以后要偏左才走得到。"""
    return 532 if y < 150 else 625


class Reach:
    def __init__(self, game: Game, crossing: Crossing):
        self.game, self.crossing = game, crossing

    def offered(self, page: Page, action: str) -> bool:
        return any(re.fullmatch(action, text) for text, _ in sight.rows(page))

    def spot(self, page: Page, names: str) -> tuple[int, int, int] | None:
        """名字离该对准的地方差多少，和它的位置。店主头上的字越高离得越近，也就越该对到人物身前。"""
        hits = []
        for word in closeup(page, SIGNS, 1.4).all(f'^({names})$'):
            if word.inside(sight.HUD):
                continue
            aim = round(np.interp(word.y, (100, 190), (PERSON + 30, AHEAD))) if word.text == KEEPER else \
                exit_aim(word.y) if '房' in word.text else AHEAD
            hits.append((word.x - aim, word.x, word.y))
        return min(hits, key=lambda h: abs(h[0]), default=None)

    def to(self, action: str, names: str, red: bool = False, seconds: float = 75.) -> None:
        """转头找到它，走到出现选项。奔跑容易冲过头，走近以后一次只走一小步。red：没看到字就找红色沙漏。"""
        game = self.game
        end = game.clock() + seconds
        looks, stuck, overshoot, last = 0, 0, 0, None
        while game.clock() < end:
            page = game.look()
            if self.offered(page, action):
                game.pause_for(.25)
                if self.offered(game.look(), action):       # 连着两眼都在，才算停稳了
                    return
                game.tap('s', .15)                          # 滑过去了，退一小步
                continue
            if action == '退房离店' and self.offered(page, '住宿激励'):
                game.tap('s', .25)
                game.tap('a', .2)
                game.pause_for(.2)
                continue
            hit = self.spot(page, names)
            if hit is None and red and (seen := glass(page)):
                hit = seen[0] - AHEAD, *seen
            if hit is None and action == '退房离店' and (seen := exit_glow(page)):
                hit = seen[0] - exit_aim(seen[1]), *seen
            if hit is None:
                if pages.recognize(page) not in ('hotel_room', ''):
                    raise GiveUp('画面变了')
                if last is not None and last[1] <= 180 and overshoot < 3:
                    overshoot += 1
                    game.tap('s', .25)
                    game.pause_for(.15)
                    last = None
                    continue
                looks += 1
                if looks > 26:
                    raise GiveUp(f'转了两圈没看到「{action}」')
                if looks == 13:                             # 换个地方再转一圈
                    game.tap('w', .8)
                self.crossing.turn(30)
                last = None
                continue
            overshoot = 0
            off, x, y = hit
            keeper = KEEPER in names
            if keeper and y < 130:                          # 走过头了
                game.tap('s', .2)
                last = None
                continue
            if abs(off) > 60 and not (keeper and y <= 170 and x >= PERSON - 60 and off <= 80):
                self.crossing.turn(gauge.degrees(640 + off))
                last = None
                continue
            stuck = stuck + 1 if last and abs(x - last[0]) < 8 and abs(y - last[1]) < 6 else 0
            if stuck >= 3:                                  # 隔着桌子：往目标那一边绕
                self.crossing.shift('right' if x > PERSON else 'left')
                stuck = 0
            last = x, y
            game.tap('w', .16 if y <= (140 if action == '退房离店' else 230) else .46)
            game.pause_for(.15)
        raise GiveUp(f'没能走到「{action}」旁边')

    def press(self, action: str) -> None:
        """常有几行一起出现。先滚到要的那一行，看清选中了才按 F。"""
        for _ in range(8):
            page = self.game.look()
            rows = sight.rows(page)
            names = [text for text, _ in rows]
            want = next((i for i, text in enumerate(names) if re.fullmatch(action, text)), None)
            if want is None:
                self.game.pause_for(.15)
                continue
            on = [i for i, (_, y) in enumerate(rows) if sight.lit(page, y)]
            extra = any(abs(w.y - rows[want][1]) > 18 for w in closeup(page, sight.ROWS, 1.6).all('[\u4e00-\u9fff]{2}'))
            if on == [want] or not on and len(rows) == 1 and not extra:
                self.game.tap('f')
                return
            self.game.scroll((640, 360), -1 if not on or want > on[0] else 1)
            self.game.pause_for(.25)
        raise GiveUp(f'没能选中「{action}」')
