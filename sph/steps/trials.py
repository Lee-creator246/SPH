"""待办事项里的「历练」：读体力、选分类、找副本。盘点和清体力都用。

页面顺序参考 YXHXianYu/MaaSP 的 agent/stamina/navigation.py（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Callable

from .. import pages
from ..game import Game, Stuck
from ..reading import Box, Page, Word, closeup
from .rewards import is_on, open_roam

SIDE: Box = (40, 180, 345, 680)             # 左边的分类（含日常筹备～重案回顾）
CARDS: Box = (350, 190, 1270, 620)          # 右边的副本
GROUPS = {
    '日常筹备': ('资金筹集', '实战锻炼', '动机分析'),
    '潜质探索': ('燃烧实验', '凝结实验', '电激实验', '重力实验', '辐射实验', '纯化实验', '腐化实验'),
    '行装整顿': ('狼王的狩猎', '督察的管制', '乱党的骚动', '滚石的炮火', '异国的挑战', '骑士的决斗', '飞驰的灯影', '逃犯的计谋'),
    '手法积累': ('英雄的道路', '护卫的刚韧', '凶手的执意', '亡者的谕示', '救星的援手', '证人的裁决'),
    '重案回顾': ('永恒与瞬息', '告别与焚毁'),
}


def alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def pick(words: list[Word], name: str) -> Word | None:
    """名字最像的那一个。花体字常认错一个字，但差不多像的有两个时不猜。"""
    ranked = sorted(((alike(w.text, name), w) for w in words), key=lambda pair: -pair[0])
    if not ranked or ranked[0][0] < .6 or len(ranked) > 1 and ranked[0][0] - ranked[1][0] < .15:
        return None
    return ranked[0][1]


def twice(game: Game, read: Callable[[Page], int | None], seconds: float = 6.) -> int | None:
    """连续两眼读到一样的数才算。数字在滚动、画面在淡入时，单看一眼会错。"""
    last: list = [None]

    def same(page: Page):
        now, before = read(page), last[0]
        last[0] = now
        return (now,) if now is not None and now == before else None
    got = game.wait(same, seconds)
    return got[0] if got else None


def balance(most: int, page_id: str) -> Callable[[Page], int | None]:
    """右上角的「74/240」。"""
    def read(page: Page) -> int | None:
        if pages.recognize(page) != page_id:
            return None
        box: Box = (960, 10, 1280, 66)
        got = page.fraction(box, most) or closeup(page, box).fraction(box, most)
        return got[0] if got and got[0] <= 999 else None
    return read


def weekly_left(page: Page) -> int | None:
    """周本详情页左上角「本周可收取奖励次数：1/3」。"""
    if pages.recognize(page) != 'trial':
        return None
    for word in page.all(r'本周.*次数:?[0-3]/3', (0, 55, 340, 105)):
        return int(re.search(r'([0-3])/3', word.text)[1])
    return None


def open_trials(game: Game) -> None:
    """直接打开「历练」：按 F2 进待办事项，如果已经在历练就直接用，不再绕去「城中漫游」。"""
    now = game.where()[0]
    if now == 'trials':
        return
    if now not in ('roam', 'todo'):
        game.home()
        game.until(lambda page: game.tap('f2'),
                   lambda page: pages.recognize(page) in ('todo', 'trials', 'roam'),
                   '打开待办事项')
        if game.where()[0] == 'trials':
            return
    game.press_word('历练$', (345, 130, 540, 185), is_on('trials'), '切到「历练」')


def card_button(page: Page, name: str, tall: bool = False) -> Word | None:
    """副本 name 的「前往」。卡片有三种排法：按钮在名字下面、同行右边，或重案回顾的竖卡底部。"""
    candidates = [w for w in page.all('.', CARDS) if w.text != '前往']
    exact = [w for w in candidates if w.text == name]
    if len(exact) == 1:
        title = exact[0]
    else:
        sub = [w for w in candidates if name in w.text]
        title = sub[0] if len(sub) == 1 else pick(candidates, name)
    if title is None:
        return None
    near = [w for w in page.all('^前往$', CARDS)
            if (0 < w.y - title.y < 380 and -60 < w.x - title.x < 120 if tall else
                0 < w.y - title.y < 140 and -60 < w.x - title.x < 190 or abs(w.y - title.y) < 22 and w.x > title.x)]
    return min(near, key=lambda w: abs(w.x - title.x) + abs(w.y - title.y)) if near else None


def _group_visible(page: Page, group: str) -> bool:
    names = GROUPS.get(group, ())
    if not names:
        return True
    # 停在「培养目标」页时可能也会出现「实战锻炼」，必须确认不是培养目标页
    if page.has('培养还需获取资源|更换培养目标', (350, 160, 1270, 710)):
        return False
    candidates = [w for w in page.all('.', CARDS) if w.text != '前往']
    for n in names:
        if any(w.text == n or n in w.text for w in candidates) or pick(candidates, n) is not None:
            return True
    return False


def open_card(game: Game, group: str, name: str) -> None:
    """在历练列表里点副本 name 的「前往」。点到为止，后面是哪一页由调用的人看。"""
    open_trials(game)
    tall = group == '重案回顾'
    tab = lambda page: page.one(f'^{group}$', SIDE) or pick(page.all('.', SIDE), group)
    for _ in range(3):
        if game.wait(tab, 3.):
            game.hit(tab)
            game.pause_for(.5)
            if game.wait(lambda page: _group_visible(page, group), 2.):
                break
        else:
            game.scroll((200, 420), -3)
            game.pause_for(.3)

    def try_click() -> bool:
        if game.wait(lambda page: card_button(page, name, tall), 2.):
            game.until(lambda page: game.click(word, page) if (word := card_button(page, name, tall)) else False,
                       lambda page: pages.recognize(page) != 'trials', f'打开「{name}」', seconds=6.)
            return True
        return False

    for turn in range(6):
        if turn:
            game.scroll((760, 430), -4)
        if try_click():
            return
    # 若列表一开始就被滚在下方，回滚到顶部再查一次
    game.scroll((760, 430), 10)
    game.pause_for(.4)
    if try_click():
        return
    raise Stuck(f'历练列表里没找到「{name}」')
