"""在大世界里走到一个看得见的标记跟前。

转多少、什么时候边转边走，换算表改自 YXHXianYu/MaaSP 的 agent/stamina/combat.py 里的
compute_beacon_yaw_step 和 track_and_open_reward_beacon（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .game import Game
from .reading import Box, Page, closeup

PROMPT: Box = (560, 290, 960, 470)          # 「F 开启历练」这类提示出现的地方
Spot = tuple[int, int]
_images: dict[str, np.ndarray] = {}


def picture(name: str) -> np.ndarray:
    if name not in _images:
        data = np.frombuffer((Path(__file__).with_name('assets') / f'{name}.png').read_bytes(), np.uint8)
        _images[name] = cv2.imdecode(data, cv2.IMREAD_COLOR)        # imread 读不了中文路径
    return _images[name]


def find_picture(page: Page, name: str, least: float) -> Spot | None:
    """标记在画面哪里。左上角是小地图，上面有一样的小图标，不看。"""
    small = picture(name)
    score = cv2.matchTemplate(page.image, small, cv2.TM_CCOEFF_NORMED)
    score[:220, :220] = -1
    _, best, _, (x, y) = cv2.minMaxLoc(score)
    return (x + small.shape[1] // 2, y + small.shape[0] // 2) if best >= least else None


def reward_mark(page: Page) -> Spot | None:
    """打完以后奖励点上方的白色标记。实机截图上是 0.89，没有它的画面最高 0.63。"""
    return find_picture(page, 'reward_mark', .72)


def prompt(page: Page, pattern: str) -> bool:
    return closeup(page, PROMPT, 1.5).has(pattern)


def turn_for(x: int, y: int, before: int | None = None) -> tuple[int, bool]:
    """标记在 (x, y) 时要转多少（鼠标计数，正数向右）、能不能同时往前走。

    before 是上一眼的偏差：这次偏到了另一边，说明转过头了，减半并允许往前挪步，避免近距离左右来回晃。
    偏得远时标记会贴在屏幕边上，看不出真正差多少，就一次多转些。
    """
    off = x - 640
    side = 1 if off >= 0 else -1
    if y >= 468:                                    # 标记掉到下边，说明在身后
        return side * 2600, False
    u = min(1., abs(off) / 640)
    if u <= .05:
        return 0, True
    if u <= .18:
        amount, walk = 40 + (u - .05) / .13 * 120, True
    elif u < .38:
        amount, walk = 180 + ((u - .18) / .20) ** 1.15 * 360, False
    else:
        amount, walk = 650 + ((u - .38) / .62) ** 1.2 * 1150, False
    if before:
        if off * before < 0:
            amount = max(30, amount / 2)
            if u < .38:                             # 来回过头说明离得很近，边微调边往前挪一步
                walk = True
        elif u >= .38 and abs(off) >= abs(before) * .88:
            amount = max(amount, 1800)
    return side * round(amount), walk


def walk_to(game: Game, find: Callable[[Page], Spot | None], arrived: Callable[[Page], object], steps: int = 60,
            search: bool = True):
    """朝 find 找到的标记走，直到 arrived 连续两帧成立，返回它的结果；走不到返回 None。

    search：看不见标记时原地转着找。为 False 时先直着往前走几步（刚传送过来，入口多半就在正前方）。
    """
    before, last, same, lost, blocked, flips = None, None, 0, 0, 0, 0
    last_side, close_seen = 1, False
    for _ in range(steps):
        page = game.look()
        if arrived(page):
            game.pause_for(.12)
            if got := arrived(game.look()):
                return got
            continue
        spot = find(page)
        if spot is None:
            lost += 1
            before = last = None
            flips = 0
            if lost == 1 and close_seen:            # 刚正对目标往前走就消失，多半走过了光柱，退半步让提示露出来
                close_seen = False
                game.tap('s', .45)
                continue
            close_seen = False
            if not search and lost <= 6:
                game.tap('w', .3)
            else:
                if lost % 8 == 0:                   # 转了一圈还没有，可能贴着墙被挡住了
                    game.tap('s', .4)
                game.turn(last_side * 1300)
            continue
        lost = 0
        amount, walk = turn_for(*spot, before)
        off = spot[0] - 640
        if abs(off) > 20:
            last_side = 1 if off > 0 else -1
        flips = flips + 1 if before and off * before < 0 else 0
        before = off
        if amount:
            game.turn(amount)
        if not walk and flips < 2:
            last = None
            close_seen = False
            continue
        if flips >= 2:
            flips = 0
            close_seen = True
            game.tap('w', .22)
            continue
        # 一直往前走，标记却不动，就是被东西挡住了
        same = same + 1 if last and abs(spot[0] - last[0]) < 10 and abs(spot[1] - last[1]) < 4 else 0
        last = spot
        if same >= 4:
            blocked, same, last, close_seen = blocked + 1, 0, None, False
            if blocked % 3 == 1:
                game.tap('space')
                game.tap('w', .5)
            else:
                game.tap('s', .35)
                game.tap('d' if blocked % 3 == 2 else 'a', .65)
            continue
        close_seen = abs(off) < 220 or spot[1] < 240
        game.tap('w', .3)
    return None
