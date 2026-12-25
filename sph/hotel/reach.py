"""在旅馆房间里走到能按 F 的地方：开战的沙漏、随机事件、回血桌、店主、退房处。

红色沙漏的图和找法来自 MurasakiYou/silver-palace-bureau 的 automation/tasks/hilbert_vision.py
（MIT，Copyright (c) 2026 Murasaki）。
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from .. import pages
from ..boxes import BUS, DetectionBox
from ..game import Game, Stuck
from ..reading import Box, Page, closeup
from ..servo import servo_to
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
    found = [(area, x, y, w, h) for x, y, w, h, area in stats[1:].tolist()
             if area >= 250 and h >= 26 and 1.05 <= h / w <= 3 and area > .55 * w * h]
    if not found:
        return None
    _, x, y, w, h = max(found)
    cx, cy = x + w // 2, y - 26
    BUS.publish(
        [DetectionBox(float(x), float(y), float(x + w), float(y + h), label='退房门', score=1.0, kind='exit', color='#40c4ff')],
        aim=(float(exit_aim(cy)), float(cy)),
        source='hotel_reach',
    )
    return cx, cy


def glass(page: Page) -> tuple[int, int] | None:
    """开战用的红色沙漏。"""
    if not _glass:
        whole = cv2.cvtColor(picture('hotel_glass'), cv2.COLOR_BGR2GRAY)
        _glass.extend(cv2.resize(whole, (round(h * .585), h), interpolation=cv2.INTER_AREA)
                      for h in (80, 100, 126, 152, 188, 235))
    half = cv2.resize(page.image, (640, 360), interpolation=cv2.INTER_AREA)
    gray, best = cv2.cvtColor(half, cv2.COLOR_BGR2GRAY), (.61, None, None)
    for shape in _glass:
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, shape, cv2.TM_CCOEFF_NORMED))
        h, w = shape.shape
        if score > best[0]:
            b, g, r = cv2.split(half[y:y + h, x:x + w].astype(np.int16))
            pink = (r >= 165) & (r - b > 32) & (b > 85) & (b >= g - 4) & (r - g >= 45)
            if min(pink[:h // 2].mean(), pink[h // 2:].mean()) > .12:
                best = score, (2 * x + w, 2 * y + h), (2 * x, 2 * y, 2 * (x + w), 2 * (y + h))
    if best[1] is not None and best[2] is not None:
        x1, y1, x2, y2 = best[2]
        BUS.publish(
            [DetectionBox(float(x1), float(y1), float(x2), float(y2), label='红色沙漏', score=float(best[0]), kind='hourglass', color='#ff5252')],
            aim=(float(AHEAD), float(best[1][1])),
            source='hotel_reach',
        )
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
            hits.append((word.x - aim, word.x, word.y, word, aim))
        if not hits:
            return None
        off, x, y, word, aim = min(hits, key=lambda h: abs(h[0]))
        BUS.publish(
            [DetectionBox(float(word.box[0]), float(word.box[1]), float(word.box[2]), float(word.box[3]),
                          label=word.text, score=1.0, kind='target', color='#ffd54f')],
            aim=(float(aim), float(y)),
            source='hotel_reach',
        )
        return off, x, y

    def to(self, action: str, names: str, red: bool = False, seconds: float = 75.) -> None:
        """转头找到它，使用连续视觉伺服走到出现选项。保留所有过头回退、切页放弃与绕障保护。"""
        game = self.game
        keeper = KEEPER in names
        looks, overshoot = 0, 0
        last_box: DetectionBox | None = None
        backed = False

        def arrived(page: Page) -> bool:
            if self.offered(page, action):
                return True
            if action == '退房离店' and self.offered(page, '住宿激励'):
                game.hands.lift('w')
                game.tap('s', .25)
                game.tap('a', .2)
                game.pause_for(.2)
            return False

        def aim_for(box: DetectionBox) -> float:
            if keeper:
                return float(round(np.interp(box.cy, (100, 190), (PERSON + 30, AHEAD))))
            if '房' in box.label or box.kind == 'exit':
                return float(exit_aim(int(box.cy)))
            return float(AHEAD)

        def detect(page: Page) -> DetectionBox | None:
            nonlocal overshoot, last_box, backed
            hit = self.spot(page, names)
            box: DetectionBox | None = None
            if hit is not None:
                _, x, y = hit
                box = DetectionBox.around(float(x), float(y), 72.0, 28.0, action, score=1.0, kind='target', color='#ffd54f')
            elif red and (seen := glass(page)):
                box = DetectionBox.around(float(seen[0]), float(seen[1]), 64.0, 96.0, '红色沙漏', score=0.85, kind='hourglass', color='#ff5252')
            elif action == '退房离店' and (seen := exit_glow(page)):
                box = DetectionBox.around(float(seen[0]), float(seen[1]), 80.0, 110.0, '退房门', score=0.9, kind='exit', color='#40c4ff')
            if box is None:
                return None
            overshoot = 0
            if keeper and box.cy < 130:                 # 走过头了
                game.hands.lift('w')
                game.tap('s', .2)
                last_box = None
                backed = True
                return None
            last_box = box
            return box

        def on_lost(page: Page, _lost: int) -> bool:
            nonlocal looks, overshoot, last_box, backed
            if backed:
                backed = False
                return True
            if pages.recognize(page) not in ('hotel_room', ''):
                raise GiveUp('画面变了')
            if last_box is not None and last_box.cy <= 180 and overshoot < 3:
                overshoot += 1
                game.tap('s', .25)
                game.pause_for(.15)
                last_box = None
                return True
            looks += 1
            if looks > 26:
                raise GiveUp(f'转了两圈没看到「{action}」')
            if looks == 13:                             # 换个地方再转一圈
                game.tap('w', .8)
            self.crossing.turn(30)
            last_box = None
            return True

        def on_turn(counts: int) -> None:
            if abs(counts) > 220:
                self.crossing.turn(counts / max(1.0, self.crossing.ratio))
            else:
                game.turn(counts, whole=True)

        def on_escape(_escapes: int, box: DetectionBox) -> None:
            self.crossing.shift('right' if box.cx > PERSON else 'left')

        found = servo_to(
            game,
            detect,
            arrived,
            aim_x=aim_for,
            max_steps=400,
            timeout=seconds,
            search=True,
            source='hotel_reach',
            paced=True,
            walk_band=80.0 if keeper else 60.0,
            deadband=24.0,
            close_y=140.0 if action == '退房离店' else 230.0,
            close_h=120.0,
            confirm_delay=0.25,
            overshoot_tap=0.0,
            step_hold=0.28,
            pulse_hold=0.16,
            step_pause=0.16,
            on_lost=on_lost,
            on_turn=on_turn,
            on_escape=on_escape,
        )
        if not found:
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
