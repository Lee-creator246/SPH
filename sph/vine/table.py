"""红藤秘弈：从画面上读牌桌、桌边服务和知情者的说明。读不准就返回 None，不猜。"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

from ..reading import Box, Page, Word, closeup, line, number

COUNT: Box = (622, 660, 660, 681)            # 手牌下面的 8/8
MINE: Box = (1010, 94, 1090, 114)
FOE: Box = (1155, 94, 1250, 114)
ROUND: Box = (1094, 48, 1160, 70)
DISCARDS: Box = (430, 448, 495, 474)
PLAYS: Box = (785, 448, 850, 474)
REROLL: Box = (408, 632, 428, 660)
OFFERS = tuple((x, y) for y in (190, 338) for x in (298, 658))      # 四件商品卡片的左上角
SLOT_X = 227                                # 左边知情者格子


@dataclass(frozen=True)
class Look:
    """牌桌上的数字。"""
    round: int
    rounds: int
    mine: int
    foe: int
    plays: int
    discards: int
    cards: int                              # 手里几张牌


@dataclass(frozen=True)
class Offer:
    name: str
    price: int
    x: int
    y: int
    desc: str

    def as_tuple(self) -> tuple[str, int, int, int, str]:
        return (self.name, self.price, self.x, self.y, self.desc)

    def __iter__(self):                     # shop.deal 按顺序取这五项
        return iter(self.as_tuple())

    def __getitem__(self, index):
        return self.as_tuple()[index]


def read_look(page: Page) -> Look | None:
    turn, mine, foe = number(page, ROUND, r'(\d{1,2})/(\d{1,2})$'), number(page, MINE, r':(\d{1,7})$'), number(page, FOE, r':(\d{1,7})$')
    drop, play, count = (number(page, box, pattern) for box, pattern in (
        (DISCARDS, r'\((\d)\)'), (PLAYS, r'\((\d)\)'), (COUNT, r'^(\d{1,2})/\d{1,2}$')))
    if not (turn and mine and foe and drop and play and count):
        return None
    if not 1 <= turn[0] <= turn[1] or play[0] < 1 or not foe[0]:
        return None
    return Look(turn[0], turn[1], mine[0], foe[0], play[0], drop[0], count[0])


def funds(page: Page, shop: bool = True) -> int | None:
    """秘密线索有几条。"""
    got = number(page, (226, 28, 262, 58) if shop else (252, 27, 290, 50), r'^(\d{1,3})$')
    return got[0] if got else None


def held_count(page: Page, shop: bool = True) -> tuple[int, int] | None:
    """知情者 (有几张, 最多几张)。"""
    got = number(page, (184, 146, 250, 165) if shop else (184, 86, 250, 105), r'(\d)/(\d)$')
    return got if got and got[0] <= got[1] else None


def stable_digits(reads: Sequence[int | None], min_agree: int = 2) -> int | None:
    """数字稳定读取：至少 min_agree 次读出相同数值，且不存在多组势均力敌的冲突读数。"""
    valid = [r for r in reads if r is not None]
    if len(valid) < min_agree:
        return None
    counts = Counter(valid).most_common(2)
    best_val, best_cnt = counts[0]
    if best_cnt < min_agree:
        return None
    if len(counts) > 1 and counts[1][1] >= best_cnt:
        return None                         # 读数在两个数字间抖动，判不稳定
    return best_val


def verify_clue_delta(before: int | None, after: int | None, expected_price: int) -> bool:
    """核对购前与购后线索差是否严格等于标价。"""
    return before is not None and after is not None and expected_price > 0 and before - after == expected_price


def reroll_price(page: Page) -> int | None:
    got = number(page, REROLL, r'^(\d)$')
    if not got or not got[0]:
        return None
    big = closeup(page, (REROLL[0] - 4, REROLL[1] - 4, REROLL[2] + 4, REROLL[3] + 4), 2.)
    check = big.one(r'^(\d)$', (REROLL[0] - 4, REROLL[1] - 4, REROLL[2] + 4, REROLL[3] + 4))
    if check is not None and int(check.text) != got[0]:
        return None
    return got[0]


def lines(words: list[Word]) -> str:
    """几行字按先后连起来。"""
    rows = sorted(words, key=lambda w: w.y)
    out, row = [], []
    for word in rows:
        if row and word.y - row[0].y > 9:
            out += sorted(row, key=lambda w: w.x)
            row = []
        row.append(word)
    out += sorted(row, key=lambda w: w.x)
    return ''.join(w.text for w in out)


def read_offers(page: Page) -> list[Offer]:
    """桌边服务的四件商品。价格要读到两遍一样的才列出来，没列出来的不会买。"""
    found = []
    for left, top in OFFERS:
        big = closeup(page, (left + 98, top + 4, left + 332, top + 140), 2.)
        name = line(page, (left + 102, top + 6, left + 210, top + 28))
        if not name:
            continue
        price = number(page, (left + 249, top + 116, left + 271, top + 140), r'^(\d{1,2})$')
        if not price or not 2 <= price[0] <= 18:        # 没有 1 条线索的商品，读成 1 多半是漏了一位
            continue
        check = big.one(r'^(\d{1,2})$', (left + 245, top + 114, left + 275, top + 140))
        if check is None or int(check.text) != price[0]:  # 放大图里读不到或对不上价格，整张作废不猜
            continue
        desc = lines(big.all('.', (left + 98, top + 28, left + 332, top + 112)))
        found.append(Offer(name, price[0], left + 285, top + 128, desc))
    return found


def slot_y(index: int, held: int, shop: bool = True) -> int:
    """左边第几格知情者（从 0 数）的高度。6 张时排得更密。"""
    return round((186 if shop else 125) + (42.2 if held <= 5 else 36.7) * index)


@dataclass(frozen=True)
class Note:
    """点开一名知情者后弹出的说明。"""
    name: str
    desc: str
    price: int | None       # 卖价；没有出售按钮（宿命）时是 None
    y: int


def read_note(page: Page, y: int) -> Note | None:
    """第 y 行知情者的说明。说明框盖在商品上面，右边商品的字从 x=375 开始，只留左边对齐的行。"""
    big = closeup(page, (267, max(0, y - 16), 520, min(720, y + 200)), 2.)
    title = big.all('^[^+0-9]{2,}$', (300, y + 12, 430, y + 46))
    title = [w for w in title if 325 <= w.x <= 405]
    desc = [w for w in big.words if w.box[0] < 340 and y + 48 < w.y < y + 190]
    if len(title) != 1 or not desc:
        return None
    price = None
    if big.has('出售|卖出', (300, y - 16, 400, y + 16)):
        got = big.one(r'^\D*\d{1,2}$', (275, y - 16, 325, y + 16))
        price = int(re.search(r'\d+', got.text)[0]) if got else None
    return Note(title[0].text, lines(desc), price, y)
