"""清体力：先打周本，再用剩下的体力刷默认副本。

从传送到领奖的顺序参考 YXHXianYu/MaaSP 的 agent/stamina/（MIT，Copyright (c) 2024 MaaXYZ）。
只花自然恢复的体力。补充体力的页面在 game.MONEY 里拦住，点不下去。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np

from .. import pages
from ..fighting import Fight, Style
from ..game import Game, NeedUser, Old, Stuck
from ..reading import Box, Page
from ..runner import Skip
from ..walking import find_picture, prompt, reward_mark, walk_to
from .trials import GROUPS, alike, balance, open_card, twice, weekly_left

ENERGY: Box = (960, 10, 1280, 66)
TIERS: Box = (10, 60, 240, 420)             # 详情页左边的六个难度，每格高 54
STEP = 54
WEEKLY = 3                              # 周本每周最多领几次
NUMBERS = '一二三四五六'
ENTER: Box = (960, 630, 1280, 700)
PANEL: Box = (720, 560, 1280, 710)          # 地图右下角的「快速移动」
FIGHT: Box = (1040, 625, 1270, 695)         # 编队页的「开始战斗」
CLAIM: Box = (640, 470, 880, 545)
RESULT: Box = (300, 580, 980, 710)


class Week(Protocol):
    """周本这周领过几次的记录。真正用的是 dragon.stamina.WeeklyCount。"""
    def done(self) -> int: ...
    def add(self, claims: int) -> int: ...
    def set_left(self, left: int) -> int: ...
    def today(self) -> int: ...             # 1 是周一
    def week(self) -> str: ...


@dataclass(frozen=True)
class Plan:
    group: str
    name: str
    tier: int = 0                           # 0 是沿用游戏里选着的
    double: bool = True
    reserve: int = 0
    most: int | None = None                 # 最多打几次

    @property
    def unit(self) -> int:
        return 60 if self.group == '重案回顾' else 30


def group_of(name: str) -> str:
    for group, names in GROUPS.items():
        if name in names:
            return group
    raise Stuck(f'不认识副本「{name}」')


def tier_spot(page: Page, tier: int) -> tuple[int, int] | None:
    """难度 tier 那一格在哪。花体字常认错，所以认出任何一格就能推算出其他格。"""
    guesses = []
    for word in page.all(f'[{NUMBERS}]阶$', TIERS):
        guesses.append(word.y + STEP * (tier - 1 - NUMBERS.index(word.text[-2])))
    if not guesses:
        return None
    guesses.sort()
    y = guesses[len(guesses) // 2]
    if sum(abs(g - y) <= 12 for g in guesses) * 2 <= len(guesses) or not 60 <= y <= 420:
        return None
    return 115, y


OFFERS_BOX: Box = (380, 280, 900, 480)
PIN_BUTTONS: Box = (380, 340, 960, 640)


def costs(page: Page) -> dict[int, tuple[int, int]]:
    """领奖窗口里能选的份数：{30: 位置, 60: 位置}。兼容文字拆成多段的情况。"""
    found: dict[int, tuple[int, int]] = {}
    words = page.all('.', OFFERS_BOX)
    for word in words:
        if re.search(r'消耗.*?\d+.*奖励', word.text) and (m := re.search(r'消耗\D*(\d+)', word.text)):
            val = int(m[1])
            if val in (30, 60):
                found[val] = word.x, word.y
    anchors = [w for w in words if re.search('消耗|奖励', w.text)]
    for word in words:
        m = re.search(r'^[xX×]?(\d{2})$', word.text) or re.search(r'消耗\D*(\d{2})\b', word.text)
        if not m:
            continue
        val = int(m[1])
        if val not in (30, 60) or val in found:
            continue
        if any(abs(a.y - word.y) <= 22 for a in anchors):
            found[val] = word.x, word.y
    return found


def _option_selected(page: Page, offers: dict[int, tuple[int, int]], price: int) -> bool | None:
    """对比两个倍率行的勾选区亮度，判断 price 这一行是不是已经选中；无画面内容时返回 None。"""
    if price not in offers or len(offers) < 2:
        return True
    h, w = page.image.shape[:2]
    scores: dict[int, float] = {}
    for val, (x, y) in offers.items():
        patch = page.image[max(0, y - 14):min(h, y + 14), max(0, x - 140):max(1, x - 45)]
        if patch.size == 0:
            return None
        val_ch = patch.max(axis=2)
        if int(val_ch.max()) - int(val_ch.min()) < 12:
            return None
        scores[val] = float(val_ch.mean())
    other = max(v for k, v in scores.items() if k != price)
    return scores[price] >= other - 4.


def _weekly_beacon(page: Page) -> tuple[int, int] | None:
    """周本打完后若模板没认出白色菱形，在场地上半部中央找纯白发光信标。"""
    roi = page.image[80:440, 220:1060]
    if roi.size == 0:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 2] >= 240) & (hsv[:, :, 1] <= 35)).astype(np.uint8)
    count, _, stats, centroids = cv2.connectedComponentsWithStats(mask)
    best: tuple[float, int, int] | None = None
    for idx in range(1, count):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        bw, bh = int(stats[idx, cv2.CC_STAT_WIDTH]), int(stats[idx, cv2.CC_STAT_HEIGHT])
        if not (20 <= area <= 6000) or bw > bh * 6 or bh > bw * 6:
            continue
        cx, cy = round(float(centroids[idx][0])) + 220, round(float(centroids[idx][1])) + 80
        dist = abs(cx - 640) + abs(cy - 240) * 1.2
        score = area - dist * 0.4
        if best is None or score > best[0]:
            best = (score, cx, cy)
    return (best[1], best[2]) if best else None


class Training:
    def __init__(self, game: Game, plan: Plan, style: Style = Style()):
        self.game, self.plan, self.style = game, plan, style
        self.runs = 0
        self.left_this_week: int | None = None
        self.last_energy: int | None = None

    # ---- 走到入口 ----
    def travel(self) -> str:
        """去副本门口。返回 'trial'（详情页已经打开）或 'claim'（门口有上次没领的奖励）。"""
        game, plan = self.game, self.plan

        def sign(page: Page):
            """入口上方飘着的副本名字。"""
            near = [w for w in page.all('.', (200, 50, 1080, 430))
                    if max(alike(w.text, plan.name), alike(w.text, plan.group)) > .6]
            return (near[0].x, near[0].y) if near else None

        def open_here() -> str:
            def open_trial(page: Page):
                if not prompt(page, '开启历练'):        # 冲过头一步，退一小步再按 F
                    game.tap('s', .15)
                game.tap('f')
            game.until(open_trial, lambda page: pages.recognize(page) == 'trial', '打开历练')
            return 'trial'

        # 已经站在对应副本入口前时，直接按 F 打开，不用再按 F2 传送
        cur = game.look()
        if pages.recognize(cur) == 'world' and prompt(cur, '开启历练') and sign(cur):
            return open_here()

        def opened(page: Page) -> str:
            if pages.recognize(page) == 'trial':
                return 'trial'
            if pages.recognize(page) == 'pin' or page.has('思维图钉'):
                return 'pin'
            if page.has('^快速移动$', PANEL):
                return 'move'
            return 'locked' if page.has('追踪', PANEL) else ''

        for attempt in range(2):
            open_card(game, plan.group, plan.name)
            where = game.wait(opened, 4.)
            if not where and game.look().has('探索度'):       # 地图开了，但右边没展开：点中间的图钉
                game.hit(lambda page: (640, 360))
                where = game.wait(opened, 4.)
            if where == 'trial':
                return where
            pinned = False
            if where == 'pin':
                game.press_word('^(确认|确定|前往|快速移动)$', PIN_BUTTONS,
                                lambda page: pages.recognize(page) != 'pin' and not page.has('思维图钉'), '确认思维图钉')
                pinned = True
                after_pin = game.wait(lambda page: pages.recognize(page) in ('trial', 'world') and pages.recognize(page)
                                      or ('move' if page.has('^快速移动$', PANEL) else ''), 10.)
                if after_pin == 'trial':
                    return 'trial'
                if after_pin == 'move':
                    where = 'move'
                elif after_pin != 'world':
                    if not game.wait_page('world', 60.):
                        raise Stuck('确认思维图钉后没有回到大世界')
            if where == 'move':
                game.press_word('^快速移动$', PANEL, lambda page: not page.has('^快速移动$', PANEL), '快速移动')
                if not game.wait_page('world', 60.):
                    raise Stuck('传送后没有回到大世界')
            elif not pinned:
                game.home()
                raise Stuck(f'「{plan.name}」的传送点还没解锁，请先手动跑到入口一次')
            game.pause_for(1.)

            finder = (lambda page: sign(page) or find_picture(page, 'quest_mark', .72)) if pinned else sign
            got = walk_to(game, finder, lambda page: 'claim' if prompt(page, '领取奖励') else 'open' if prompt(page, '开启历练') else '',
                          steps=20, search=pinned)
            if got:
                if got == 'claim':
                    return got
                return open_here()
            if attempt == 0:
                game.ctx.note(f'没走到「{plan.name}」入口，重新传送一次')
        raise Stuck(f'没能走到「{plan.name}」的入口')

    # ---- 详情页 ----
    def enough(self, energy: int) -> bool:
        return energy - self.plan.reserve >= self.plan.unit

    def enter(self) -> bool:
        """核对副本、难度、体力，进去。体力或次数不够返回 False。"""
        game, plan = self.game, self.plan
        head = game.look().all('.', (60, 20, 330, 62))
        if not any(alike(w.text, plan.name) > .55 for w in head):
            raise Stuck(f'打开的不是「{plan.name}」')
        energy = twice(game, balance(240, 'trial'))
        if energy is None:
            raise Stuck('没读到体力')
        self.settle(energy)
        if plan.group == '重案回顾':
            self.left_this_week = twice(game, weekly_left)
            self.runs_here = 0
            if self.left_this_week is None:
                raise Stuck('没读到周本本周还能领几次')
            if not self.left_this_week:
                return False
        if not self.enough(energy):
            return False
        if plan.tier:
            title = f'{NUMBERS[plan.tier - 1]}阶$'
            shown = lambda page: page.has(title, (940, 55, 1280, 100))
            game.until(lambda page: game.click(spot, page) if (spot := tier_spot(page, plan.tier)) else False, shown,
                       f'选「{NUMBERS[plan.tier - 1]}阶」', seconds=2.)
        cost = game.wait(lambda page: [int(m[1]) for w in page.all(r'消耗\D*\d+', (960, 590, 1280, 645))
                                       if (m := re.search(r'消耗\D*(\d+)', w.text))], 2.) or []
        if cost != [plan.unit]:
            raise Stuck(f'这一局要花的体力和预想的不一样（{cost[0] if cost else "没读到"}）')
        game.press_word('^进入历练$', ENTER, lambda page: pages.recognize(page) != 'trial', '进入历练', seconds=10.)
        self.go()
        return True

    def go(self) -> None:
        """有的副本还要在编队页点「开始战斗」。沿用现在的队伍。"""
        if self.game.wait(lambda page: page.has('^开始战斗$', FIGHT) or pages.recognize(page) in ('battle', 'world', 'loading'), 8.) \
                and self.game.look().has('^开始战斗$', FIGHT):
            self.game.press_word('^开始战斗$', FIGHT, lambda page: not page.has('^开始战斗$', FIGHT), '开始战斗', seconds=10.)

    # ---- 打和领 ----
    def fight(self) -> None:
        if not Fight(self.game, self.style).run():
            raise Stuck(f'「{self.plan.name}」没打过，可以在设置里降低难度')

    def reach_reward(self) -> None:
        game = self.game
        now, page = game.where()
        if now == 'claim_energy':
            return
        if not prompt(page, '领取奖励'):
            is_weekly = self.plan.group == '重案回顾'
            can_reenter = bool(self.plan.group and not is_weekly)
            if can_reenter:
                game.ctx.note('打完了，重新传送到副本入口定位领奖')
                if self.travel() != 'claim':
                    raise Stuck('重新传送到副本入口后没看到领奖点，请手动领一下')
            else:
                finder = (lambda p: reward_mark(p) or _weekly_beacon(p)) if is_weekly else reward_mark
                if not walk_to(game, finder, lambda p: prompt(p, '领取奖励'), steps=60):
                    raise Stuck('打赢了，但没能走到领奖的地方，请手动领一下')
        game.until(lambda page: game.tap('f'), lambda page: pages.recognize(page) == 'claim_energy', '打开领奖')

    unit = 0                                # 领过的这一局，一份是多少

    def claim(self) -> int:
        """领这一局的奖励，返回花了多少体力。"""
        game, plan = self.game, self.plan
        energy = twice(game, balance(240, 'claim_energy'))
        if energy is None:
            raise Stuck('领奖前没读到体力，没有领')
        self.settle(energy)
        have = energy - plan.reserve
        offers = game.wait(costs, 3.) or {}
        if not offers or plan.group and min(offers) != plan.unit:
            raise Stuck(f'领奖窗口里没找到花 {plan.unit} 体力的选项，没有领')
        price = 60 if plan.double and have >= 60 and 60 in offers else min(offers)
        if have < price:
            raise Stuck(f'体力 {energy}，不够领奖，没有领')
        if len(offers) > 1:
            for attempt in range(2):
                if not game.hit(lambda page: costs(page).get(price)):
                    raise Stuck(f'没点到花 {price} 体力的选项，没有领')
                game.pause_for(.5)
                check = game.look()
                if pages.recognize(check) != 'claim_energy':
                    break
                cur_offers = costs(check) or offers
                selected = _option_selected(check, cur_offers, price)
                if selected is not False or attempt == 1:
                    break
        game.ctx.note(f'领取奖励，花 {price} 体力（现有 {energy}）')
        game.promise('energy', price)
        if not game.hit(lambda page: page.one('^领取奖励$', CLAIM) if pages.recognize(page) == 'claim_energy' else None):
            game.pending.pop('energy', None)
            raise Stuck('没点到「领取奖励」')
        if not game.wait_page(('trial_done', 'gained'), 15.):
            raise Stuck('点了领取，但没看到结果')
        game.paid('energy')
        self.last_energy = energy - price
        self.runs += 1
        self.unit = min(offers)
        return price

    def settle(self, energy: int) -> None:
        """和上次领完以后应该剩下的数对一下。多花、少花了，都按游戏里的数字记。"""
        if self.last_energy is not None and 0 < self.last_energy - energy <= 60 and (self.last_energy - energy) % 30 == 0:
            extra = self.last_energy - energy
            self.game.ctx.note(f'体力比预想的少 {extra}，按游戏里的数字记')
            self.game.paid('energy', extra)
        self.last_energy = energy

    def after(self, again: bool) -> str:
        """结算页。返回 'fight' 又打起来了，'trial' 回到详情页，'world' 出来了。"""
        game = self.game
        for _ in range(4):
            now, page = game.where()
            if now != 'gained':
                break
            try:
                game.clear(now, page)
            except Old:
                continue
            game.pause_for(.8)
        # 普通副本是「退出历练」「再来一次」，周本只有「确认」
        button = '^再来一次$' if again and game.look().has('^再来一次$', RESULT) else '^(退出历练|确认)$'
        game.press_word(button, RESULT, lambda page: pages.recognize(page) != 'trial_done', '离开结算页', seconds=10.)
        if button != '^再来一次$':
            game.home()
            return 'world'
        # 点「再来一次」切波次时偶尔会闪一帧大世界，只有连续 >3 秒都在大世界才算退出来了
        world_since: list[float | None] = [None]

        def next_screen(page: Page) -> str:
            now = pages.recognize(page)
            if now in ('trial', 'battle'):
                return now
            if now == 'world':
                if world_since[0] is None:
                    world_since[0] = game.clock()
                elif game.clock() - world_since[0] > 3.:
                    return 'world'
                return ''
            world_since[0] = None
            return ''

        got = game.wait(next_screen, 40.)
        if not got:
            raise Stuck('点了再来一次，但没看到进入下一局')
        return 'trial' if got == 'trial' else 'world' if got == 'world' else 'fight'

    def wants_more(self) -> bool:
        plan = self.plan
        if plan.most is not None and self.runs >= plan.most:
            return False
        if self.left_this_week is not None and self.left_this_week - self.runs_here <= 0:
            return False
        return self.enough(self.last_energy or 0)

    runs_here = 0                           # 上次读到本周剩余次数以后，又领了几次

    def run(self) -> None:
        """从大世界出发，一直刷到体力不够、次数用完。"""
        game, state = self.game, 'world'
        while True:
            if state == 'world':
                if self.runs and not self.wants_more():
                    return
                state = self.travel()
            if state == 'trial':
                if not self.enter():
                    game.home()
                    return
                self.runs_here = 0
                state = 'fight'
            if state == 'fight':
                game.ctx.note(f'「{self.plan.name}」第 {self.runs + 1} 次')
                self.fight()
                state = 'claim'
            if state == 'claim':
                self.reach_reward()
                self.claim()
                self.runs_here += 1
            state = self.after(self.wants_more())


def style_of(params) -> Style:
    return Style(auto=params.get('auto_combat', True), guard=params.get('guard', True), dodge=params.get('dodge', True))


def leftover(game: Game, params, week: Week) -> int:
    """开始时正停在战斗、打完未领奖、领奖或结算页：先把这一局收尾。返回收了几局。"""
    now = game.where()[0]
    if now not in ('battle', 'trial_clear', 'claim_energy', 'trial_done'):
        return 0
    game.ctx.note('先把没做完的这一局收尾')
    job = Training(game, Plan('', '没做完的这一局', double=params.get('double', True), reserve=params.get('reserve', 0)),
                   style_of(params))
    if now == 'battle':
        job.fight()
    if now != 'trial_done':
        job.reach_reward()
        job.claim()
        if job.unit == 60:                  # 只有周本一份是 60
            week.add(1)
    job.after(False)
    return job.runs


def weekly(game: Game, params, week: Week) -> str:
    """先打周本。没轮到、领满了都直接过去；没打成也不耽误后面的默认副本。"""
    if not params.get('weekly', True):
        return ''
    left, today, start = WEEKLY - week.done(), week.today(), params.get('weekly_from', 1)
    if today < start:
        return ''
    if left <= 0:
        game.ctx.note('周本本周已经领满')
        return ''
    began = week.week()
    job = Training(game, Plan('重案回顾', params.get('weekly_name', GROUPS['重案回顾'][0]), params.get('weekly_tier', 0), False,
                              params.get('reserve', 0), left), style_of(params))
    try:
        job.run()
    except NeedUser:
        raise
    except Stuck as error:
        if game.pending:
            raise
        game.ctx.note(f'周本没打成：{error}，接着刷默认副本')
        game.home()
    finally:
        if week.week() == began:            # 跨过周一刷新的不记
            if job.left_this_week is not None:
                week.set_left(max(0, job.left_this_week - job.runs_here))
            elif job.runs:
                week.add(job.runs)
    return f'周本 {job.runs} 次' if job.runs else ''


def run(game: Game, params, week: Week) -> str:
    parts = ['收尾 1 局' if leftover(game, params, week) else '', weekly(game, params, week)]
    name = params.get('name', '资金筹集')
    job = Training(game, Plan(group_of(name), name, params.get('tier', 0), params.get('double', True), params.get('reserve', 0)),
                   style_of(params))
    job.run()
    parts.append(f'{name} {job.runs} 次' if job.runs else '')
    if not any(parts):
        if job.left_this_week == 0:
            raise Skip('周本本周已经领满')
        raise Skip(f'体力 {job.last_energy}，不够打一次')
    return '，'.join(p for p in parts if p) + f'，共花 {game.spent.get("energy", 0)} 体力，还剩 {job.last_energy}'
