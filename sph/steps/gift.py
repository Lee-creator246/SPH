"""同谋赠礼：每人每天最多 3 份，所有人合计 9 份（最多选 3 位同谋）。一个人送完再去找下一个。

- 顺序：点头像选人 → 进赠礼页，有就先送 → 还差几份就去商店买几个 → 回来接着送 → 下一位。
- 选人：点同谋侧写顶上的头像，再用左上角的名字核对；头像认不出才一个个翻。
- 只送下面表里写着、游戏里也有爱心的。某一位专属的礼物不送，留给用户自己决定。
- 送完一次，游戏会自己退出赠礼页。所以要再和对方说一次话，看「今日可接受」少了几份，对上了才算送成。
- 买了几个，回到赠礼页上就要看得到几个，看不到就停下，不再买。商店走不通时，已有的礼物照样送。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Mapping

import cv2
import numpy as np

from dragon.evidence import keep

from .. import pages
from ..game import Game, NeedUser, Old, Stuck
from ..reading import FULL, Box, Page, closeup, line, number
from ..runner import Skip
from ..walking import PROMPT, picture
from .rewards import close_gains

EACH, DAY = 3, 9                                # 每人每天几份、合计几份
SLOTS = ('first', 'second', 'third')            # 最多选 3 位同谋（3×3=9）
FULL_BOND = 10                                  # 默契满级，不用再送
TIERS = {'gold': '金色', 'purple': '紫色', 'blue': '蓝色'}
PRICES = {'gold': 10000, 'purple': 2000}        # 商店里一个多少古董币
# 谁喜欢什么：（金色，紫色）。2026-12-24 用同谋侧写里的「送礼指南」核对过；汀思黎、红蔷薇、蓝舌、雷可司没核对
LIKES = {name: dict(zip(PRICES, (gold.split(), purple.split()))) for name, gold, purple in (
    ('劳伦', '柔蜜金酒 关键情报', '自律机械猫咪玩偶'),
    ('古科', '袖珍液银卡尺 观赏型液银生物', '观叶植物'),
    ('咯噔队长', '袖珍液银卡尺', '大耳兔牛奶糖 魔术扑克牌'),
    ('尔阁', '柔蜜金酒', '花边杂志 复古唱片'),
    ('库拉蒂', '小型训练器械组', '花边杂志 好运护符'),
    ('摩戈', '永生花束 限量口红', '复古唱片'),
    ('格林', '精致的异国衣装', '花边杂志 魔术扑克牌'),
    ('梭闪', '小型训练器械组 珍稀热带水果', '自律机械猫咪玩偶'),
    ('汀思黎', '袖珍液银卡尺', '大耳兔牛奶糖 科学尖端(合订本)'),
    ('法索', '观赏型液银生物', '科学尖端(合订本) 珐琅怀表'),
    ('厄什栗', '永生花束 精致的异国衣装', '科学尖端(合订本)'),
    ('红蔷薇', '柔蜜金酒 限量口红', '观叶植物'),
    ('考狄莱', '限量口红 精致的异国衣装', '观叶植物'),
    ('菲斯', '限量口红 珍稀热带水果', '花边杂志'),
    ('蓝舌', '关键情报', '复古唱片 魔术扑克牌'),
    ('边沁', '关键情报', '复古唱片 珐琅怀表'),
    ('阿芙', '观赏型液银生物', '大耳兔牛奶糖 自律机械猫咪玩偶'),
    ('雷可司', '小型训练器械组', '珐琅怀表'),
    ('馨西亚二世', '珍稀热带水果', '大耳兔牛奶糖 自律机械猫咪玩偶'),
)}
PARTNERS = tuple(LIKES)
RENAMED = (('灰姑娘', '厄什栗'),)            # 旧设置里的叫法：换成侧写左上角写的名字
TIER_OF = {item: tier for liked in LIKES.values() for tier, items in liked.items() for item in items}

NAME: Box = (45, 38, 260, 68)                   # 同谋侧写左上角的名字
BIG_NAME: Box = (185, 196, 400, 236)            # 侧写中间的大字名
BOND: Box = (410, 194, 501, 278)                # 侧写上的默契等级
BAG_BOND: Box = (1150, 118, 1232, 184)          # 赠礼页右上角的默契等级
GIVE: Box = (500, 145, 625, 180)                # 侧写上的「赠礼」
ASK: Box = (376, 255, 919, 400)                 # 「是否……向某某赠送礼物？」
OPTION: Box = (880, 350, 1130, 430)             # 访客页上的「赠送礼物」
WHO: Box = (940, 135, 1180, 172)                # 访客页、赠礼页右边的名字
LEFT_TODAY: Box = (1110, 494, 1279, 520)        # 这个人今天还能收几份
SHARED: Box = (1155, 524, 1246, 550)            # 今天合计还能送几份；只框标签里面，外面的竖线会被读成 1
ITEM: Box = (30, 430, 420, 462)                 # 选中的礼物叫什么
DEAL_ITEM: Box = (520, 215, 890, 250)           # 购买页：礼物名、数量、总价、确认、取消、加减号
DEAL_COUNT: Box = (545, 380, 665, 406)
DEAL_TOTAL: Box = (850, 380, 950, 406)
DEAL_OK: Box = (690, 490, 820, 526)
DEAL_NO: Box = (460, 490, 590, 526)
DEAL_ROWS: Box = (540, 375, 760, 475)
MORE: Box = (800, 400, 890, 456)                # 加号在这一带
PURSE: Box = (1070, 25, 1145, 56)               # 商店列表右上角的古董币
SEND: Box = (1090, 640, 1250, 680)
UNPICK: Box = (900, 640, 1080, 680)             # 清空选择
CHEER: Box = (1040, 250, 1270, 292)             # 送完以后，右边冒出来的「某某默契度+400」
BAR = 41                                        # 同谋侧写顶上那排头像的高度
FACES = ('阿芙', '考狄莱', '古科', '库拉蒂', '馨西亚二世', '摩戈', '汀思黎', '劳伦', '厄什栗', '法索', '格林', '尔阁',
         '边沁', '咯噔队长', '梭闪', '菲斯')     # assets/partners.png 里头像的顺序，和游戏里一样
FIRST, PITCH, MOST = 73, 63.33, 18              # 礼物栏：第一格的横坐标、间隔、一屏几格


# ---- 看 ----

def called(text: str, names=TIER_OF) -> str:
    """认出来的字是哪件礼物。同一件礼物每次会认错一两个字，各处写法也不完全一样。"""
    def han(t): return re.sub('[^\u4e00-\u9fff]', '', t)
    if len(han(text)) < 3:
        return ''
    score, best = max((SequenceMatcher(None, han(text), han(name)).ratio(), name) for name in names)
    return best if score >= .7 else ''


def who_is(text: str) -> str:
    """文字里写的是哪位同谋，不认识的返回空串。三个字以上的名字许认错一个字（「厄什栗」常读成「厄什票」）。"""
    text = re.sub('[^\u4e00-\u9fff]', '', text)
    for name in PARTNERS:
        if name in text:
            return name
    for name in PARTNERS:
        size = len(name)
        if size >= 3 and any(sum(a != b for a, b in zip(name, text[i:i + size])) == 1 for i in range(len(text) - size + 1)):
            return name
    return ''


def partner(page: Page) -> str:
    """同谋侧写上是谁。左上角的字认不出是谁（「摩戈」常只读出「摩」），再看中间的大字；还不行就返回读到的字。"""
    found = re.search('[\u4e00-\u9fff·]+', line(page, NAME))
    small = found[0] if found else ''
    return who_is(small) or who_is(line(page, BIG_NAME)) or small


@dataclass(frozen=True)
class Tile:
    x: int
    tier: str               # 看不准是空的
    heart: bool             # 有爱心，对方喜欢


def tiles(image: np.ndarray) -> list[Tile]:
    """礼物栏里有哪些格子。品质看格子底下那条亮线的颜色，爱心在左上角。"""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    out = []
    for i in range(MOST):
        x = round(FIRST + PITCH * i)
        bar = hsv[617:621, x - 20:x + 20].reshape(-1, 3)
        if np.median(bar[:, 2]) < 140:          # 没有亮线，后面都是空格
            break
        vivid = bar[(bar[:, 1] >= 40) & (bar[:, 2] >= 140)]
        tier = ''
        if len(vivid) >= len(bar) * .6:
            hue = float(np.median(vivid[:, 0]))
            tier = next((t for t, (low, high) in {'gold': (13, 32), 'blue': (92, 120), 'purple': (123, 150)}.items()
                         if low <= hue <= high), '')
        corner = hsv[573:589, x - 18:x - 2].reshape(-1, 3)
        red = ((corner[:, 0] <= 6) | (corner[:, 0] >= 174)) & (corner[:, 1] >= 95) & (corner[:, 2] >= 200)
        out.append(Tile(x, tier, bool(red.mean() > .3)))
    return out


def quota(page: Page) -> tuple[int, int] | None:
    """（这个人今天还能收几份含额外额度，今天合计还能送几份）。"""
    bonus = number(page, LEFT_TODAY, r'^([0-3])[/7|f+][3了][（(]\+(\d{1,2})[)）]')
    left = (bonus[0] + bonus[1],) if bonus else number(page, LEFT_TODAY, r'^([0-3])[/7|f+][3了](?!\d)')
    shared = number(page, SHARED, r'[赠鹏][送递]:?(\d{1,2})$')
    return (left[0], shared[0]) if left and shared and shared[0] <= 12 else None


def tile_amount(page: Page, x: int) -> tuple[int, int] | None:
    """选中的格子右下角写着「2/6」：选了几个、一共几个。礼物图案常在前面多认出一个字，所以斜杠前只看一位。"""
    pattern = r'([1-9])[/7|]([0-9]+)$'                      # 斜杠常认成 7
    box = (x - 31, 596, x + 29, 621)
    if got := number(page, box, pattern):
        return got
    crop = page.image[box[1]:box[3], box[0]:box[2]]     # 白字叠在亮的图案上常读漏，只留白的部分再读一次
    if not crop.size:
        return None
    ink = np.where(crop.min(axis=2) > 205, 0, 255).astype(np.uint8)
    big = cv2.resize(cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR), None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
    return next(((int(m[1]), int(m[2])) for w in page._read(big) if (m := re.search(pattern, w.text))), None)


def faces(image: np.ndarray) -> dict[str, int]:
    """侧写顶上那排头像：{名字: 横坐标}，从左到右。录像里认对的都在 .72 以上，同一处只留最像的。"""
    strip, size, hits = picture('partners'), picture('partners').shape[0], []
    bar = image[BAR - 25:BAR + 27, 290:925]
    for i, name in enumerate(FACES):
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(bar, strip[:, i * size:(i + 1) * size], cv2.TM_CCOEFF_NORMED))
        hits.append((score, x + 290 + size // 2, name))
    found: list[tuple[int, str]] = []
    for score, x, name in sorted(hits, reverse=True):
        if score >= .72 and all(abs(x - other) > 40 for other, _ in found):
            found.append((x, name))
    return {name: x for x, name in sorted(found)}


def deal(page: Page, price: int) -> tuple[str, int, int] | None:
    """购买页：礼物名、选了几个、一共多少古董币。弹窗还在淡入、没读全时返回 None。

    标题「道具详情」带花纹，背景一换就读错，不能靠它认。选了几个按总价算；数量那行读得出时，要和总价对得上。
    """
    if not page.has('^确认$', DEAL_OK) or not page.has('^取消$', DEAL_NO) or not page.has('数量|限购', DEAL_ROWS):
        return None
    item = next((name for w in page.all('', DEAL_ITEM) if (name := called(w.text))), '')
    total = number(page, DEAL_TOTAL, r'(\d+)$')
    if not item or not total:
        return None
    count = number(page, DEAL_COUNT, r'数量:?(\d+)$')
    if total[0] % price or count and count[0] * price != total[0]:
        return None                         # 正在变，或者读错了：等对得上再说
    return item, total[0] // price, total[0]


def plus(image: np.ndarray) -> tuple[int, int] | None:
    """购买页上的加号在哪里。旁边的双箭头是加到最多，不能点。"""
    l, t, r, b = MORE
    mark = picture('plus')
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(image[t:b, l:r], mark, cv2.TM_CCOEFF_NORMED))
    return (l + x + mark.shape[1] // 2, t + y + mark.shape[0] // 2) if score >= .8 else None


def purse(page: Page) -> int | None:
    """商店列表右上角还有多少古董币。"""
    got = number(page, PURSE, r'^(\d+)$')
    return got[0] if got else None


def is_on(*ids: str):
    return lambda page: (now := pages.recognize(page)) in ids and now


# ---- 做 ----

class Giver:
    PAGES = 40              # 翻同谋最多翻几页

    def __init__(self, game: Game, tier: str = 'gold', each: int = EACH, coins: int = 0):
        self.game, self.tier, self.each, self.coins = game, tier, each, coins
        self.sent = 0
        self.shared: int | None = None          # 今天合计还能送几份
        self.short: list[str] = []              # 礼物不够的人
        self.shop_why = ''
        self.got: Counter = Counter()           # 这次给眼前这个人补买到的
        self.last = 0, ''                       # 上次点的礼物格子和名字
        self.bulk = True                        # 能不能一次选好几份

    def note(self, text: str) -> None:
        self.game.ctx.note('赠礼：' + text)

    def shot(self, tag: str) -> None:
        """留一张截图，跑完可以核对。"""
        keep(self.game.look(), tag)

    def settled(self, read, old=None, seconds: float = 4.) -> tuple[Page, Any] | None:
        """动手以后等画面换完：read 读到的不是 old，并且连着两次一样，才算数。等不到返回 None。"""
        game, last = self.game, [None]

        def test(page: Page):
            for again in range(4):              # 只读一小块字很快，连看几眼，再让外面查一次有没有弹窗
                if again:
                    game.pause_for(.08)
                    page = game.look()
                now = read(page)
                same = bool(now) and now != old and now == last[0]
                last[0] = now
                if same:
                    return page, now
            return None
        return self.game.wait(test, seconds)

    @property
    def budget(self) -> int:
        """补买还能花多少。今天早些时候花掉的也算在内。"""
        return self.coins - self.game.spent.get('coins', 0) - self.game.earlier.get('coins', 0)

    # -- 找人 --
    def flip(self, key: str, want: str = '') -> Page | None:
        """在同谋侧写里一直往一边翻，看到 want 就停。到头了返回 None。没看清是谁就重看，不接着翻。"""
        game, last, still = self.game, '', 0
        for _ in range(self.PAGES * 2):
            got = self.settled(lambda p: who if (who := partner(p)) in LIKES else '', last, 2.5) or self.settled(partner, last, 1.)
            if got is None:
                still += 1
                now = self.settled(partner, None, 1.5)
                if now is None or now[1] != last:
                    if still > 3:
                        raise Stuck('打开了同谋侧写，但没读到名字')
                    continue
                if still > 1:
                    return None                 # 按了两次都没换人，到头了
                game.tap(key)
                continue
            still, (page, last) = 0, got
            if want and last == want:
                self.note(f'侧写：翻到「{last}」')
                return page
            game.tap(key)
        return None

    def by_face(self, name: str) -> Page | None:
        """点头像切到这个人，再用名字核对。不在这一屏就点最边上的一位，那排头像会跟着移过去。"""
        game, tried = self.game, set()
        for _ in range(8):
            got = self.settled(lambda p: tuple(faces(p.image).items()), None, 1.5) if name in FACES else None
            if got is None:
                return None
            page, spots = got[0], dict(got[1])
            now = partner(page)
            if now == name:
                self.note(f'侧写：点头像找到「{name}」')
                return page
            want = name
            if name not in spots:
                places = [FACES.index(n) for n in spots]
                me = FACES.index(name)
                want = list(spots)[-1] if me > max(places) else list(spots)[0] if me < min(places) else ''
                if not want or want == now or want in tried:
                    return None
                tried.add(want)
            game.hit(lambda p: (at[want], BAR) if pages.recognize(p) == 'partner' and want in (at := faces(p.image)) else None)
            self.settled(lambda p: who if (who := partner(p)) in LIKES else '', now, 2.5)
        return None

    def find(self, name: str) -> Page | None:
        """在同谋侧写里找到这个人。头像认不出就两个方向都翻到头，还没有，就是没有这个同谋。"""
        self.game.enter('partner', '^同谋$', (680, 340, 840, 420))
        return self.by_face(name) or self.flip('e', name) or self.flip('q', name)

    def open_bag(self, name: str) -> bool:
        """打开给这个人的赠礼页。不用送或送不了返回 False。"""
        game = self.game
        if not self.find(name):
            self.note(f'同谋里没有「{name}」，跳过')
            return False
        bond = number(game.look(), BOND, r'^(\d{1,2})$')
        if bond and bond[0] >= FULL_BOND:
            self.note(f'{name} 默契已满，跳过')
            return False
        if not game.wait(lambda p: p.has('^赠礼$', GIVE), 3.):
            self.note(f'{name} 现在不能赠礼，跳过')
            return False
        if not self.settled(lambda p: partner(p) == name, None, 3.):    # 背景会动，单张画面偶尔读不到名字
            cur = partner(game.look())
            raise Stuck(f'侧写切到了「{cur or "未知"}」，不是「{name}」')
        game.press_word('^赠礼$', GIVE, lambda p: pages.recognize(p) != 'partner', '点「赠礼」', seconds=6.)
        self.talk(name)
        return True

    def talk(self, name: str) -> None:
        """和这个人说上话，打开赠礼页。"""
        game = self.game
        self.meet(name)
        self.note(f'和「{name}」说上话了')
        got = game.wait(lambda p: p if pages.recognize(p) == 'gift_visitor' and self.whose(p) else None, 4.)
        if got is None or not self.same(got, name):
            raise Stuck(f'来的人不是「{name}」')
        game.press_word('^赠送礼物$', OPTION, is_on('gift_bag'), '打开赠礼页')
        if not self.same(game.look(), name):
            raise Stuck(f'赠礼页上不是「{name}」')
        self.note(f'赠礼页：认到「{name}」')

    @staticmethod
    def whose(page: Page) -> str:
        return line(page, WHO)

    def same(self, page: Page, name: str) -> bool:
        return who_is(self.whose(page)) == name or any(who_is(w.text) == name for w in page.all('.', (940, 135, 1280, 172)))

    def meet(self, name: str) -> None:
        """回事务所，和这个人说上话，直到出现「赠送礼物」。"""
        game = self.game
        asked, turns, quiet = -1e9, 0, 0
        for _ in range(240):
            now, page = game.where()
            if now == 'gift_visitor':
                return
            if now == 'gift_ask':
                quiet = 0
                if name not in (who_is(''.join(w.text for w in p.all('', ASK))) for p in (page, closeup(page, ASK, 1.5))):
                    game.hit(lambda p: p.one('^取消$', (440, 400, 610, 450)))
                    raise Stuck(f'弹出的提示不是给「{name}」送礼')
                if game.clock() - asked >= 1.5 and game.hit(lambda p: p.one('^确认$', (680, 400, 830, 450))):
                    asked = game.clock()
            elif now == 'loading':
                quiet = 0
            elif page.has('互动动作|身体检查'):     # 选成了「互动」
                game.tap('esc')
            else:
                prompts = self.prompts(page)
                if '对话' in prompts:
                    quiet, turns = 0, turns + 1
                    if turns > 6:
                        break
                    if '互动' in prompts:           # 两个选项，默认停在上面的「互动」
                        game.scroll((957, 350), -1)
                        game.pause_for(.2)
                        game.scroll((957, 350), -1)
                    game.tap('f')
                    game.pause_for(1.)
                elif now == 'world':
                    quiet += 1
                    if quiet > 40:
                        break
                elif not now and turns:             # 对方在说话，点一下接着说
                    game.hit(lambda p: (640, 400) if not pages.recognize(p) and not p.has('对话$', PROMPT) else None)
                    game.pause_for(.5)
            game.pause_for(.4)
        raise Stuck(f'没能和「{name}」说上话')

    @staticmethod
    def prompts(page: Page) -> set[str]:
        """站在人面前时可以按 F 的几个选项。"""
        return {re.sub(r'^[|丨F\[\]【】]+', '', w.text) for w in closeup(page, PROMPT, 1.5).words}

    def leave(self) -> None:
        """从赠礼页出来，直接打开主菜单，好去找下一个人。背景亮时大世界常认不出，看到面前有「对话」就够了。"""
        game = self.game
        for _ in range(25):
            now, page = game.where()
            if now == 'menu':
                return
            try:
                if now in ('gift_bag', 'gift_visitor', 'gift_ask', 'gained', 'pass_up'):
                    game.clear(now, page)
                    game.pause_for(.5)
                elif now == 'world' or not now and '对话' in self.prompts(page):
                    game.tap('esc')
                    if game.wait(is_on('menu'), 4.):
                        return
                elif now == 'partner':
                    return
                elif now == 'shop' or not now and self.goods(page):     # 从商店退出来
                    game.tap('esc')
                    game.pause_for(.7)
            except Old:
                continue
            game.pause_for(.3)
        game.home()

    # -- 送 --
    @staticmethod
    def bond_full(page: Page) -> bool:
        """赠礼页或侧写页上是否已达默契满级。"""
        got = number(page, BAG_BOND, r'^(\d{1,2})$') or number(page, BOND, r'^(\d{1,2})$')
        return bool(got and got[0] >= FULL_BOND)

    def choose(self, x: int) -> tuple[Page, str]:
        """点一下礼物格子，等这一格真的选中、名字稳定了，返回画面和礼物名字。没看清时名字是空的。"""
        game = self.game
        game.until(lambda p: game.click((x, 594), p), lambda p: p.has('^赠送$', SEND), '选礼物')

        def read(page: Page) -> str:
            if not page.has('^赠送$', SEND) or tile_amount(page, x) is None:     # 这一格还没选中，名字可能是上一件的
                return ''
            text = ''.join(w.text for w in closeup(page, ITEM, 2.).words) or ''.join(w.text for w in page.all('.', ITEM))
            return called(text) or text
        # 换了一格，名字也该跟着换。等不到换，才当成真的还是同一件（送完一件，后面的格子会往前补）
        old = self.last[1] if self.last[0] != x else None
        got = (old and self.settled(read, old, 2.)) or self.settled(read) or (game.look(), '')
        self.last = x, got[1]
        return got

    def load(self, x: int, count: int) -> int:
        """选中以后，在同一格上再点几下，一次送好几份。返回现在选了几份，看不清返回 0。"""
        have = 1
        while have < count:
            if not self.game.hit(lambda p: (x, 594) if p.has('^赠送$', SEND) else None):
                return 0
            got = self.settled(lambda p: p.has('^赠送$', SEND) and (tile_amount(p, x) or (0,))[0], have, 2.)
            if got is None:
                return (tile_amount(self.game.look(), x) or (0,))[0]
            if got[1] != have + 1:
                return got[1]
            have += 1
        return have

    def row(self) -> list[Tile]:
        """礼物栏里有哪些格子。格子是慢慢显出来的，等连着两眼一样。"""
        got = self.settled(lambda p: tuple(tiles(p.image)), None, 3.)
        return list(got[1]) if got else []

    def unpick(self) -> None:
        self.game.press_word('^清空选择$', UNPICK, lambda p: not p.has('^清空选择$', UNPICK), '清空选择')

    def pick(self, name: str, skip: set[int]) -> tuple[str, Tile, int] | None:
        """选中一件合适的礼物，返回（名字，格子，一共几个）；没有合适的返回 None。skip 记着看过、不能送的格子。"""
        game = self.game
        while True:
            fits = [t for t in self.row() if t.x not in skip and t.tier in (self.tier, '') and (t.heart or self.tier == 'blue')]
            if not fits:
                return None
            tile = max(fits, key=lambda t: (t.tier == self.tier, -t.x))
            page, text = self.choose(tile.x)
            item = called(text)
            amount, total = tile_amount(page, tile.x) or (None, 0)
            if TIER_OF.get(item, tile.tier) == self.tier and amount == 1 and (item in LIKES[name][self.tier] or self.tier == 'blue'):
                return item or text or '礼物', tile, total
            self.note(f'{name}：看到「{text or "没读清"}」，选中 {"没读清" if amount is None else amount} 个，不送这一件')
            skip.add(tile.x)
            self.unpick()

    @staticmethod
    def ended(page: Page, before: tuple[int, int]) -> str:
        """点了「赠送」以后送出去没有：冒出「默契度+」，或者退回角色面前，或者还在赠礼页但份数变了。"""
        if page.has('默契度', CHEER):
            return '默契度涨了'
        now = pages.recognize(page)
        if now == 'gift_bag':
            return '还在赠礼页' if quota(page) not in (None, before) else ''
        return '回到大世界' if now == 'world' else ''

    def send(self, name: str, skip: set[int], need: int) -> int:
        """送一次，看到份数少得对才算。返回送了几份，没有合适的礼物返回 0。"""
        game = self.game
        before = self.settled(quota)
        if before is None:
            raise Stuck('没读到今天还能送几份')
        left, shared = before[1]
        found = self.pick(name, skip)
        if found is None:
            return 0
        item, tile, total = found
        if total < self.got[item]:
            raise NeedUser(f'给 {name} 买了 {self.got[item]} 个「{item}」，赠礼页上只看到 {total} 个，先停下')
        want = min(need, left, shared, total)
        count = self.load(tile.x, want) if self.bulk and want > 1 else 1
        if not 1 <= count <= want:              # 多点几下的结果和想的不一样，以后一份一份送
            self.note(f'一次选 {want} 份没成，改成一份一份送')
            self.bulk = False
            if game.look().has('^清空选择$', UNPICK):
                self.unpick()
            return self.send(name, skip, 1)
        self.note(f'{name}：选中「{item}」，{TIERS[self.tier]}，{"有" if tile.heart else "没有"}爱心，送 {count} 个')
        self.shot('gift-要送')
        game.promise('gifts', count)
        if not game.hit(lambda p: p.one('^赠送$', SEND) if pages.recognize(p) == 'gift_bag' else None):
            game.pending.pop('gifts', None)
            raise Stuck('没找到「赠送」按钮')

        def ended(page: Page) -> str:
            now = pages.recognize(page)
            if now in ('gained', 'pass_up'):    # 收下的提示、默契升级的提示
                try:
                    game.clear(now, page)
                except Old:
                    pass
                return ''
            return self.ended(page, (left, shared))
        how = game.wait(ended, 15.)
        if not how:
            raise Stuck(f'点了赠送「{item}」，没看到送出去')
        self.shot('gift-送出')
        after = None
        try:
            if how != '还在赠礼页':
                self.talk(name)
            after = self.settled(quota)
        except Stuck:
            if how != '默契度涨了' or count < min(left, shared):
                raise
            after = None, (left - count, shared - count)        # 今天的份数用完了，可能不能再打开赠礼页；默契度涨了就算送成
            self.note(f'{name} 今天收满了，没能再打开赠礼页核对份数')
        if after is None:
            raise Stuck(f'送了「{item}」以后，没读到今天还能送几份')
        after_left, after_shared = after[1]
        left_delta, shared_delta = left - after_left, shared - after_shared
        valid_bounds = (0 <= shared_delta <= count) and (0 <= left_delta <= count)
        matched = (
            shared_delta == count
            or left_delta == count
            or (how == '默契度涨了' and (shared_delta > 0 or left_delta > 0))
        )
        if not (valid_bounds and matched):        # 不算送成，这样不会自动再送一次
            raise Stuck(f'送「{item}」后，今天的份数从 {left}（合计 {shared}）变成 {after_left}（合计 {after_shared}），对不上，先停下')
        if (left_delta, shared_delta) != (count, count):
            self.note(f'{name}：送出 {count} 份后合计 {shared}→{after_shared}、单人 {left}→{after_left}（含心情加成或不计次），确认送成')
        game.paid('gifts', count)
        self.sent += count
        self.shared = after_shared
        self.got[item] = max(0, self.got[item] - count)
        self.note(f'{name} 收下 {count} 个「{item}」，今天还能收 {after_left} 份')
        return count

    def need(self) -> int:
        """按设定还要给这个人送几份。优先看「今日可赠送」（合计剩余），再看个人剩余（含 (+N) 额外额度）。"""
        got = self.settled(quota)
        if got is None:
            raise Stuck('没读到今天还能送几份')
        left, self.shared = got[1]
        if self.shared <= 0:
            return 0
        if self.each >= EACH:
            return min(left, self.shared)
        return max(0, min(self.each - max(0, EACH - left), left, self.shared))

    def give(self, name: str) -> None:
        """有就先送；还差几份就去买几个，回来接着送；送完若触发心情 (+1) 额外额度且总次数未满，最多补送 1 轮。"""
        self.got.clear()
        if not self.open_bag(name):
            return
        for bonus_pass in range(2):
            want = self.need()
            if not want:
                return
            need = self.hand_over(name, want)
            if need:
                if not self.restock(name, need):
                    return
                # 退出商店后人物仍站在该同谋面前，直接对话；若面前没有「对话」再回侧写重开
                reopened = False
                if self.game.wait(lambda p: pages.recognize(p) == 'gift_visitor' or '对话' in self.prompts(p), 2.):
                    try:
                        self.talk(name)
                        reopened = True
                    except Stuck:
                        reopened = False
                if not reopened and not self.open_bag(name):
                    raise NeedUser(f'给 {name} 买好了礼物，但没能再打开赠礼页，先停下')
                need = self.hand_over(name, min(need, self.need()))
                if self.got.total():
                    raise NeedUser(f'给 {name} 买的 {self.got.total()} 个礼物没送出去，先停下，礼物还在背包里')
                if need:
                    return
            if bonus_pass > 0 or self.each < EACH or not self.shared or pages.recognize(self.game.look()) != 'gift_bag':
                return
            if self.bond_full(self.game.look()) or self.need() <= 0:
                return
            self.note(f'{name} 触发额外赠礼额度，继续赠送')

    def hand_over(self, name: str, need: int) -> int:
        """在赠礼页上送，直到份数够了或者没有合适的。返回还差几份。"""
        skip: set[int] = set()
        while need > 0:
            if self.bond_full(self.game.look()):
                self.note(f'{name} 默契已满，停止继续赠送')
                return 0
            count = self.send(name, skip, need)
            if not count:
                self.note(f'{name} 还差 {need} 份，赠礼页上没有合适的{TIERS[self.tier]}礼物了')
                break
            need -= count
            skip.clear()                        # 送完一件，后面的格子可能往前补
        return need

    # -- 补买 --
    def restock(self, name: str, need: int) -> bool:
        """去银河商港给这个人一次买齐，买到了就返回 True。走不通就记下原因。"""
        price, liked = PRICES.get(self.tier, 0), LIKES[name][self.tier] if self.tier in PRICES else []
        count = min(need, max(0, self.budget // price)) if price else 0
        if count < need:
            self.short.append(name)
        if not count:
            return False
        self.note(f'{name} 还差 {need} 份，去商店买 {count} 个「{"」或「".join(liked)}」')
        self.leave()
        try:
            self.enter_shop()
            self.shot('gift-商店')
            self.note('商店里有：' + '、'.join(self.goods(self.game.look())))
            if self.buy(liked, price, count) < count:
                self.short.append(name)
        except Stuck as error:
            if self.game.pending:               # 可能已经扣了钱，不能再接着做
                raise
            self.shop_why = str(error)
            self.short.append(name)
            self.note(f'商店没走通（{error}）')
        self.game.home()
        return self.got.total() > 0

    @staticmethod
    def goods(page: Page) -> dict[str, tuple[int, int]]:
        """商店这一页上有哪些礼物、在哪里。"""
        return {item: (w.x, w.y) for w in page.words if (item := called(w.text))}

    def enter_shop(self) -> None:
        game = self.game
        game.menu()
        game.press_word('商港$', (880, 340, 1080, 420), lambda p: p.words and not is_on('menu', 'world')(p),
                        '打开银河商港', seconds=7.)
        for tab in ('^内幕交换$', '^礼物$'):
            if game.wait(self.goods, 1.5):
                return
            if game.wait(lambda p: p.one(tab), 2.):
                game.hit(lambda p: p.one(tab))
                game.pause_for(.8)
        if not game.wait(self.goods, 3.):
            raise Stuck('商店里没看到礼物')

    def buy(self, liked: list[str], price: int, count: int) -> int:
        """买 count 件对方喜欢的，一次选够数量。返回买了几件；没有货返回 0，钱不够就少买。"""
        game = self.game
        item = game.wait(lambda p: next((i for i in liked if i in self.goods(p)), ''), 3.)
        if not item:
            self.note(f'商店里没有「{"、".join(liked)}」')
            return 0
        got = self.settled(purse)
        if got is None:
            raise Stuck('商店里没读到还有多少古董币')
        money = got[1]
        if money < price * count:
            self.note(f'古董币只剩 {money}，买不了 {count} 个')
            count = money // price
        if not count:
            return 0

        def opened(page: Page) -> bool:
            return bool(now := deal(page, price)) and now[0] == item

        def pick_card(page: Page):              # 购买页还在淡入时不点
            if pages.recognize(page) != 'shop' or item not in self.goods(page):
                return False
            game.click(self.goods(page)[item], page)
        try:
            game.until(pick_card, opened, f'选「{item}」')
        except Stuck:
            self.shot('gift-购买页没认出')
            raise Stuck(f'选「{item}」没有成功（画面：{game.look().gist(20)}）') from None
        seen, dead = None, 0
        while True:                             # 点一下加号，等数量真的变了再点下一下
            got = self.settled(lambda p: deal(p, price), seen, 3.)
            if got:
                seen, dead = got[1], 0
            elif dead >= 3 or seen is None:
                self.shot('gift-数量没变')
                raise Stuck(f'点了加号，数量还是 {seen[1]}' if seen else '购买页上没读清数量和总价')
            if seen[1] >= count:
                break
            if not game.hit(lambda p: plus(p.image) if deal(p, price) else None):
                game.pause_for(.3)
            dead += 1
        want = (item, count, price * count)
        self.shot('gift-购买页')
        if seen != want:
            raise Stuck(f'购买页上是「{seen[0]}」{seen[1]} 个共 {seen[2]} 古董币，要的是「{item}」{count} 个共 {want[2]}')
        self.note(f'商店：「{item}」{count} 个，共 {want[2]} 古董币，余额 {money}')
        game.promise('coins', want[2])
        if not game.hit(lambda p: p.one('^确认$', DEAL_OK) if deal(p, price) == want else None):
            game.pending.pop('coins', None)
            raise Stuck('没点到购买页上的「确认」')
        if not game.wait(lambda p: p.has('已获得|获得奖励') and pages.recognize(p) == 'gained', 15.):
            self.shot('gift-没看到买到')
            raise Stuck(f'点了确认买「{item}」，没看到「已获得」')
        self.shot('gift-买到')
        close_gains(game, 'shop')
        now = self.settled(purse)
        if now is None or money - now[1] != want[2]:        # 不算买成，这样不会自动再买一次
            raise Stuck(f'买「{item}」后余额从 {money} 变成 {now[1] if now else "没读清"}，应该少 {want[2]}，先停下')
        game.paid('coins')
        self.got[item] += count
        self.note(f'补买了 {count} 个「{item}」，花了 {want[2]} 古董币')
        return count

    # -- 全部 --
    def run(self, names: list[str]) -> str:
        for name in names:
            if self.shared == 0:
                self.note('今天的份数已经送完')
                break
            self.give(name)
            self.leave()
        self.game.home()
        early = self.game.earlier.get('gifts', 0)
        text = f'送出 {self.sent} 份' + (f'（今天之前已送 {early} 份）' if early else '')
        if coins := self.game.spent.get('coins', 0):
            text += f'，补买花了 {coins} 古董币'
        if self.short:
            text += f'；{"、".join(dict.fromkeys(self.short))} 的礼物不够'
        if self.shop_why:
            text += f'；商店没走通：{self.shop_why}'
        if not self.sent and not self.short:
            raise Skip('今天没有要送的')
        return text


def order(params: Mapping[str, Any]) -> list[str]:
    """要送的同谋，按第 1～3 位顺序排好并去重（最多 3 位）。"""
    return list(dict.fromkeys(name for key in SLOTS if (name := params.get(key, '')) in LIKES))


def cannot(params: Mapping[str, Any]) -> str:
    """设置不对时的原因。"""
    if params.get('tier', 'gold') not in TIERS:
        return '不认识的礼物品质'
    for key in SLOTS:
        if (name := params.get(key, '')) and name not in LIKES:
            return f'不认识的同谋：{name}'
    return '' if order(params) else '没有选择同谋'


def run(game: Game, params: Mapping[str, Any]) -> str:
    coins = int(params.get('coins', DAY * PRICES['gold'])) if params.get('restock', True) else 0
    each = min(EACH, max(1, int(params.get('each', EACH))))
    giver = Giver(game, params.get('tier', 'gold'), each, coins)
    return giver.run(order(params))
