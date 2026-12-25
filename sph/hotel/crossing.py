"""从选门走进下一间。

1. 看得到能用的钩索就先用，它多半在门旁边；门已经很近就直接走。
2. 看不到要走的门：朝一个方向转，转满一圈还没有，就换个位置再找。
3. 看得到门：偏得多就先转过去，再按住 W 边走边修方向，一直走到换了房间。
4. 被门板挡住就后退、横移；办法都试过了返回 False，由外面保留进度重来。
"""
from __future__ import annotations

import time
from typing import Callable

from ..game import Game
from ..reading import Page
from . import gauge, sight
from .sight import Door

STEP, ROUND = 30, 13                        # 转头找门一次转多少度；转这么多次是一圈再多一下
HOOK_NEAR = 100                             # 门牌在这以上，门已经很近，不用钩索
NEAR = 125                                  # 门牌升到这么高就算到了门口。再看不到是出了画面，继续往前穿过去
ASIDE = 75                                  # 到门口时偏得比这多，就不硬穿
THROUGH, LIMIT, LOST, STUCK = 1.7, 6., .6, .9       # 门牌出画后再走多久；一次最多走多久；丢了多久就停；多久没靠近算被挡住
GIVE_UP = 75.                               # 这么久没有更靠近门，不再试了
SURE = 15.                                  # 量准过比例以后，多久以内不用再试探
LADDER = ('back', 'right', 'back', 'left')  # 换位置的顺序，每项之后都先转一圈找门
MOVES = {'back': ('s', 2), 'right': ('d', 3), 'left': ('a', 3)}


def bearing(y: int) -> float:
    """人物在画面偏左，离门越近，门牌应当越靠左。"""
    return max(520., min(610., 525 + (y - 60) * .4))


def tolerance(y: int) -> int:
    """偏多少以内就可以走。远处可以边走边修，越近越要对准。"""
    return 160 if y >= 168 else 90 if y >= 135 else 55


class Crossing:
    def __init__(self, game: Game):
        self.game = game
        self.ratio, self.sure = gauge.NORMAL, -100.
        self.hooked: set[int] = set()       # 用过钩索的房间
        self.yaw = 0.                       # 累计朝向（度），用于记住扫过的门方向
        self.why = ''

    # ---- 转视角 ----
    def still(self) -> Page:
        """等镜头停稳，最多一秒。"""
        last = self.game.look()
        for _ in range(8):
            self.game.pause_for(.08)
            page = self.game.look()
            if gauge.same(last.image, page.image):
                return page
            last = page
        return last

    def swing(self, before: Page, sent: int) -> tuple[Page, float | None]:
        """转一次，返回转完的画面和真的转了多少度。量得准就顺便改比例。"""
        self.game.turn(sent, whole=True)
        self.game.pause_for(.3)
        after = self.still()
        real = gauge.turned(before.image, after.image)
        ratio = gauge.scale(sent, real)
        if ratio is None:
            return after, None
        if ratio != self.ratio:
            self.game.ctx.note('镜头转得比平时快约 4 倍，已换算' if ratio == gauge.FAST else '镜头转动恢复正常')
        self.ratio, self.sure = ratio, self.game.clock()
        return after, real

    def turn(self, degrees: float) -> Page:
        """向右转 degrees 度（负数向左）。转完量一量，差得多就补。"""
        page = self.still()
        side = 1 if degrees > 0 else -1
        if self.game.clock() - self.sure > SURE:     # 先转一小步量比例，免得一下转过半圈
            page, real = self.swing(page, side * round(8 * gauge.FAST))
            step = side * 8 * gauge.FAST / self.ratio if real is None else real
            self.yaw = (self.yaw + step) % 360
            degrees -= step
        for _ in range(3):
            if abs(degrees) < 3:
                break
            sent = round(degrees * self.ratio)
            page, real = self.swing(page, sent)
            if real is None:
                self.yaw = (self.yaw + degrees) % 360
                break
            self.yaw = (self.yaw + real) % 360
            degrees -= real
            if abs(degrees) < 6:
                break
        return page

    # ---- 看 ----
    def moved(self, page: Page, here: int) -> bool:
        """已经在另一间，或者已经开战。"""
        now = sight.floor(page)
        return bool(now and now[0] != here) or sight.task(page) == 'fight'

    def follow(self, page: Page, door: Door) -> Door | None:
        """走的时候盯住同一扇门，只看它周围一块。"""
        box = (max(0, door.x - 190), max(0, door.y - 60), min(1280, door.x + 190), min(480, door.y + 110))
        def alike(seen):
            return [d for d in seen if d.kind == door.kind and abs(d.x - door.x) <= 130 and abs(d.y - door.y) <= 80]
        same = alike(sight.swords(page, box)) or alike(sight.doors(page, box))      # 图标比识字快得多
        return min(same, key=lambda d: abs(d.x - door.x) + abs(d.y - door.y), default=None)

    # ---- 走 ----
    def walk(self, door: Door, here: int, stop: Callable[[Page], object] = lambda p: False) -> tuple[str, Door]:
        """按住 W 朝门走，边走边修方向。返回停下的原因：进了、出画、没穿过去、没靠近、走满了。"""
        game, begin = self.game, self.game.clock()
        seen, closer, best = begin, begin, door.y
        try:
            while True:
                game.keep('w')
                page, now = game.look(), game.clock()
                if here not in self.hooked and door.y >= HOOK_NEAR and sight.hook(page):
                    return '钩索', door
                near = door.y <= NEAR
                found = self.follow(page, door)
                if found is None:           # 门还看得见，就不可能换了页面；整页识字很慢，看不见时才读
                    if stop(page):
                        return '进了', door
                    if (near or now - seen > .3) and self.moved(page, here):
                        return '进了', door
                    if not near or abs(door.x - bearing(door.y)) > ASIDE:
                        if now - seen >= LOST:
                            return '出画', door
                    elif now - seen >= THROUGH:
                        return '没穿过去', door
                    continue
                seen, door = now, found
                if door.y < best - 3:
                    best, closer = door.y, now
                elif now - closer >= STUCK:
                    return '没靠近', door
                if now - begin >= LIMIT:
                    return '走满了', door
                off = door.x - bearing(door.y)
                if abs(off) > 18:
                    limit = 1800 * self.ratio / gauge.NORMAL
                    game.turn(round(max(-limit, min(limit, .35 * gauge.degrees(640 + off) * self.ratio))), whole=True)
        finally:
            game.hands.lift('w')

    def shift(self, *moves: str | tuple[str, int]) -> None:
        for move in moves:
            key, times = MOVES[move] if isinstance(move, str) else move
            for _ in range(times):
                self.game.tap(key, .2)
                self.game.pause_for(.1)
        self.game.pause_for(.3)

    def go(self, here: int, total: int, stop: Callable[[Page], object]) -> bool:
        """走进下一间返回 True；办法都试过了返回 False。stop 成立（换了页面）也算 True。"""
        game, left = self.game, list(LADDER)
        looks = turns = tries = detours = hooks = 0
        best, progress, side, loose, lost = 999, game.clock(), 1, False, 0
        recall: list[tuple[float, Door]] = []
        held, missed = None, 0              # 刚才还看得见的门，连着几眼没看到
        while game.clock() - progress < GIVE_UP:
            page = game.look()
            if stop(page) or self.moved(page, here):
                return True
            seen = sight.doors(page)
            for d in seen:
                if here in (4, 10) and d.kind == 'supply':
                    continue
                dyaw = (self.yaw + gauge.degrees(d.x, bearing(d.y))) % 360
                if not any(old.kind == d.kind and abs(((dyaw - oy + 180) % 360) - 180) < 25 for oy, old in recall):
                    recall.append((dyaw, d))
            door = sight.choose(seen, here, total, loose)
            if here not in self.hooked and hooks < 2 and not (door and door.y < HOOK_NEAR) and sight.hook(page):
                hooks += 1
                self.hooked.add(here)
                game.ctx.note('用钩索' + (f'靠近{sight.NAMES[door.kind]}门' if door else ''))
                game.tap('f')
                game.pause_for(1.)
                for _ in range(4):          # 落地以后画面才会停稳
                    before = game.look().image
                    game.pause_for(.3)
                    if gauge.same(before, game.look().image):
                        break
                looks = turns = 0
                held = None
                recall.clear()
                continue
            why = ''
            if door is None:
                if held is not None:        # 可能只是漏读，或被人物的头挡住
                    missed += 1
                    if missed < 3:
                        game.pause_for(.1)
                        continue
                    side, held = (1 if held.x >= 640 else -1), None         # 从哪边没的，就往哪边找
                    lost += 1
                    if lost % 2 == 0:
                        self.shift('right')
                        looks = 0
                        continue
                if looks < ROUND:
                    looks += 1
                    self.turn(side * STEP)
                    continue
                if not loose and recall:
                    loose = True
                    picked = sight.choose([d for _, d in recall], here, total, loose=True)
                    if picked is not None:
                        target_yaw = next(oy for oy, old in recall if old is picked)
                        delta = ((target_yaw - self.yaw + 180) % 360) - 180
                        recall.clear()
                        looks = 0
                        self.turn(delta)
                        continue
                recall.clear()
                why, loose = '转了一圈没看到门', True
            else:
                looks, held, missed = 0, door, 0
                if door.y <= best - 20:     # 更近了
                    best, progress, tries, left = door.y, game.clock(), 0, list(LADDER)
                off = door.x - bearing(door.y)
                if abs(off) > tolerance(door.y) and turns < 6:
                    turns += 1
                    self.turn(gauge.degrees(door.x, bearing(door.y)))
                    continue
                if turns >= 6:
                    why = '反复对不准门'
                else:
                    tries += 1
                    turns, held = 0, None
                    end, last = self.walk(door, here, stop)
                    game.ctx.note(f'走向{sight.NAMES[door.kind]}门：{end}')
                    if end == '进了':
                        return True
                    if end == '钩索':
                        tries = max(0, tries - 1)
                        continue
                    if end == '没穿过去':   # 多半撞在打开的门板上：后退，再左右轮流横移
                        if game.wait(lambda p: stop(p) or self.moved(p, here), .8):     # 也可能已经进来了，只是字还没出来
                            return True
                        detours += 1
                        if detours > 4:
                            why = '走到门口没穿过去'
                        else:
                            self.shift(('s', 3), ('a', 3) if detours % 2 else ('d', 5))     # 往右多走两下，不然正好回到原处
                    elif end == '没靠近' or tries >= 3:
                        why = '走过去被挡住'
                    elif end == '出画' and last.y < 168:       # 门牌在头顶上，转圈看不到，退开再看
                        self.shift('back')
                    elif end == '出画':
                        side = 1 if last.x >= 640 else -1
                        lost += 1
                        if lost % 3 == 0:
                            why = '门转过去就看不到'
            if why:
                if not left:
                    self.why = why
                    return False
                step = 'right' if why in ('走过去被挡住', '门转过去就看不到') and 'right' in left else left[0]      # 被挡住时后退再走还是原路
                left.remove(step)
                game.ctx.note(f'{why}，换个位置再找')
                looks, turns, tries, held = 0, 0, 0, None
                self.shift(step)
        self.why = '一直没有靠近门'
        return False
