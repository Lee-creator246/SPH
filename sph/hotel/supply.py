"""补给房：先回血，再到店主那里把这一局的招待券花掉。

招待券只在这一局里有用，退房就没了。不花体力，不充值。买以前核对余额、标价和购买按钮，买完看余额是不是正好少了这么多，
对不上就不再买。商店的版面和“先看品质再买”参考 MurasakiYou/silver-palace-bureau 的 automation/tasks/hilbert_vision.py
（MIT，Copyright (c) 2026 Murasaki）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np

from .. import pages
from ..game import Game, Old
from ..reading import Box, Page, closeup, number
from .reach import KEEPER, GiveUp, Reach

HEAL, BUY = '恢复生命值', '购买'
VOUCHERS: Box = (66, 138, 150, 166)         # 房间左上角
BALANCE: Box = (1060, 14, 1190, 66)         # 商店右上角
LIST: Box = (0, 58, 900, 706)
DETAIL: Box = (896, 533, 1280, 706)
DANGER = '精力|体力|充值|元'
TIERS = {4: '金', 3: '紫', 2: '蓝', 1: '普通'}
FULL, LOW = .97, .7                         # 血量比这高不用回，比这低先买回血的
MOST = 12


def health(image: np.ndarray) -> float | None:
    """底部血条的长度，0 到 1。认不出血条是 None。"""
    left, right = 524, 756
    row = image[666:669, left:right].max(axis=2).mean(axis=0) > 150
    if not row[4:40].any():
        return None
    end = int(np.flatnonzero(row).max()) + 1
    solid = np.r_[row[4:min(end, 86)], row[146:end]]        # 中间盖着数字，不看
    return min(1., end / (right - left - 1)) if solid.mean() >= .95 else None


def vouchers(page: Page) -> int | None:
    """房间左上角的招待券。放大看：小图上会在前面多读一个 1，和商店里的余额就对不上了。"""
    rows = [w.text for w in closeup(page, VOUCHERS, 2.5).words if abs(w.y - 152) < 9]
    return int(rows[0]) if len(rows) == 1 and re.fullmatch(r'\d{1,6}', rows[0]) else None


def tier(hue: float) -> int:
    """商品名后面的光：金 18，紫 133，蓝 109。"""
    return 4 if 10 <= hue < 35 else 2 if 90 <= hue < 122 else 3 if 122 <= hue < 165 else 1


@dataclass(frozen=True)
class Item:
    name: str
    price: int
    tier: int
    sold: bool
    x: int
    y: int

    @property
    def heals(self) -> bool:
        return bool(re.search('生命|治疗|恢复|回复', self.name))


def balance(page: Page) -> int | None:
    got = number(page, BALANCE, r'(\d{1,6})\+?$')
    return got[0] if got else None


def items(page: Page) -> list[Item]:
    words = closeup(page, LIST, 1.5).words
    hsv, found = cv2.cvtColor(page.image, cv2.COLOR_BGR2HSV), []
    for word in words:
        m = re.fullmatch(r'\D?(\d{2,5})', word.text)
        if not m or word.y < 130:
            continue
        x, y = word.x, word.y
        column = sorted((w for w in words if abs(w.x - x) < 42 and w.y < y - 10), key=lambda w: w.y)
        name = ''.join(w.text for w in column if w.y > y - 52)
        sold = any(re.search('已售|售[罄馨整帮督磐警]', w.text) for w in column if w.y > y - 116)
        band = hsv[max(0, y - 54):y - 25, max(0, x - 38):x + 38].reshape(-1, 3)
        glow = band[(band[:, 1] > 60) & (band[:, 2] > 60)]
        quality = tier(float(np.median(glow[:, 0]))) if len(glow) > .3 * max(1, len(band)) else 1
        found.append(Item(name or f'{m[1]}@{x},{y}', int(m[1]), quality, sold, x, y - 29))
    return sorted(found, key=lambda i: (i.y // 20, i.x))


def buy_button(page: Page, price: int) -> tuple[int, int] | None:
    """右边的详情写着同样的价格、购买按钮亮着，才返回按钮的位置。"""
    right = closeup(page, DETAIL, 2.)
    if right.has(DANGER) or not right.has(rf'^\D?{price}$', (896, 533, 1280, 637)):
        return None
    word = right.one('^F?购买$', (896, 619, 1280, 706))
    if word is None:
        return None
    bright = page.image[word.y - 14:word.y + 14, word.x - 64:word.x + 64].max(axis=2).mean()
    return (word.x, word.y) if bright > 120 else None


def pick(shown: list[Item], cash: int, skip: set[str], hurt: bool) -> Item | None:
    """血少先买回血，再按品质从高到低，同品质先买便宜的。"""
    fit = [i for i in shown if not i.sold and i.price <= cash and i.name not in skip]
    return max(fit, key=lambda i: (hurt and i.heals, i.tier, -i.price), default=None)


class Supply:
    def __init__(self, game: Game, reach: Reach):
        self.game, self.reach = game, reach

    def run(self, heal: bool = True, shop: bool = True) -> None:
        """回血和买东西各试一次，做不成也不影响接着打。"""
        for wanted, step in ((heal, self.heal), (shop, self.shop)):
            if not wanted:
                continue
            try:
                self.game.ctx.note('补给房：' + step())
            except GiveUp as why:
                self.game.ctx.note(f'补给房：{why}')
            if not self.back():
                break                       # 交给外面接着看是什么页面

    def heal(self) -> str:
        game = self.game
        page = game.look()
        before, cash = health(page.image), vouchers(page)
        if before is not None and before >= FULL:
            return '生命是满的，不用回血'
        for attempt in range(3):
            if attempt > 0 or not self.reach.offered(game.look(), HEAL):
                self.reach.to(HEAL, HEAL)
            for _ in range(3):
                if not self.reach.offered(game.look(), HEAL):
                    break
                self.reach.press(HEAL)
                now = game.wait(lambda page: (h := health(page.image)) is not None and (before is None or h > before + .01) and h, 2.5)
                if now:
                    return f'回血到 {now:.0%} 以上'
                left = vouchers(game.look())
                if cash is not None and left is not None and left < cash:
                    raise GiveUp(f'按了恢复生命值，招待券少了 {cash - left}，不再按')
                game.pause_for(.2)
        raise GiveUp('按了恢复生命值，血量没变化')

    # ---- 商店 ----
    def shop(self) -> str:
        game = self.game
        cash = game.wait(vouchers, 2.)
        if cash is None:
            raise GiveUp('招待券没读清，不进商店')
        if cash < 10:
            return f'招待券只有 {cash}，不进商店'
        life = health(game.look().image)
        opened = False
        for attempt in range(3):
            if attempt > 0:
                game.tap('s', .2)
                game.pause_for(.2)
            try:
                self.reach.to(BUY, f'{BUY}|{KEEPER}')
            except GiveUp:
                if attempt == 2:
                    raise
                continue
            for _ in range(3):
                if not self.reach.offered(game.look(), BUY):
                    break
                try:
                    self.reach.press(BUY)
                except GiveUp:              # 没选中：退一步重新走近
                    break
                if game.wait_page('hotel_shop', 3.):
                    opened = True
                    break
                game.pause_for(.2)
            if opened:
                break
        if not opened:
            raise GiveUp('按了购买，没有打开商店')
        return self.spend(cash, life is not None and life < LOW)

    def spend(self, cash: int, hurt: bool) -> str:
        game, bought, skip = self.game, [], set()

        def told(why: str) -> str:
            return (f'买了{"、".join(bought)}，' if bought else '没买东西，') + why
        for _ in range(MOST + 6):
            if len(bought) >= MOST:
                break
            page = game.look()
            shown = items(page)
            if not shown or [(i.name, i.price, i.sold) for i in shown] != [(i.name, i.price, i.sold) for i in items(game.look())]:
                if not game.wait(items, 3.):
                    return told('商品没读清')
                continue
            matched = balance(page) == cash
            if not matched:
                for _ in range(4):
                    game.pause_for(.25)
                    page = game.look()
                    if balance(page) == cash:
                        matched = True
                        break
            if not matched:
                return told('余额和招待券对不上')
            item = pick(shown, cash, skip, hurt)
            if item is None:
                break
            game.hit(lambda p: (item.x, item.y) if pages.recognize(p) == 'hotel_shop' else None)
            button = game.wait(lambda p: buy_button(p, item.price), 2.5)
            if not button:
                skip.add(item.name)
                continue
            game.hit(lambda p: buy_button(p, item.price) if balance(p) == cash else None)
            now = self.after()
            if now is None:
                return told('买完没认出余额')
            if now >= cash:
                skip.add(item.name)
                continue
            bought.append(f'{item.name}（{TIERS[item.tier]}，{cash - now}）')
            if cash - now != item.price:
                return told(f'标价 {item.price} 却扣了 {cash - now}，不再买')
            cash, hurt = now, hurt and not item.heals
        return told(f'剩招待券 {cash}')

    def after(self) -> int | None:
        """买完：关掉获得提示，读余额。"""
        last = None
        for _ in range(14):
            self.game.pause_for(.3)
            now, page = self.game.where()
            if now == 'hotel_shop':
                cash = balance(page)
                if cash is not None and cash == last:
                    return cash
                last = cash
            elif now == 'hotel_card':
                try:
                    word = page.one('点击(空白|任意)', (440, 520, 840, 712))
                    self.game.click(word or (640, 593), page)
                except Old:
                    pass
            elif now == 'gained':
                try:
                    self.game.clear(now, page)
                except Old:
                    pass
        return None

    def back(self) -> bool:
        """关掉打开的页面，回到房间。已经在房间里就什么都不按。没回去返回 False。"""
        for _ in range(10):
            now, page = self.game.where()
            if now == 'hotel_room':
                return True
            try:
                if now == 'hotel_card':
                    word = page.one('点击(空白|任意)', (440, 520, 840, 712))
                    self.game.click(word or (640, 593), page)
                elif now == 'gained':
                    self.game.clear(now, page)
                elif now == 'hotel_shop':
                    self.game.tap('esc')
            except Old:
                continue
            self.game.pause_for(.8)
        return False
