"""希尔伯特旅馆：进大厅、选层级、一间一间打、退房，积分满了领每周报酬。

固定的做法：
- 住宿激励默认不领；开启开关后才消耗精力领取，精力或预算不足自动跳过。
- 打输了在旅馆里点「重新挑战」（不花东西），最多两次；还是不行就停在原处，不结算。
- 一间走不下去：点「保留进度」退出来，再「续订客房」回去重走，每间最多两次。
- 「终止并结算」「退出战斗」永远不点。认不出的页面不乱点。
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from .. import pages
from ..fighting import Fight, Style, in_battle
from ..game import Game, NeedUser, Old, Stuck
from ..hotel import sight
from ..hotel.assist import Assist
from ..hotel.crossing import Crossing
from ..hotel.reach import GiveUp, Lost, Reach
from ..hotel.supply import Supply
from ..hotel.supply import tier as shade
from ..reading import Box, Page, closeup
from ..runner import Skip
from ..walking import prompt
from .rewards import open_roam
from .survey import week_points
from .trials import balance, twice

LEVELS = {'glory': '辉煌岁月层级', 'whisper': '窃语与秘辛层级', 'modern': '摩登时代层级'}
WEEK = 3000
TABS = tuple(range(110, 871, 190))          # 五个难度页签
SLOTS = 332, 640, 948                       # 三张卡
GLOW = 342, 640, 938                        # 礼宾卡名字上方那条光
CARDS_BOX: Box = (205, 255, 1075, 495)
CONFIRM = 1139, 662
FORBIDDEN = '精力|体力|充值|退房|结算|购买|刷新|兑换|放弃|领取|登记入住|续订|扣除|失去|代价|生命|交易|消耗|花费|支付|券'
SAFE_OPTION = '继续|确认|确定|离开|拒绝|收下|免费|挂断|结束通话'
# 随机事件里不花东西的那一项：整组选项都对得上才选，后面是第几项
FREE = {('食肉者狂欢', '减脂沙拉'): 0, ('华贵行李箱', '破旧行李箱'): 0, ('无能为力', '建议住下'): 1,
        ('参与竞答', '反向竞答'): 1, ('低风险的债券', '中风险的指数', '高风险的期货'): 0}
OPTIONS: Box = (768, 158, 1242, 576)        # 随机事件右边的选项
INCENTIVE_CLOSE = 966, 193                  # 住宿激励弹窗右上角 ×
INCENTIVE_BUTTONS: Box = (520, 440, 1040, 580)
IN_ROOM = {'hotel_room', 'hotel_pick', 'hotel_card', 'hotel_shop', 'hotel_pause', 'hotel_lost', 'hotel_event', 'hotel_done', 'hotel_incentive', 'battle'}
OVER = IN_ROOM - {'battle', 'hotel_pause'} | {'gained'}
RETRIES, PER_ROOM, PER_STAY = 2, 2, 6


def incentive_offers(page: Page) -> dict[int, tuple[int, int]]:
    """住宿激励弹窗底部的领取按钮：{60: 单倍位置, 120: 双倍位置}。"""
    if pages.recognize(page) != 'hotel_incentive':
        return {}
    found: dict[int, tuple[int, int]] = {}
    for fee, label in ((60, '单倍领取'), (120, '双倍领取')):
        btn = page.one(label, INCENTIVE_BUTTONS)
        if not btn:
            continue
        near: Box = (max(0, btn.x - 110), max(0, btn.y - 60), min(1280, btn.x + 110), min(720, btn.y + 60))
        nums = [int(m) for w in page.all(r'\d+', near) for m in re.findall(r'\d+', w.text)]
        if not nums or fee in nums:
            found[fee] = (btn.x, btn.y)
    return found


# ---- 选卡 ----
def rank_cards(page: Page) -> int:
    """选第几张（1～3）：先看品质，再看等级，再看写的是不是给主控的增益。"""
    hsv = cv2.cvtColor(page.image, cv2.COLOR_BGR2HSV)
    words = closeup(page, CARDS_BOX, 1.75).words
    best, gifts = [], page.has('礼宾卡', pages.HEAD)
    for slot, x in enumerate(SLOTS, 1):
        part = hsv[158:490, x - 83:x + 83].reshape(-1, 3)
        hue = part[(part[:, 1] > 90) & (part[:, 2] > 110)][:, 0]
        count = {t: int(((hue >= lo) & (hue < hi)).sum()) for t, lo, hi in ((4, 10, 35), (3, 122, 165), (2, 90, 122))}
        tier = max(count, key=count.get)
        tier = tier if count[tier] >= .015 * len(part) else 1
        if gifts:                           # 礼宾卡看名字上方那条光：没选中的紫卡，整张里紫色太少
            band = hsv[235:275, GLOW[slot - 1] - 80:GLOW[slot - 1] + 80].reshape(-1, 3)
            glow = band[(band[:, 1] > 60) & (band[:, 2] > 40)]
            tier = shade(float(np.median(glow[:, 0]))) if len(glow) > 30 else 1
        mine = ''.join(w.text for w in words if abs(w.x - x) < 120)
        level = max((int(n) for n in re.findall(r'[Ll][Vv]\.?([1-3])', mine)), default=0)
        tag = 4 if '主控' in mine and '增益' in mine else 3 if '主控' in mine else 2 if '增益' in mine else 0
        best.append((tier, level, tag, -slot))
    return -max(best)[3]


def confirm_lit(page: Page) -> bool:
    return bool(page.image[648:677, 1088:1190].max(axis=2).mean() > 120)


def difficulty_on(page: Page) -> int:
    """选中的是第几档难度，看不出是 0。只看页签底下的亮光：罗马数字 II 和 III 常读错。"""
    glow = [float(page.image[670:679, x - 8:x + 12].mean()) for x in TABS]
    first, second = sorted(glow, reverse=True)[:2]
    return glow.index(first) + 1 if first > second + 15 else 0


class Stay:
    """一局。"""

    def __init__(self, game: Game, params):
        self.game = game
        self.level, self.difficulty = LEVELS[params.get('level', 'glory')], params.get('difficulty', 0)
        self.heal, self.buy = params.get('heal', True), params.get('shop', True)
        self.minutes = params.get('minutes', 60)
        self.incentive = bool(params.get('incentive', False))
        self.incentive_double = bool(params.get('incentive_double', False))
        self.incentive_budget = int(params.get('incentive_budget', 60))
        self.crossing = Crossing(game)
        self.reach = Reach(game, self.crossing)
        self.assist = Assist(game) if params.get('assist', True) else None
        self.style = Style(guard=params.get('guard', True), dodge=params.get('dodge', True))
        self.shopped: set[int] = set()
        self.incentive_done: set[int] = set()
        self.incentive_spent = 0
        self.incentive_exhausted = False
        self.redone: dict[int, int] = {}    # 每间保留进度重来过几次
        self.lost = self.blind = self.starts = 0
        self.here = self.total = 0
        self.event = False                  # 刚打开随机事件
        self.said: list[str] = []           # 随机事件里连着点过几次的同一句话

    # ---- 进去 ----
    def enter(self) -> None:
        """从大世界走进旅馆大厅。"""
        game = self.game
        now = game.where()[0]
        if now in ('hotel_hall', 'hotel_tier'):
            return
        if not prompt(game.look(), '希尔伯特旅馆'):
            look_hotel_page(game)
            game.until(lambda page: game.click(page.one('^希尔伯特旅馆$', (207, 419, 536, 497)) or (384, 460), page)
                       if page.has('每周?(积分|报酬)', pages.BODY) or page.has('^希尔伯特旅馆$', (207, 419, 536, 497)) else False,
                       lambda page: pages.recognize(page) not in ('todo', 'roam', 'trials'), '点旅馆入口', seconds=6.)
            if not game.wait(lambda page: prompt(page, '希尔伯特旅馆'), 60.):
                raise Stuck('传送以后没看到「F 希尔伯特旅馆」')
        game.until(lambda page: game.tap('f'), lambda page: pages.recognize(page) in ('hotel_hall', 'hotel_week'), '走进旅馆大厅', seconds=12.)

    def check_in(self, resume: bool = False) -> None:
        """在大厅选层级、难度，登记入住；有保留的进度就续订。resume：只许续订，免得把打了一半的那局丢掉。"""
        game = self.game
        now = pages.recognize(game.look())
        if now in IN_ROOM and now != 'hotel_done':
            return
        if now == 'hotel_hall':
            base = self.level.removesuffix('层级')
            game.press_word(f'{base}(层级)?', (682, 497, 1275, 690),
                            lambda p: pages.recognize(p) in ('hotel_tier', 'hotel_week') or pages.recognize(p) in IN_ROOM,
                            f'选「{self.level}」', seconds=8.)
            if pages.recognize(game.look()) in IN_ROOM:
                return
        close_week(game)                    # 跨周以后第一次进来会盖住层级页
        if pages.recognize(game.look()) in IN_ROOM:
            return
        button: Box = (750, 610, 1240, 690)

        def see():
            return game.wait(lambda p: p.one('^(登记入住|续订客房|配置阵容)$', button)
                             or ('in_room' if pages.recognize(p) in IN_ROOM else None), 5.)
        word = see()
        if word == 'in_room':
            return
        if not word:
            close_week(game)
            word = see()
            if word == 'in_room':
                return
        if not word:
            raise Stuck('没看到登记入住')
        if resume and word.text != '续订客房':
            raise Stuck('没看到「续订客房」，没有重新登记，请看一下打了一半的那局还在不在')
        if word.text == '登记入住' and self.difficulty:
            self.pick_difficulty()
        if word.text == '配置阵容':
            raise Stuck('旅馆的队伍是空的，请先在游戏里配好')
        if pages.recognize(game.look()) in IN_ROOM:
            return
        game.ctx.note('续订上次没打完的客房' if word.text == '续订客房' else f'登记入住 · {self.level}')
        game.press_word(f'^{word.text}$', button, lambda p: pages.recognize(p) != 'hotel_tier', word.text, seconds=4.)
        if not game.wait(lambda p: pages.recognize(p) not in ('hotel_tier', 'loading', ''), 90.):
            raise Stuck(f'点了{word.text}，没有进入客房')

    def pick_difficulty(self) -> None:
        game, want = self.game, self.difficulty
        if game.wait(difficulty_on, 2.) == want:
            return
        game.hit(lambda page: (TABS[want - 1], 654) if pages.recognize(page) == 'hotel_tier' else None)
        if not game.wait(lambda page: difficulty_on(page) == want, 4.):
            raise Stuck(f'难度 {want} 没有选上，可能还没解锁，没有入住')

    # ---- 每种画面怎么办 ----
    def fight(self, wait: float = 25.) -> None:
        self.event = False
        game = self.game
        won = Fight(game, self.style).run(lambda page: pages.recognize(page) in OVER and sight.task(page) != 'fight', 420., wait, self.assist)
        game.ctx.note('这一场打完了' if won else '这一场打输了')

    def pick(self) -> None:
        """三选一或重塑：等「确认」出现再选，亮起「确认」再按 F。"""
        self.event = False
        game = self.game
        last: list = [None]

        def settled(p: Page):
            """「确认」比卡片先出来：三张都读得到字、连着两眼选的是同一张，才算停稳。"""
            if pages.recognize(p) != 'hotel_pick':
                return p
            if not p.has('确认', (1050, 620, 1240, 700)):
                return None
            if p.has('重塑|熔铸', pages.HEAD):
                return p
            now = rank_cards(p) if all(p.has('[\u4e00-\u9fff]{2}', (x - 110, 235, x + 110, 495)) for x in SLOTS) else None
            before, last[0] = last[0], now
            return p if now and now == before else None
        page = game.wait(settled, 6.) or game.look()
        if pages.recognize(page) != 'hotel_pick':
            return
        recast = page.has('重塑|熔铸', pages.HEAD)
        slot = 1 if recast else last[0] or rank_cards(page)
        for attempt in range(4):
            if not recast and attempt < 2:
                game.tap(str(slot))
            elif recast:
                def card_spot(p: Page):
                    if pages.recognize(p) != 'hotel_pick':
                        return None
                    words = p.all('[\u4e00-\u9fff]{2}|[Ll][Vv]', (205, 160, 1075, 520))
                    return (words[0].x, words[0].y) if words else (640, 320)
                game.hit(card_spot)
            else:
                game.hit(lambda p: (SLOTS[slot - 1], 216) if pages.recognize(p) == 'hotel_pick' else None)
            if game.wait(lambda p: p.has('确认', (1050, 620, 1240, 700)) and confirm_lit(p), 1.5):
                break
        else:
            raise Lost('选卡以后「确认」没有亮')
        game.ctx.note(f'选第 {slot} 张卡')
        key = [w.text for w in page.words]

        def changed(p: Page) -> bool:
            return pages.recognize(p) != 'hotel_pick' or not confirm_lit(p) and [w.text for w in p.words] != key
        game.until(lambda p: game.tap('f'), changed, '确认选卡', seconds=8.)

    def answer(self, page: Page) -> None:
        """随机事件：只点明确安全免费的选项；有选项但不安全/不确定时交给用户，不盲点。"""
        game = self.game
        # 将右侧选项区按行合并，同时检查同行及紧邻区域是否含禁止词或数字花费
        rows: list[list] = []
        for w in sorted((w for w in page.words if w.inside(OPTIONS)), key=lambda w: w.y):
            if rows and abs(w.y - rows[-1][0].y) <= 24:
                rows[-1].append(w)
            else:
                rows.append([w])
        choice_rows = [sorted(r, key=lambda w: w.x) for r in rows if re.search('[\u4e00-\u9fff]{2,}', ''.join(w.text for w in r))]

        def row_safe(y: int, text: str) -> bool:
            near = ''.join(w.text for w in page.words if 680 <= w.x <= 1280 and abs(w.y - y) <= 24)
            combined = text + near
            return not re.search(FORBIDDEN, combined) and not re.search(r'\d', combined)

        texts = tuple(''.join(re.findall('[\u4e00-\u9fff]', ''.join(w.text for w in row))) for row in choice_rows)
        if texts in FREE:
            game.click(choice_rows[FREE[texts]][0], page)
            return
        if choice_rows:
            for row in choice_rows:
                text = ''.join(w.text for w in row)
                if re.search(SAFE_OPTION, text) and row_safe(row[0].y, text):
                    game.click(row[0], page)
                    return
            raise Lost('随机事件需要手动选择')

        go = page.one(f'^({SAFE_OPTION})$', (400, 330, 1280, 710))
        if go and row_safe(go.y, go.text):
            game.click(go, page)
            return
        if page.has('[\u4e00-\u9fff]{2}', (200, 520, 1080, 700)) and not page.has(FORBIDDEN, (330, 155, 1260, 690)):
            said = ''.join(w.text for w in page.words if w.inside((200, 520, 1080, 700)))
            self.said = [*self.said, said] if said in self.said else [said]
            if len(self.said) > 3:
                raise Lost('随机事件的对白点不动')
            game.click((640, 626), page)
            return
        raise Lost('随机事件需要手动选择')

    def again(self) -> None:
        """打输了，不花东西地重来。"""
        self.lost += 1
        if self.lost > RETRIES:
            raise Stuck(f'重新挑战过 {RETRIES} 次还是没赢，停在原处，没有结算')
        self.game.ctx.note(f'重新挑战，第 {self.lost} 次')
        self.game.press_word('^重新挑战$', (690, 600, 960, 710), lambda p: pages.recognize(p) != 'hotel_lost', '重新挑战', seconds=20.)

    def redo(self, why: str) -> None:
        """这一间走不下去：保留进度退出去，再续订回来。"""
        game, here = self.game, self.here
        self.event = False
        self.crossing.hooked.discard(here)
        self.redone[here] = self.redone.get(here, 0) + 1
        if self.redone[here] > PER_ROOM or sum(self.redone.values()) > PER_STAY:
            raise Stuck(f'第 {here} 间{why}，重来过也不行，停在原处')
        game.ctx.note(f'第 {here} 间{why}，保留进度退出去再回来')
        game.until(lambda page: game.tap('esc'), lambda page: pages.recognize(page) == 'hotel_pause', '打开旅馆的暂停菜单')
        game.press_word('^保留进度$', pages.KEEP, lambda p: pages.recognize(p) in ('hotel_tier', 'hotel_hall', 'hotel_week'),
                        '保留进度', tries=2, seconds=60.)
        close_week(game)
        self.check_in(resume=True)

    def room(self, page: Page) -> None:
        """在客房里：看任务要做什么。"""
        game = self.game
        spot, what = sight.floor(page), sight.task(page)
        if spot:
            if spot[0] != self.here:
                game.ctx.note(f'第 {spot[0]}/{spot[1]} 间')
                self.lost = 0
            self.here, self.total = spot
        known = spot or (self.here, self.total) if self.here and self.total else None
        if what == 'fight' or in_battle(page):
            self.fight()
        elif what == 'start':
            if self.visit('开(启|始)战斗', '战斗|战斗.{1,3}|(精英|首领|普通|困难)战斗|开启战斗', red=True):
                if game.wait(lambda p: in_battle(p) or sight.task(p) != 'start', 10.):
                    self.starts = 0
                    self.fight()
                else:                       # 这一下没按上，再走过去按
                    self.starts += 1
                    if self.starts > 2:
                        self.starts = 0
                        self.redo('按了开启战斗，没有开打')
        elif what == 'event':
            if self.visit('开启事件', '随机事件|开启事件'):
                self.event = True
        elif self.here and (what == 'supply' or what == 'door' and self.here in (4, 10)) and self.here not in self.shopped:
            self.shopped.add(self.here)
            Supply(game, self.reach).run(self.heal, self.buy)
        elif what in ('door', 'supply') and known:
            if self.maybe_claim_incentive(page):
                self.blind = 0
                return
            self.event = False
            if not self.crossing.go(*known, lambda p: pages.recognize(p) not in ('hotel_room', '')):
                self.redo(self.crossing.why)
        elif what == 'leave':
            if self.maybe_claim_incentive(page):
                self.blind = 0
                return
            rows_now = [t for t, _ in sight.rows(page)]
            if '住宿激励' in rows_now and '退房离店' not in rows_now:
                game.ctx.note('避开住宿激励宝箱，调整位置前往退房离店')
                game.tap('s', .25)
                game.tap('a', .2)
                game.pause_for(.2)
            if self.visit('退房离店', '退房.{0,3}|.{0,2}房离店'):
                game.pause_for(2.)
        else:                               # 任务被灯或标记盖住了，换个角度看
            self.blind += 1
            if self.blind % 5 == 0:
                self.crossing.turn(30)
            if self.blind > 60:
                raise Lost('看不清要做什么')
            game.pause_for(.4)
            return
        self.blind = 0

    def close_incentive(self) -> None:
        """点右上角 × 安全关闭住宿激励弹窗，不消耗精力。"""
        game = self.game
        if pages.recognize(game.look()) != 'hotel_incentive':
            return
        game.until(
            lambda p: game.click(INCENTIVE_CLOSE, p) if pages.recognize(p) == 'hotel_incentive' else False,
            lambda p: pages.recognize(p) != 'hotel_incentive',
            '关闭住宿激励弹窗', seconds=6.,
        )

    def claim_incentive(self) -> None:
        """在住宿激励弹窗里核对余额和预算，够就领，不够就点 × 安全退出。"""
        game = self.game
        if (not self.incentive or self.incentive_exhausted
                or self.here in self.incentive_done
                or self.incentive_spent + 60 > self.incentive_budget):
            self.close_incentive()
            return
        energy = twice(game, balance(240, 'hotel_incentive'))
        if energy is None:
            game.ctx.note('住宿激励页没读到精力余额，安全关闭跳过')
            self.incentive_done.add(self.here)
            self.close_incentive()
            return
        budget_left = self.incentive_budget - self.incentive_spent
        avail = min(budget_left, energy)
        offers = game.wait(incentive_offers, 3.) or {}
        if avail >= 120 and self.incentive_double and 120 in offers:
            fee = 120
        elif avail >= 60 and 60 in offers:
            fee = 60
        else:
            fee = 0
        if not fee:
            self.incentive_done.add(self.here)
            if avail < 60:
                self.incentive_exhausted = True
                game.ctx.note(f'精力 {energy}、本局剩余预算 {budget_left}，不够领住宿激励，安全关闭跳过')
            else:
                game.ctx.note('住宿激励页没找到可用的领取按钮，安全关闭跳过')
            self.close_incentive()
            return
        label = '双倍领取' if fee == 120 else '单倍领取'
        game.ctx.note(f'领取住宿激励（{label}，花 {fee} 精力，现有 {energy}）')
        game.promise('energy', fee)
        if not game.hit(lambda p: incentive_offers(p).get(fee)):
            game.pending.pop('energy', None)
            self.incentive_done.add(self.here)
            self.close_incentive()
            return
        self.incentive_spent += fee
        self.incentive_done.add(self.here)
        if self.incentive_spent + 60 > self.incentive_budget or energy - fee < 60:
            self.incentive_exhausted = True
        landed = game.wait_page(('gained', 'hotel_room'), 15.)
        if not landed:
            raise Stuck('点了住宿激励领取，但没看到结果')
        if landed == 'gained':
            for _ in range(4):
                now, page = game.where()
                if now != 'gained':
                    break
                try:
                    word = page.one('点击(空白|任意)', (440, 520, 840, 712))
                    game.click(word or (640, 593), page)
                except Old:
                    continue
                game.pause_for(.5)
        game.paid('energy')

    def maybe_claim_incentive(self, page: Page) -> bool:
        """本层有住宿激励且开关开启、未处理、预算够时，走过去打开并领取。"""
        if not (self.incentive and not self.incentive_exhausted and self.here
                and self.here not in self.incentive_done
                and self.incentive_spent + 60 <= self.incentive_budget
                and sight.has_incentive(page)):
            return False
        game = self.game
        try:
            self.reach.to('住宿激励', '住宿激励', seconds=45.)
            self.reach.press('住宿激励')
        except GiveUp as why:
            game.ctx.note(f'第 {self.here} 间住宿激励没走到（{why}），跳过继续')
            self.incentive_done.add(self.here)
            return False
        if game.wait_page('hotel_incentive', 6.) == 'hotel_incentive':
            self.claim_incentive()
            return True
        game.ctx.note(f'第 {self.here} 间按了住宿激励但没弹出领奖页，跳过继续')
        self.incentive_done.add(self.here)
        return False

    def visit(self, action: str, names: str, red: bool = False) -> bool:
        try:
            self.reach.to(action, names, red)
            self.reach.press(action)
            return True
        except GiveUp as why:
            if pages.recognize(self.game.look()) in ('hotel_room', ''):
                self.redo(str(why))
            return False

    # ---- 一局 ----
    def play(self) -> None:
        """打到退房。中途做不下去就停在原处。"""
        game, unknown, pause_since = self.game, 0, None
        end = game.clock() + self.minutes * 60
        while True:
            if game.clock() > end:
                raise Stuck(f'打了 {self.minutes} 分钟还没退房，停在原处')
            now, page = game.where()
            if now != 'hotel_pause':
                pause_since = None
            handled = True
            try:
                if now == 'hotel_done':
                    game.press_word('^退出$', (430, 620, 640, 700), lambda p: pages.recognize(p) not in ('hotel_done', ''), '退房', seconds=30.)
                    return
                if now == 'hotel_room':
                    self.room(page)
                elif now == 'battle':
                    self.fight()
                elif now == 'hotel_pick':
                    self.pick()
                elif now == 'hotel_incentive':
                    if (not self.incentive or self.incentive_exhausted
                            or self.here in self.incentive_done
                            or self.incentive_spent + 60 > self.incentive_budget):
                        self.close_incentive()
                    else:
                        self.claim_incentive()
                elif now in ('hotel_card', 'gained'):
                    word = page.one('点击(空白|任意)', (440, 520, 840, 712))
                    game.click(word or (640, 593), page)
                elif now == 'hotel_shop':
                    game.tap('esc')
                elif now == 'hotel_pause':
                    if pause_since is None:
                        pause_since = game.clock()
                        game.ctx.note('旅馆暂停中，等待 8 秒后继续')
                    if game.clock() - pause_since >= 8.:
                        game.press_word('^继续$', (60, 510, 200, 565), lambda p: pages.recognize(p) != 'hotel_pause', '继续')
                        pause_since = None
                elif now == 'hotel_lost':
                    self.again()
                elif now == 'hotel_week':
                    close_week(game)
                elif now in pages.INTRUDERS:
                    handled = game.brush(page)
                elif now == 'card_claim':
                    handled = game.clear(now, page)
                elif now == 'hotel_event' or not now and self.event and unknown > 3:
                    self.answer(page)
                elif now in ('hotel_tier', 'hotel_hall'):
                    self.check_in(resume=True)
                elif now == 'world':
                    raise Stuck('还没退房就回到了大世界')
                elif now == 'loading':
                    pass
                else:
                    handled = False
                unknown = 0 if handled else unknown + 1
                if unknown > 120:
                    raise Lost('出现了不认识的页面')
            except Old:
                continue
            except Lost as why:
                if not self.here or in_battle(game.look()):
                    raise
                self.redo(str(why))
                unknown = self.blind = 0
            game.pause_for(.5)


# ---- 每周报酬 ----
TIERS_X, TIERS_Y = (392, 491, 591, 691, 790, 890), 335


def ticked(page: Page, x: int) -> bool:
    """打着绿勾，就是领过了。"""
    h, s, v = cv2.split(cv2.cvtColor(page.image[TIERS_Y - 22:TIERS_Y + 22, x - 26:x + 26], cv2.COLOR_BGR2HSV))
    return int(((h > 30) & (h < 62) & (s > 120) & (v > 120)).sum()) >= 60


def close_week(game: Game) -> None:
    """跨周以后回到层级页时，会自己弹出每周报酬，点空白处关掉。"""
    if game.where()[0] == 'hotel_week':
        game.until(lambda page: game.click((640, 577), page), lambda page: pages.recognize(page) != 'hotel_week', '关掉每周报酬')


def claim_week(game: Game) -> tuple[bool, bool]:
    """人在大厅。点第一档，够分的会一起领掉。返回（这次领到了没有，六档是不是都打勾了）。"""
    game.until(lambda page: game.click((84, 209), page), lambda page: pages.recognize(page) == 'hotel_week', '打开每周报酬')
    game.pause_for(.6)
    got = False
    for x in TIERS_X:
        page = game.look()
        if pages.recognize(page) != 'hotel_week':
            break
        if ticked(page, x):
            continue
        game.hit(lambda page: (x, TIERS_Y) if pages.recognize(page) == 'hotel_week' else None)
        if not game.wait(lambda page: page.has('已获得|获得奖励', (500, 100, 780, 220)) or pages.recognize(page) == 'gained', 5.):
            break
        got = True
        game.until(lambda page: game.click((640, 664), page), lambda page: pages.recognize(page) in ('hotel_week', 'hotel_hall'), '关掉获得提示')
        if pages.recognize(game.look()) != 'hotel_week':
            break
    done = bool(game.wait(lambda page: pages.recognize(page) == 'hotel_week' and all(ticked(page, x) for x in TIERS_X), 2.))
    close_week(game)
    return got, done


def look_hotel_page(game: Game) -> None:
    if game.where()[0] not in ('todo', 'roam', 'trials'):
        open_roam(game)
    game.press_word('希尔伯特旅馆', (540, 125, 740, 190), lambda page: page.has('每周?(积分|报酬)', pages.BODY), '切到「希尔伯特旅馆」')


def points(game: Game) -> int:
    for _ in range(2):
        look_hotel_page(game)
        got = twice(game, week_points)
        if got is not None:
            return got
    raise Stuck('没读到旅馆的每周积分，没有开局')


def out(game: Game) -> None:
    """从大厅、层级页回到大世界。"""
    for _ in range(12):
        now = game.where()[0]
        if now == 'world':
            return
        if now == 'hotel_week':
            close_week(game)
        elif now in ('hotel_hall', 'hotel_tier'):
            game.hit(lambda page: (1236, 41) if pages.recognize(page) in ('hotel_hall', 'hotel_tier') else None)
        game.pause_for(1.5)
    game.home()


def run(game: Game, params) -> str:
    # 今天中途停过的，已经打完的局数也算
    most, played = params.get('runs', 3) - game.earlier.get('runs', 0), 0
    anyway = params.get('anyway', False)    # 实机验证用：积分满了也打一局，不去领报酬
    if anyway:
        most = 1
    inside = game.where()[0] in IN_ROOM
    if inside and most <= 0:
        most = 1
    score = None
    while played < most:
        if not inside:
            score = points(game)
            game.facts['hotel_points'] = score
            if score >= WEEK and not anyway:
                break
            game.ctx.note(f'本周旅馆积分 {score}/{WEEK}，打第 {played + 1} 局')
        stay = Stay(game, params)
        if not inside:
            stay.enter()
            close_week(game)
            stay.check_in()
        stay.play()
        inside, played = False, played + 1
        game.paid('runs', 1)
        out(game)
    if score is None or played:
        score = points(game)
        game.facts['hotel_points'] = score
    text = f'旅馆打完 {played} 局，每周积分 {score}/{WEEK}' if played else f'每周积分已满（{score}/{WEEK}）'
    if score >= WEEK and params.get('claim', True) and not anyway:
        got = done = False
        try:
            Stay(game, params).enter()
            got, done = claim_week(game)
            out(game)
        except NeedUser:
            raise
        except Stuck as error:              # 领不成不算这几局没打完
            game.ctx.note(f'每周报酬没领成：{error}')
        if done:
            game.facts['hotel_claimed'] = True
        text += '，每周报酬没领到，请手动领' if not done else '，每周报酬已领' if got else '，每周报酬之前领过了'
        if done and not got and not played:
            game.home()
            raise Skip(text)
    game.home()
    return text
