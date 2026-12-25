"""红藤秘弈：进牌桌、出牌、桌边服务买东西、结算领奖，一局接一局。

认牌、算分、出牌推演、选购在 sph/vine/。流程和“同一张牌先核对再出、买完看线索少没少”的办法参考
Gloaming02/silverpalace-auto（MIT，见 sph/licenses/silverpalace-auto.txt），代码是自己写的。
不点「红藤尽头」，不补充空闲行程，不买也不用火漆印章。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .. import pages
from ..game import Game, Old, Stuck
from ..reading import Box, Page, closeup, number
from ..runner import Skip
from ..vine import play, shop
from ..vine.hand import Card, read_hand, vote_hand
from ..vine.score import BASE, LAGERS, Knower, Table, deck_profile, evaluate, grow, reconcile_play, rest
from ..vine.table import (SLOT_X, Look, funds, held_count, read_look, read_note, read_offers, reroll_price,
                          slot_y, verify_clue_delta)
from .affairs import visit
from .trials import balance, twice

INSIDE = ('vine_rival', 'vine_levels', 'vine_table', 'vine_shop')
VINE_PAGES = (*INSIDE, 'vine_done', 'vine_last', 'vine_play', 'vine_skip', 'vine_hint', 'vine_quit', 'vine_round', 'vine_pause')
IN_MATCH = ('vine_table', 'vine_play', 'vine_shop', 'vine_round', 'vine_pause', 'vine_done', 'vine_last', 'vine_skip', 'vine_hint', 'vine_quit')
PLAY, DISCARD = (816, 461), (461, 461)
TAKE = '^领取(奖励)?$'
AWAY = 640, 300                             # 点这里只会关掉说明框，不会碰到别的
TIP = '^点击任意(处|位置)继续'
PREVIEW: Box = (480, 42, 800, 92)           # 选好牌以后，上面写着的牌型名
HAND_NAMES = tuple(sorted(BASE, key=len, reverse=True))
LEVEL = (530, 86, 605, 110), (660, 86, 765, 110)        # 选好牌以后，上面写着这种牌型的传闻和可信度


def preview_hand(page: Page) -> str | None:
    """选牌后牌桌上方显示的牌型名；读不到返回 None。"""
    for word in page.all('|'.join(HAND_NAMES), PREVIEW):
        for name in HAND_NAMES:
            if name in word.text:
                return name
    return None


@dataclass
class Hand:
    """一眼看到的牌桌。"""
    page: Page
    look: Look
    cards: list[Card]

    @property
    def faces(self) -> tuple[str, ...]:
        return tuple(card.face for card in self.cards)

    @property
    def raised(self) -> set[int]:
        return {i for i, card in enumerate(self.cards) if card.raised}


@dataclass
class Match:
    """这一局打到哪了。"""
    table: Table = field(default_factory=Table)
    round: int = 0
    seen: list[str] = field(default_factory=list)       # 本回合打出、弃掉的牌
    spare: int = 0                          # 本回合还剩几次弃牌
    checked: bool = False                   # 左边有谁，核对过了
    unread: int = 0                         # 连续几次核对没读全
    swap: bool = True                       # 换卡没出过岔子
    sort: bool = True                       # 拖动换位置没出过岔子
    no_reroll: bool = False                 # 换一批失败过，本局不再换
    mismatches: int = 0                     # 选牌后牌型预览对不上的连续次数
    bad: set[str] = field(default_factory=set)          # 买不成的商品
    guess: tuple[int, int] | None = None    # (回合, 打完后应有的分)
    last_play: tuple[int, int, tuple[str, ...], Table, int] | None = None  # (回合, 战前分, 出牌, 战前牌桌, 预计涨分)


# ---- 领奖 ----
SHARES = (585, 388, 692, 415)
MORE, FEWER = (753, 350), (530, 350)
UNIT = 5                                    # 一份 5 点空闲行程、5000 银币
END: Box = (380, 620, 960, 700)             # 结算页下面一排按钮


@dataclass(frozen=True)
class Bill:
    shares: int
    most: int

    @property
    def cost(self) -> int:
        return self.shares * UNIT


def read_bill(page: Page) -> Bill | None:
    """结算页上的份数。份数、花费、银币三个数对得上才算。"""
    take = page.one(TAKE, END) if pages.recognize(page) == 'vine_done' else None
    shares = take and number(page, SHARES, r'^(\d{1,2})/(\d{1,2})$')
    if not shares or not 1 <= shares[0] <= shares[1] <= 40:
        return None
    cost = number(page, (take.x - 18, 612, take.x + 60, 640), r'(\d{1,3})$')
    coins = number(page, (590, 481, 689, 505), r'^(\d{4,6})$')
    if cost != (shares[0] * UNIT,) or coins != (shares[0] * 5000,):
        return None
    return Bill(*shares)


class Seat:
    """坐在牌桌前：看牌、出牌、买东西。"""

    def __init__(self, game: Game):
        self.game, self.match, self.rounds = game, Match(), 8

    def note(self, text: str) -> None:
        self.game.ctx.note(text)

    # ---- 出牌 ----
    def glance(self) -> Hand | None:
        page = self.game.look()
        if pages.recognize(page) != 'vine_table':
            return None
        if page.has(TIP, pages.FULL):       # 新手提示盖着牌桌
            self.game.hit(lambda p: AWAY if p.has(TIP, pages.FULL) else None)
            return None
        look = read_look(page)
        cards = look and read_hand(page.full, look.cards)
        return Hand(page, look, cards) if cards else None

    def steady(self) -> Hand | None:
        """连着两眼一样立即采信；有轻微单帧抖动时用 3 帧多数决确认。离开牌桌就返回 None。"""
        last = None
        same_look: list[Hand] = []
        for _ in range(40):
            now = self.glance()
            if now and last and (now.look, now.cards) == (last.look, last.cards):
                return now
            if now:
                if same_look and same_look[-1].look != now.look:
                    same_look.clear()
                same_look.append(now)
                if len(same_look) >= 3:
                    voted = vote_hand([h.cards for h in same_look[-4:]], min_frames=3, quorum=0.7)
                    if voted is not None:
                        return Hand(now.page, now.look, voted)
            elif pages.recognize(self.game.look()) not in ('vine_table', 'vine_play', ''):
                return None
            last = now
            self.game.pause_for(.25)
        raise Stuck('手牌或分数一直没认清，没有出牌')

    def turn(self) -> None:
        """出一次牌或弃一次牌。"""
        hand = self.steady()
        if hand is None:
            return
        if hand.raised:                     # 上次停在选牌的时候，先放下
            self.choose(hand, set())
            return
        match, look = self.match, hand.look
        if look.round != match.round:
            self.new_round(look)
        if match.last_play and match.last_play[0] == look.round:
            _, prev_mine, prev_faces, prev_table, pred_score = match.last_play
            actual_delta = look.mine - prev_mine
            if actual_delta != pred_score:
                rec = reconcile_play(prev_faces, prev_table, actual_delta)
                if rec.calibrated_index is not None:
                    res = evaluate(prev_faces, rec.table)
                    match.table = replace(match.table, knowers=grow(rec.table.knowers, prev_faces, res))
                    self.note(rec.note)
                else:
                    self.note(f'这一手预计到 {prev_mine + pred_score} 分，实际 {look.mine}')
        elif match.guess and match.guess[0] == look.round and match.guess[1] != look.mine:
            self.note(f'这一手预计到 {match.guess[1]} 分，实际 {look.mine}')
        match.guess, match.last_play, match.spare = None, None, look.discards
        need = look.foe - look.mine
        if need <= 0:                       # 已经赢了，过场还没出来
            self.game.pause_for(1.)
            return
        step = play.plan(hand.faces, match.table, need, look.plays, look.discards, match.seen)
        if not 1 <= len(step.picks) <= 5 or step.discard and not look.discards:
            raise Stuck('算出来的出牌不合规则，没有出')
        faces = [hand.faces[i] for i in step.picks]
        what = f'弃 {" ".join(faces)}' if step.discard else f'出{step.name} {" ".join(faces)}，{step.score} 分'
        self.note(f'第 {look.round}/{look.rounds} 回合 {look.mine}/{look.foe}：{what}')
        chosen = self.choose(hand, set(step.picks))
        if chosen is None:
            return
        if not step.discard:
            shown = preview_hand(chosen.page)
            if shown and shown != step.name:
                if match.mismatches < 2:
                    match.mismatches += 1
                    self.note(f'牌型预览是「{shown}」，不是预计的「{step.name}」，放下重看')
                    self.choose(chosen, set())
                    return
                self.note(f'牌型预览仍为「{shown}」，按当前选牌出牌')
            else:
                self.learn(step.name, chosen.page)
            match.mismatches = 0
        spot = DISCARD if step.discard else PLAY

        def gone(page: Page):
            now = read_look(page) if pages.recognize(page) == 'vine_table' else None
            return pages.recognize(page) != 'vine_table' or now and (now.plays, now.discards) != (look.plays, look.discards)
        self.game.until(lambda page: self.game.click(spot, page), gone, '弃牌' if step.discard else '出牌', tries=2)
        match.seen += faces
        if not step.discard:
            eval_table = replace(match.table, discards=look.discards, last_play=look.plays == 1)
            result = evaluate(tuple(faces), eval_table)
            match.table = replace(match.table, knowers=grow(match.table.knowers, tuple(faces), result))
            match.guess = look.round, look.mine + result.score
            match.last_play = (look.round, look.mine, tuple(faces), eval_table, result.score)

    def new_round(self, look: Look) -> None:
        match = self.match
        if match.round and look.round == match.round + 1:
            match.table = replace(match.table, knowers=rest(match.table.knowers, match.spare))
        elif match.round or look.round != 1:        # 中途接手，或者漏了一回合：到商店再核对
            match.checked = False
        match.round, match.seen, match.guess, match.last_play, match.mismatches, self.rounds = (
            look.round, [], None, None, 0, look.rounds
        )

    def choose(self, hand: Hand, want: set[int]) -> Hand | None:
        """让抬起来的正好是 want 这几张。每次都重新看牌，牌变了就放弃。"""
        for _ in range(4):
            for i in sorted(hand.raised ^ want):
                card = hand.cards[i]
                self.game.hit(lambda page, card=card: (card.x, card.y - 30 * card.raised))
                self.game.pause_for(.12)
            self.game.pause_for(.35)
            now = self.steady()
            if now is None or now.faces != hand.faces or now.look != hand.look:
                return None
            hand = now
            if hand.raised == want:
                return hand
        raise Stuck('牌没有选对，没有出')

    def learn(self, name: str, page: Page) -> None:
        """牌桌上写着这种牌型现在的传闻和可信度，照着改，免得漏了以前喝过的拉格。"""
        chips, mult = (number(page, box, r'^(\d{1,4})$') for box in LEVEL)
        if not chips or not mult or chips[0] < BASE[name][0] or mult[0] < BASE[name][1]:
            return
        table = self.match.table
        if table.levels.get(name, BASE[name]) != (chips[0], mult[0]):
            self.match.table = replace(table, levels={**table.levels, name: (chips[0], mult[0])})

    # ---- 桌边服务 ----
    def shop(self) -> None:
        game, match = self.game, self.match
        count = twice(game, held_count)
        if count and (count[0] != len(match.table.knowers) or not match.checked and match.unread < 2):
            self.inspect(count[0])
        if match.sort and match.checked:
            self.arrange()
        rolls, left, misses = 0, self.left(), 0
        for _ in range(24):
            page = game.look()
            if pages.recognize(page) != 'vine_shop':
                return
            cash, count = funds(page), held_count(page)
            if cash is None:                # 刚花完线索时红字「-5」会盖住数字，等一下再看
                misses += 1
                if misses >= 6:
                    break
                game.pause_for(.3)
                continue
            misses = 0
            items = [item for item in read_offers(page)
                     if item.name not in match.bad and shop.identify(item.name, item.desc) not in match.bad]
            room = count[1] - count[0] if count and count[0] == len(match.table.knowers) else None
            deal = shop.deal(items, cash, match.table, room, left, match.swap and match.checked)
            if deal:
                if deal.sell is None:
                    self.buy(deal, cash, items)
                elif not self.sell(deal.sell, count[0]):
                    match.swap = False
                continue
            if match.no_reroll:
                break
            price = reroll_price(page)
            if price != shop.REROLL_COST or not shop.should_reroll(cash, price, rolls, room=room, left=left):
                break
            rolls += 1
            if not self.spend((499, 645), cash, price):
                match.no_reroll = True
                self.note('换一批商品失败，本局不再换货')
                break
            self.note(f'换一批商品，花 {price} 条线索')
        if match.sort and match.checked:
            self.arrange()
        game.until(lambda page: game.click((802, 645), page), lambda page: pages.recognize(page) != 'vine_shop', '下一回合')

    def left(self) -> int:
        return max(0, self.rounds - self.match.round)

    def spend(self, spot: tuple[int, int], cash: int, price: int) -> bool:
        """点一下，严格核对购前减购后线索差等于标价；未立即对上时隔 0.28 秒重读最多 3 次。只点一次。"""
        if not self.game.hit(lambda page: spot if pages.recognize(page) == 'vine_shop' else None):
            return False
        if self.game.wait(lambda page: verify_clue_delta(cash, funds(page), price), 6.):
            return True
        for _ in range(3):
            self.game.pause_for(.28)
            if verify_clue_delta(cash, funds(self.game.look()), price):
                return True
        return False

    def buy(self, deal: shop.Deal, cash: int, shown=()) -> None:
        name, price, x, y, desc = deal.item
        match = self.match
        page = self.game.look()
        if pages.recognize(page) != 'vine_shop' or not any(
                (o.x, o.y) == (x, y) and o.price == price
                and (o.name == name or shop.identify(o.name, o.desc) == name)
                for o in read_offers(page)):
            return
        if not self.spend((x, y), cash, price):
            self.note(f'「{name}」没有买成')
            match.bad.add(name)
            for item in shown:
                if (item.x, item.y) == (x, y):
                    match.bad.add(item.name)
            return
        self.note(f'买「{name}」，花 {price} 条线索')
        table = match.table
        if name in LAGERS:
            hand, chips, mult = LAGERS[name]
            a, b = table.levels.get(hand, BASE[hand])
            match.table = replace(table, levels={**table.levels, hand: (a + chips, b + mult)}, upgrades=table.upgrades + 1)
        else:
            match.table = replace(table, knowers=(*table.knowers, shop.knower(name, price, desc)))
        self.game.pause_for(.5)

    def open_note(self, index: int, held: int):
        """点开左边第几格的说明。"""
        y = slot_y(index, held)
        if not self.game.hit(lambda page: (SLOT_X, y) if pages.recognize(page) == 'vine_shop' else None):
            return None
        return self.game.wait(lambda page: read_note(page, y), 3.)

    def close_note(self) -> None:
        self.game.hit(lambda page: AWAY)
        self.game.pause_for(.3)

    def sell(self, index: int, held: int) -> bool:
        """卖掉第几格。名字、卖价都对得上才点出售，确认格数减少或线索增加后才更新记录。"""
        match, old = self.match, self.match.table.knowers[index]
        cash, note = funds(self.game.look()), self.open_note(index, held)
        if not note or cash is None or shop.identify(note.name, note.desc) != old.name or note.price != shop.refund(old):
            self.close_note()
            return False
        if not self.game.hit(lambda page: (341, note.y) if read_note(page, note.y) else None):
            self.close_note()
            return False

        def sold(page: Page) -> bool:
            now_count = held_count(page)
            if now_count is not None and now_count[0] == held - 1:
                return True
            return funds(page) == cash + note.price and (now_count is None or now_count[0] < held)

        if not self.game.wait(sold, 5.):
            match.checked = False
            self.close_note()
            return False
        self.note(f'卖掉「{old.name}」，收回 {note.price} 条线索')
        knowers = match.table.knowers
        match.table = replace(match.table, knowers=knowers[:index] + knowers[index + 1:])
        self.game.pause_for(.5)
        return True

    def inspect(self, held: int) -> None:
        """逐个点开左边的知情者，按说明重新记一遍。某格没读出来时尽量保留原记录，连续读不全就不再反复点。"""
        prev = self.match.table.knowers
        old = {k.name: k for k in prev if k.name}
        raw = []
        for i in range(held):
            note = self.open_note(i, held)
            knower = note and shop.held(note.name, note.desc, note.price)
            if knower and knower.name in old:
                knower = replace(knower, paid=old[knower.name].paid or knower.paid)
            raw.append(knower)
        seen = {k.name for k in raw if k}
        found = []
        for i, knower in enumerate(raw):
            if knower:
                found.append(knower)
            elif i < len(prev) and prev[i].name and prev[i].name not in seen:
                found.append(prev[i])
                seen.add(prev[i].name)
            else:
                found.append(Knower())
        if held:
            self.close_note()
            self.note('手里的知情者：' + '、'.join(shop.describe(k) or '没认出来' for k in found))
        self.match.table = replace(self.match.table, knowers=tuple(found))
        self.match.checked = all(k is not None for k in raw) and all(k.name for k in found)
        self.match.unread = 0 if self.match.checked else self.match.unread + 1

    def arrange(self) -> None:
        """知情者从上到下依次算分，把乘的放到加的下面。"""
        match = self.match
        plan = shop.best_order(match.table, self.left())
        if not plan:
            return
        order, gain = plan
        held = len(order)
        self.note(f'调整知情者的顺序，预计多 {gain:.0%}')
        for a, b in shop.moves(order):
            self.game.drag((SLOT_X, slot_y(a, held)), (SLOT_X, slot_y(b, held) + (8 if b > a else -8)))
            self.game.pause_for(.8)
        want = [match.table.knowers[i].name for i in order]
        self.inspect(held)
        if [k.name for k in match.table.knowers] != want:
            self.note('顺序没有拖成，这一局不再调整')
            match.sort = False


class Vine:
    """一局接一局，直到局数够了，或者空闲行程花到上限。"""

    def __init__(self, game: Game, mode: str = 'repeat', rounds: int = 1, claim: bool = False, budget: int = 5,
                 retry_loss: bool = True, finish_only: bool = False):
        self.game, self.mode, self.claiming, self.retry = game, mode, claim, retry_loss
        self.unlimited = (rounds == 0 or mode == 'continuous') and not finish_only
        self.rounds = 0 if (self.unlimited or finish_only) else rounds - game.earlier.get('rounds', 0)
        self.budget = budget - game.earlier.get('leisure', 0)
        self.seat = Seat(game)
        self.won = self.lost = 0
        self.level: int | None = None       # repeat 模式下记住第一次选中的难度
        self.deck_key: str = 'standard'     # 按对手编号/关卡说明识别的牌堆模型
        self.why = ''                       # 为什么停下

    @property
    def spare(self) -> int:
        return self.budget - self.game.spent.get('leisure', 0)

    def enough(self) -> str:
        """该停了就说明原因。rounds == 0 表示不限局数直到打完或预算耗尽；领奖时同时检查预算与局数上限。"""
        if self.why:
            return self.why
        if not self.unlimited and self.rounds <= 0:
            return '局数够了'
        if self.claiming and self.spare < UNIT:
            return '空闲行程花到上限了'
        if not self.unlimited and self.won + self.lost >= self.rounds:
            return '局数够了'
        return ''

    # ---- 进场 ----
    def start(self) -> bool:
        """在关卡页点「开始竞秘」或「继续游戏」。返回开始没有。"""
        game = self.game
        go = '^(开始竞秘|继续游戏|开始游戏|开始挑战)$'
        if self.claiming:
            idle = twice(game, balance(300, 'vine_levels'))
            if idle is None:
                raise Stuck('没读清楚空闲行程，没有开局')
            if idle < UNIT:
                self.why = f'空闲行程只剩 {idle}'
                return False
        page = game.look()
        self.detect_deck(page)
        if page.has('^继续游戏$', GO):
            game.ctx.note('接着打上次没打完的一局')
        elif self.mode == 'advance':
            if not self.next_level():
                return False
        else:
            current = difficulty(page)
            if self.level is None:
                if current is not None:
                    self.level = current
            elif current != self.level:
                game.hit(lambda p: (106, level_y(self.level - 1)))
                if not game.wait(lambda p: difficulty(p) == self.level, 3.):
                    game.ctx.note(f'没能切回难度 {self.level}')
        self.seat.match = Match(table=Table(deck_key=self.deck_key))
        game.press_word(go, GO, lambda p: pages.recognize(p) != 'vine_levels', '开始竞秘', seconds=12.)
        return True

    def detect_deck(self, page: Page) -> None:
        """从关卡页或选对手页识别专属牌堆（如 03 劳伦无人物牌、06 库拉蒂月羽双花色）。"""
        who = rival(page, (210, 470, 336, 615)) or rival(page, (72, 178, 190, 296))
        text = ''.join(w.text for w in page.words)
        profile = deck_profile(who, text)
        if profile.key != self.deck_key:
            self.deck_key = profile.key
            if profile.key != 'standard':
                self.game.ctx.note(f'识别到对手专属牌堆：{profile.key}')

    def next_level(self) -> bool:
        """选第一个还没打过的难度。八个都打过了，就换下一名对手。"""
        game = self.game
        done = twice(game, lambda page: passed(page) if difficulty(page) is not None else None, 4.)
        if done is None:
            done = passed(game.look())
        if done >= LEVELS:
            who = game.wait(lambda page: rival(page, (210, 470, 336, 615)), 3.)
            game.until(lambda page: game.click((1230, 40), page), lambda page: pages.recognize(page) == 'vine_rival', '回到选对手')
            if not who:
                raise Stuck('没认清现在是第几名对手')
            return self.next_rival(who)
        game.hit(lambda page: (106, level_y(done)))
        if not game.wait(lambda page: difficulty(page) == done + 1, 4.):
            self.why = f'难度 {done + 1} 还没解锁'
            return False
        game.ctx.note(f'挑战难度 {done + 1}')
        return True

    def next_rival(self, who: int) -> bool:
        """切换到下一名对手：先找编号，认不出就按 E 切到下一位。"""
        if who >= 4:
            self.why = '四名对手都已经通关'
            return False
        game = self.game
        word = game.wait(lambda page: page.one(f'^0{who + 1}$', (20, 55, 1240, 160)), 1.5)
        if word:
            game.hit(lambda page: (word.x, word.y))
        else:
            game.tap('e')
        if not game.wait(lambda page: rival(page, (72, 178, 190, 296)) == who + 1, 5.):
            self.why = f'没有第 {who + 1} 名对手或还没解锁'
        return False                        # 回到主循环，从选对手页接着走

    # ---- 结算 ----
    def settle(self) -> bool:
        """从结算第一页走到能重新挑战。返回赢没赢。"""
        game = self.game
        win, skipped = None, False
        for _ in range(60):
            now, page = game.where()
            try:
                if now == 'vine_done':
                    if win is None:
                        win = page.has('竞秘成功', (560, 100, 720, 165))
                        game.ctx.note('这一局赢了' if win else '这一局输了')
                    if page.has(TAKE, END):
                        if self.claiming and not self.why and self.claim():
                            return win
                        if page.has('^重新挑战$', END):     # 输了的页面上三个按钮都在
                            return win
                        word = page.one('^跳过$', END)
                        if word:
                            game.click(word, page)
                    elif page.has('^重新挑战$', END):
                        return win
                    else:
                        game.click((640, 666), page)
                elif now == 'vine_skip':
                    word = page.one(pages.YES, (480, 420, 930, 540)) or next(iter(page.all(pages.YES, (480, 420, 930, 540))), None)
                    if word:
                        game.click(word, page)
                        skipped = True
                elif now in ('vine_levels', 'vine_rival') and (win is not None or skipped):
                    return bool(win)
                elif now:
                    game.clear(now, page)
            except Old:
                continue
            game.pause_for(.8)
        raise Stuck('没走完红藤的结算')

    def claim(self) -> bool:
        """只在份数、花费、银币都对得上时领，只点一次。行程不够就不领，返回 False。"""
        game = self.game
        bill = game.wait(read_bill, 5.)
        idle = twice(game, balance(300, 'vine_done'))
        if idle is not None and idle < UNIT:
            self.why = f'空闲行程只剩 {idle}，最后一局没有领奖'
            return False
        if bill is None or idle is None:
            raise Stuck('没读清楚要花多少空闲行程，没有领')
        want = min(bill.most, min(idle, self.spare) // UNIT)
        if want < 1:
            self.why = '空闲行程花到上限了'
            return False
        for _ in range(bill.most + 5):
            if bill.shares == want:
                break
            game.hit(lambda page, more=bill.shares < want: MORE if more else FEWER)
            game.pause_for(.25)
            bill = game.wait(read_bill, 2.) or bill
        if game.wait(read_bill, 2.) != Bill(want, bill.most):
            raise Stuck('领奖的份数没有调好，没有领')
        game.ctx.note(f'领取 {want} 份红藤奖励，花 {want * UNIT} 空闲行程（现有 {idle}）')
        game.promise('leisure', want * UNIT)
        if not game.hit(lambda page: page.one(TAKE, END) if read_bill(page) == Bill(want, bill.most) else None):
            game.pending.pop('leisure', None)
            raise Stuck('没点到「领取奖励」')
        for _ in range(20):
            now, page = game.where()
            if now in ('vine_levels', 'vine_rival') or now == 'vine_done' and not page.has(TAKE, END):
                after = balance(300, now)(page) if now in ('vine_levels', 'vine_done') else None
                expected = idle - want * UNIT
                if after is not None and after != expected:
                    game.ctx.note(f'领奖后空闲行程显示 {after}，预计 {expected}')
                game.paid('leisure')
                left_idle = after if after is not None else expected
                if left_idle < UNIT:
                    self.why = f'空闲行程只剩 {left_idle}'
                return True
            if now == 'gained':
                try:
                    game.clear(now, page)
                except Old:
                    continue
            game.pause_for(.6)
        raise Stuck('点了领取，但没看到结果')

    def after(self, win: bool) -> None:
        """这一局结束以后：再来一局、去下一关，或者离开。"""
        game = self.game
        if win:
            self.won += 1
        else:
            self.lost += 1
            if not self.retry:
                self.why = '输了，没有开「输了重试」'
        game.paid('rounds', 1)
        if pages.recognize(game.look()) != 'vine_done':
            return
        again = not self.enough() and (self.mode in ('repeat', 'continuous') or not win)
        away = lambda page: pages.recognize(page) != 'vine_done'
        if again:
            self.seat.match = Match(table=Table(deck_key=self.deck_key))
            game.press_word('^重新挑战$', END, away, '重新挑战', seconds=12.)
            return

        def leave(page: Page):
            retry = page.one('^重新挑战$', END)
            if retry is None:
                return False
            # 两个按钮时离开在 467，输了以后有三个按钮，离开在最左边
            game.click(page.one('^(退出|离开|返回)$', END) or ((467 if retry.x > 760 else 426), 659), page)
        game.until(leave, away, '离开结算', seconds=12.)

    # ---- 主循环 ----
    def run(self) -> None:
        game, lost, playing = self.game, 0, 0
        now = game.where()[0]
        if now == '':
            # 刚切进来可能正处在出牌/换回合过场动画，稍等 2 秒确认是不是已在牌局里
            now = game.wait_page(VINE_PAGES, 2.) or game.where()[0]
        if now in IN_MATCH:
            game.ctx.note('已在红藤牌局中，立刻接手')
        elif now not in VINE_PAGES:
            visit(game, '红藤秘弈', INSIDE)
        while True:
            now, page = game.where()
            playing = playing + 1 if now == 'vine_play' else 0
            lost = 0 if now else lost + 1
            try:
                if now == 'vine_table':
                    self.seat.turn()
                elif now == 'vine_play':
                    if playing in (20, 35):     # 可能是知情者/印章浮层盖住了出牌按钮，点空白关掉
                        game.click(AWAY, page)
                    elif playing >= 60:
                        raise Stuck('牌桌一直停在出牌中，没有继续')
                elif now == 'vine_shop':
                    self.seat.shop()
                elif now == 'vine_round':
                    game.click((640, 645), page)
                elif now == 'vine_last':    # 只点左边的结算，不点红藤尽头
                    if word := page.one('^结算$', (400, 620, 530, 680)):
                        game.click(word, page)
                elif now == 'vine_hint':
                    if word := page.one('^确定$', (555, 590, 724, 706)):
                        game.click(word, page)
                elif now in ('vine_done', 'vine_skip'):
                    self.after(self.settle())
                elif now == 'vine_rival':
                    if self.enough():
                        break
                    self.detect_deck(page)
                    game.press_word('^挑战$', (1060, 600, 1180, 665), lambda p: pages.recognize(p) == 'vine_levels', '打开关卡')
                elif now == 'vine_levels':
                    if self.enough() or not self.start() and self.enough():
                        break
                elif now == 'vine_quit':    # 接着打，不退出
                    game.click(page.one('^取消$', (460, 405, 590, 450)) or (526, 426), page)
                elif now == 'vine_pause':
                    game.tap('esc')
                elif now == 'world':
                    raise Stuck('不知道为什么回到了大世界')
                elif now:                   # 过场、奖励弹窗
                    if not game.clear(now, page):
                        lost += 1
            except Old:
                continue
            if lost > 40:
                raise Stuck('红藤秘弈里出现了不认识的页面，没有乱点')
            game.pause_for(.5)
        game.home()


LEVELS = 8
GO: Box = (1040, 630, 1260, 690)


def level_y(index: int) -> int:
    return round(120 + 73.5 * index)


def passed(page: Page) -> int:
    """从上往下连着有几个难度打了绿勾。"""
    for i in range(LEVELS):
        y = level_y(i)
        b, g, r = (page.image[y - 13:y + 13, 55:81, c].astype(int) for c in range(3))
        if ((g > r + 20) & (g > b + 30)).mean() < .08:
            return i
    return LEVELS


def difficulty(page: Page) -> int | None:
    """选中的是第几个难度：选中的那一格外面有一圈亮边。"""
    glow = []
    for i in range(LEVELS):
        rows = page.image[[level_y(i) - 29, level_y(i) + 28], 60:160]
        glow.append(float(rows.max(axis=2).mean()))
    order = sorted(range(LEVELS), key=lambda i: -glow[i])
    return order[0] + 1 if glow[order[0]] - glow[order[1]] > 40 else None


def rival(page: Page, box: Box) -> int | None:
    """第几名对手：01～06。"""
    word = page.one('^0[1-6]$', box) or closeup(page, box).one('^0[1-6]$', box)
    return int(word.text) if word else None


def run(game: Game, params) -> str:
    claim = params.get('claim', False)
    rounds = params.get('rounds', 0 if claim else 1)
    job = Vine(game, params.get('mode', 'repeat'), rounds, claim,
               params.get('budget', UNIT), params.get('retry_loss', True))
    if why := job.enough():
        raise Skip(f'今天{why}')
    job.run()
    count, spent = job.won + job.lost, game.spent.get('leisure', 0)
    if not count:
        raise Skip(job.why or '没有开局')
    return f'打了 {count} 局，赢 {job.won} 局' + (f'，花了 {spent} 空闲行程' if spent else '，没有领奖') + (f'；{job.why}' if job.why else '')
