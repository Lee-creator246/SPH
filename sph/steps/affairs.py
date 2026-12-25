"""去「城中动向 → 万能事务」里的地方：咖啡工坊、红藤秘弈。

顺序参考 YXHXianYu/MaaSP 的 agent/coffee/navigation.py（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

from typing import Iterable

from .. import pages
from ..game import Game, Stuck
from ..reading import FULL, Box, Page
from ..walking import prompt, walk_to
from .trials import balance, twice

PANEL: Box = (720, 550, 1280, 710)
SIGN: Box = (100, 50, 1180, 380)            # 飘在店门口的招牌


def open_city(game: Game) -> int | None:
    """打开城中动向，返回空闲行程。"""
    game.enter('city', '^城中动向$', FULL)
    return twice(game, balance(300, 'city'))


def visit(game: Game, name: str, inside: Iterable[str]) -> str:
    """传送到 name，走到跟前按 F，直到出现 inside 里的某一页。返回是哪一页。"""
    inside = set(inside)
    if game.where()[0] != 'affairs':
        open_city(game)
        game.press_word('^万能事务$', pages.BODY, lambda page: pages.recognize(page) == 'affairs', '打开「万能事务」', seconds=7.)
    game.press_word(f'^{name}$', (0, 200, 1280, 720), lambda page: page.has('^快速移动$', PANEL), f'选「{name}」', seconds=6.)
    game.press_word('^快速移动$', PANEL, lambda page: not page.has('^快速移动$', PANEL), '快速移动')
    if not game.wait_page('world', 60.):
        raise Stuck('传送后没有回到大世界')
    game.pause_for(1.)

    def sign(page: Page):
        near = page.all(name, SIGN)
        return (near[0].x, near[0].y) if near else None
    if not walk_to(game, sign, lambda page: prompt(page, name), search=False):
        raise Stuck(f'没能走到「{name}」门口')
    game.until(lambda page: game.tap('f'), lambda page: pages.recognize(page) != 'world', f'进入「{name}」', seconds=8.)
    return settle_in(game, name, inside)


def settle_in(game: Game, name: str, inside: set[str]) -> str:
    """第一次去会有几页玩法说明，点「确定」翻过去。"""
    for _ in range(40):
        now, page = game.where()
        if now in inside:
            return now
        if page.has('小游戏|操作|玩法|通过左侧|配料|营收|出牌') and page.one('^确定$', (300, 520, 980, 720)):
            game.hit(lambda p: p.one('^确定$', (300, 520, 980, 720)))
        game.pause_for(.6)
    raise Stuck(f'进了「{name}」，但没看到熟悉的页面')
