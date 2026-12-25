"""咖啡工坊：选营业模式、做咖啡、领奖。

做咖啡用的是 sph/coffee_bot（Qian0318/sp-auto-coffee，MIT），这里给它提供画面和按键。选关卡、领奖的顺序参考
YXHXianYu/MaaSP 的 agent/coffee/（MIT，Copyright (c) 2024 MaaXYZ）。营收够了就提前结束，
思路来自 Gloaming02/silverpalace-auto（MIT）。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from .. import pages
from ..canvas import HEIGHT, WIDTH
from ..coffee_bot import bot as core
from ..game import Game, Old, Stuck
from ..reading import Box, Page, closeup
from ..runner import Skip
from ..walking import picture
from .affairs import visit
from .trials import balance, twice

CONFIG = Path(core.__file__).with_name('config.json')
TABS: Box = (0, 55, 700, 120)
START: Box = (850, 550, 1280, 720)
STAGES = tuple(range(590, 163, -71))        # 日常营业七关的高度，从最后一关往前
COST: Box = (440, 135, 750, 200)            # 关卡名右边的花费
SHARES: Box = (420, 280, 860, 480)
COINS: Box = (540, 470, 740, 520)
BILL: Box = (640, 545, 1060, 670)
MINUS = 530, 350
ENOUGH = 1000                               # 日常末关第一个营业目标，到了就能领全部奖励
INSIDE = ('cafe_levels', 'cafe')
END = ('cafe_score', 'cafe_bill', 'cafe_failed', 'cafe_receipt')


class Enough(Exception):
    """营收够了，这一局可以提前结束。"""


# ---- 给 sp-auto-coffee 用的画面和按键 ----
class Eyes:
    """它的坐标是 2730×1536。"""

    def __init__(self, game: Game, config):
        self.game, self.size = game, config.baseline

    def grab(self) -> np.ndarray:
        image, _ = self.game.shoot(self.game.last_act and self.game.last_act + self.game.SETTLE)
        part = self.game.canvas.cut(image)
        how = cv2.INTER_AREA if part.shape[1] > self.size[0] else cv2.INTER_CUBIC
        return cv2.resize(part, self.size, interpolation=how)

    def grab_regions(self, rects) -> tuple[np.ndarray, ...]:
        """火候、打奶泡要抢时机：马上给最新的一张，而且只放大要看的几小块。"""
        self.game.check()
        image, _ = self.game.shoot()
        part = self.game.canvas.cut(image)
        kx, ky = part.shape[1] / self.size[0], part.shape[0] / self.size[1]
        found = []
        for r in rects:
            crop = part[round(r.y * ky):max(round((r.y + r.h) * ky), round(r.y * ky) + 1),
                        round(r.x * kx):max(round((r.x + r.w) * kx), round(r.x * kx) + 1)]
            found.append(cv2.resize(crop, (r.w, r.h), interpolation=cv2.INTER_CUBIC if kx < 1 else cv2.INTER_AREA))
        return tuple(found)


class Fingers:
    def __init__(self, game: Game, config):
        self.game, self.size = game, config.baseline

    def click(self, point) -> None:
        game = self.game
        spot = game.canvas.to_window(point[0] * WIDTH / self.size[0], point[1] * HEIGHT / self.size[1])
        game._act(lambda: game.hands.click(game.hwnd, *spot))

    def press(self, key: str) -> None:
        self.game.tap(key)

    def key_down(self, key: str) -> None:
        self.game._act(lambda: self.game.hands.press(self.game.hwnd, key))

    def key_up(self, key: str) -> None:
        self.game.hands.lift(key)


class Taster(core.Analyzer):
    """在原来的识别上补几处：窗口小、画面糊时也认得出步骤和结算页；豆子和杯型各只选一个；
    小杯图标太暗时用彩色图再认一次；营收够了就提前结束。"""
    BLUR = .6                   # 画面是放大来的，特征点会少：够原来标准的六成、又明显高过别的步骤，也算

    def __init__(self, config, game: Game, quick: bool):
        super().__init__(config)
        self.game, self.quick = game, quick
        self.cups, self._last = 0, ''
        self._guess, self._blank = '', 0.
        self._weak_orders = 0

    def _detect_step(self, gray):
        step, scores = super()._detect_step(gray)
        if step is None:
            order = sorted(self.config.steps, key=lambda s: -scores[s.name] / s.signature.min_good_matches)
            first, second = (scores[s.name] / s.signature.min_good_matches for s in order[:2])
            guess = order[0].name if first >= self.BLUR and first >= second * 1.6 else ''
            if guess and guess == self._guess:      # 连着两张都这么认为才算，免得把切换动画当成下一步
                step = order[0]
            self._guess = guess
        else:
            self._guess = ''
        return step, scores

    def _match_target_descriptors(self, step, candidate_descriptors, target_descriptors):
        found = super()._match_target_descriptors(step, candidate_descriptors, target_descriptors)
        if step.name != self.config.steps[0].name:
            return found                        # 配料可以同时要好几样
        best: dict[str, core.TargetMatch] = {}
        for match in found:
            kind = match.candidate.category
            if kind == 'bean' and match.slot_index != 0:
                continue
            if kind == 'cup' and match.slot_index == 0:
                continue
            if kind not in best or match.good_matches > best[kind].good_matches:
                best[kind] = match
        return tuple(sorted(best.values(), key=lambda m: (m.slot_index, m.candidate_index)))

    def add_cup(self, frame, step, slots, found):
        """订单里的杯型没认出来：拿右边三个杯子的图去比左边剩下的格子。"""
        kinds = {m.candidate.category for m in found}
        if 'bean' not in kinds or 'cup' in kinds or not slots:
            return found
        guesses = []
        for number, cup in enumerate(step.candidates):
            if cup.category != 'cup':
                continue
            x, y = cup.rect.x + cup.rect.w // 2, cup.rect.y + 108
            icon = cv2.resize(frame[y - 68:y + 68, x - 64:x + 64], (96, 102), interpolation=cv2.INTER_AREA)[6:-6, 6:-6]
            for place, slot in enumerate(slots):
                if any(m.slot_index == place for m in found):
                    continue
                score = float(cv2.matchTemplate(slot.crop(frame), icon, cv2.TM_CCOEFF_NORMED).max())
                guesses.append((score, place, number, cup))
        guesses.sort(key=lambda g: -g[0])
        if not guesses or guesses[0][0] < .72:
            return found
        score, place, number, cup = guesses[0]
        rival = max((g[0] for g in guesses if g[1] == place and g[2] != number), default=0.)
        if score - rival < .12:
            return found
        extra = core.TargetMatch(place, number, cup, round(score * 100), round(rival * 100))
        return tuple(sorted((*found, extra), key=lambda m: (m.slot_index, m.candidate_index)))

    def analyze(self, frame, *, skip_actions_for_step=None):
        seen = super().analyze(frame, skip_actions_for_step=skip_actions_for_step)
        if seen.step is None:
            return seen if seen.is_end else self.check_end(seen)
        self._blank = 0.
        if seen.step.name == self.config.steps[0].name and seen.target_matches:
            slots = seen.step.target_slots or self.config.target_slots
            matches = self.add_cup(frame, seen.step, slots, seen.target_matches)
            kinds = {m.candidate.category for m in matches}
            if 'bean' in kinds and 'cup' not in kinds:
                bean = next(m for m in matches if m.candidate.category == 'bean')
                if bean.good_matches < self.config.target_min_good_matches * 2 and self._weak_orders < 3:
                    self._weak_orders += 1
                    matches = ()
                else:
                    self._weak_orders = 0
            else:
                self._weak_orders = 0
            seen = replace(seen, target_matches=matches)
        else:
            self._weak_orders = 0
        if seen.step.name != self._last:
            self._last = seen.step.name
            if self._last == self.config.steps[0].name:
                self.cups += 1
            # 前几杯肯定不够，且只在非抢时机的步骤看营收
            if (self.quick and self.cups > 5
                    and self._last in {s.name for s in self.config.steps[:2]}
                    and (revenue(self.game.look()) or 0) >= ENOUGH):
                raise Enough
        return seen

    def check_end(self, seen):
        """两秒没看到步骤：读一下字，看是不是已经结算了。"""
        now = time.monotonic()
        self._blank = self._blank or now
        if now - self._blank < 2.:
            return seen
        self._blank = now
        return replace(seen, is_end=pages.recognize(self.game.look()) in END)

    def match_next_row_targets(self, frame, step):
        return self.add_cup(frame, step, step.next_row_target_slots, super().match_next_row_targets(frame, step))


def revenue(page: Page) -> int | None:
    """制作时右上角的营收。背景一直在动，放大两种倍数，读到一样的才算。"""
    seen = set()
    for scale in (2., 1.5, 3.):
        words = closeup(page, (1130, 18, 1266, 62), scale).all(r'^\d{1,5}$')
        if words:
            value = int(max(words, key=lambda w: w.x).text)     # 左边的钞票图标有时会认成 0
            if value in seen:
                return value
            seen.add(value)
    return None


class Relay(logging.Handler):
    """它的日志里，只把开始第几杯告诉用户。"""

    def __init__(self, note):
        super().__init__()
        self.note = note

    def emit(self, record):
        if m := re.search(r'开始第 (\d+) 轮', record.getMessage()):
            self.note(f'第 {m[1]} 杯')


# ---- 领奖 ----
@dataclass(frozen=True)
class Bill:
    shares: int
    most: int
    cost: int

    @property
    def unit(self) -> int:
        return self.cost // self.shares


def read_bill(page: Page, mode: str | None = None) -> Bill | None:
    """领奖页上的份数和花费。份数、花费、银币（可读时）都要读清、对得上整数份才算。"""
    if pages.recognize(page) != 'cafe_bill':
        return None
    got = page.fraction(SHARES)
    if got is None:
        return None
    shares, most = got
    cost = None
    for word in page.all('消耗', BILL):
        if m := re.search(r'消耗:?(\d{1,3})$', word.text):
            cost = int(m[1])
        else:                               # 「消耗:」和数字分成了两段
            beside = [w for w in page.all(r'^\d{1,3}$', BILL) if abs(w.y - word.y) <= 18 and 0 < w.x - word.x < 170]
            cost = int(beside[0].text) if beside else None
    if not cost or not 1 <= shares <= most or cost % shares:
        return None
    unit = cost // shares
    if mode == 'daily' and unit != 20:
        return None
    if mode == 'peak' and (unit < 2 or unit % 2):
        return None
    if mode is None and unit < 2:
        return None
    coin_word = page.one(r'^\d{4,6}$', COINS)
    if coin_word is not None and int(coin_word.text) != cost * 1000:
        return None
    return Bill(shares, most, cost)


class Coffee:
    def __init__(self, game: Game, mode: str = 'daily', claim: bool = True, rounds: int = 1, budget: int = 20,
                 min_idle: int = 0):
        self.game, self.mode, self.claiming = game, mode, claim
        self.rounds = rounds - game.earlier.get('rounds', 0)
        self.budget = budget - game.earlier.get('leisure', 0)
        self.min_idle = min_idle
        self.done = 0
        self.top_stage = False
        self.idle: int | None = None
        self.unit_cost: int = max(20, min_idle) if mode == 'daily' else max(2, min_idle)
        self._planned = False

    @property
    def spare(self) -> int:
        return self.budget - self.game.spent.get('leisure', 0)

    # ---- 选关 ----
    def start(self) -> None:
        """在咖啡工坊菜单里选好模式和关卡，点「开始制作」。"""
        game = self.game
        name = '日常营业' if self.mode == 'daily' else '峰值营业'
        game.hit(lambda page: page.one(f'^{name}$', TABS))
        game.pause_for(.8)
        page = game.look()
        if self.mode != 'daily' and page.has('需要通关') and not page.has('^开始制作$', START):
            raise Skip('峰值营业还没解锁')
        cost = max(2, self.min_idle)
        self.top_stage = False
        if self.mode == 'daily':
            picked: list[int] = []

            def pick_stage(p: Page):
                y = next((y for y in STAGES if not locked(p, y)), None)
                if y is None:
                    return None
                picked[:] = [y]
                return (150, y)
            game.hit(pick_stage)
            self.top_stage = bool(picked and picked[0] == STAGES[0])
            game.pause_for(.7)
            word = game.wait(lambda p: p.one(r'^\d{1,2}$', COST), 2.)
            cost = max(self.min_idle, int(word.text) if word else 20)
        if self.claiming:
            idle = twice(game, balance(300, 'cafe_levels'))
            if idle is None:
                raise Stuck('没读清楚空闲行程，没有开局')
            self.idle = idle
            self.unit_cost = cost
            if idle < cost:
                raise Skip(f'空闲行程 {idle}，不够一局')
            if cost > self.spare:
                raise Skip(f'这一局要花 {cost} 空闲行程，超过了设置的上限')
            if not self._planned:
                self._planned = True
                can_do = min(self.rounds - self.done, min(idle, self.spare) // cost)
                if self.mode == 'daily':
                    self.rounds = self.done + can_do
                game.ctx.note(f'空闲行程 {idle}，每局消耗 {cost}，本次计划做 {can_do} 局')
        game.press_word('^开始制作$', START, lambda p: pages.recognize(p) != 'cafe_levels', '开始制作', seconds=10.)

    # ---- 做 ----
    def make(self) -> None:
        game = self.game
        config = core.load_config(CONFIG)
        worker = core.CoffeeBot(config)
        worker.analyzer = Taster(config, game, self.mode == 'daily' and self.claiming and self.top_stage)
        worker.screen, worker.input = Eyes(game, config), Fingers(game, config)
        relay, level = Relay(game.ctx.note), core.log.level
        core.log.addHandler(relay)
        core.log.setLevel(logging.INFO)
        try:
            worker._run_session()
        except Enough:
            game.ctx.note('营收已经够了，提前结束这一局')
            self.close_early()
        except core.BotError as error:
            raise Stuck(f'做咖啡时卡住了：{error}') from None
        finally:
            core.log.removeHandler(relay)
            core.log.setLevel(level)
            game.hands.release()

    def close_early(self) -> None:
        game = self.game
        game.until(lambda page: game.tap('esc'), lambda page: pages.recognize(page) == 'cafe_pause', '打开暂停菜单')
        game.press_word('^(退出|结束)经营$', (50, 90, 330, 690),
                        lambda page: pages.recognize(page) in ('cafe_end_ask', 'quit_cafe'), '退出经营')
        if game.where()[0] == 'cafe_end_ask':
            confirm_end(game)
        else:
            confirm_quit(game)

    # ---- 领 ----
    def settle(self) -> bool:
        """从结算走到「已领奖」或回到菜单。返回这一局做成没有。"""
        game = self.game
        for _ in range(60):
            now, page = game.where()
            if now == 'cafe_failed':
                game.ctx.note('这一局营业失败')
                game.press_word('^退出$', (200, 560, 1080, 710), lambda p: pages.recognize(p) != 'cafe_failed', '离开结算')
                return False
            if now == 'cafe_bill':
                game.pause_for(.8)          # 等按钮淡入
                if self.claiming:
                    self.claim()
                else:
                    self.skip()
                self.done += 1
                game.paid('rounds', 1)
                return True
            if now in ('cafe_receipt', 'cafe_levels'):
                return True
            if now in ('cafe_score', 'gained'):
                try:
                    game.click((640, 540), page)
                except Old:
                    continue
            game.pause_for(.8)
        raise Stuck('没等到咖啡的结算页')

    def skip(self) -> None:
        game = self.game
        gone = lambda page: pages.recognize(page) in ('cafe_receipt', 'cafe_levels')

        def act(page: Page):
            word = page.one(pages.YES, (640, 380, 980, 720)) or page.one('^跳过(并退出)?$', pages.LEFT)
            if word is None:
                return False
            game.click(word, page)
        game.until(act, gone, '跳过领奖', tries=4, seconds=3.)

    def claim(self) -> None:
        game = self.game
        read = lambda p: read_bill(p, self.mode)
        idle = twice(game, balance(300, 'cafe_bill'))
        bill = game.wait(read, 4.)
        if bill is None and idle is not None and (idle < 2 or self.mode == 'daily' and idle < 20):
            game.ctx.note(f'空闲行程 {idle}，不够领这一局，跳过')
            self.skip()
            return
        if bill is None or idle is None:
            raise Stuck('没读清楚要花多少空闲行程，没有领')
        want = min(bill.most, min(idle, self.spare) // bill.unit)
        if want < 1:
            game.ctx.note(f'空闲行程 {idle}，不够领这一局，跳过')
            self.skip()
            return
        for _ in range(bill.most + 5):      # 峰值营业默认领最多份，点减号减到想要的
            if bill.shares <= want:
                break
            game.hit(lambda page: MINUS)
            game.pause_for(.2)
            bill = game.wait(read, 2.) or bill
        # 点之前再核对一次，花费不能比算好的多
        sure = game.wait(read, 2.)
        if sure is None or sure.shares > want or sure.cost != sure.shares * bill.unit or sure.cost > min(idle, self.spare):
            raise Stuck('领奖的份数没有调好，没有领')
        game.ctx.note(f'领取咖啡奖励，花 {sure.cost} 空闲行程（现有 {idle}）')
        game.promise('leisure', sure.cost)
        if not game.hit(lambda page: page.one('^领取奖励$', pages.RIGHT) if pages.recognize(page) == 'cafe_bill' else None):
            game.pending.pop('leisure', None)
            raise Stuck('没点到「领取奖励」')
        for _ in range(20):                 # 只点一次。没看到结果就停下，不再点第二次
            now, page = game.where()
            if now in ('cafe_receipt', 'cafe_levels'):
                after = balance(300, now)(page)
                if after is not None and after >= idle:
                    after = game.wait(lambda p: v if (v := balance(300, now)(p)) is not None and v < idle else None, 1.5)
                    if after is None:
                        game.pending.pop('leisure', None)
                        raise Stuck(f'点了领取，但空闲行程仍为 {idle}，未见扣除')
                game.paid('leisure')
                self.idle = after if after is not None else max(0, idle - sure.cost)
                return
            if now == 'gained':
                try:
                    game.clear(now, page)
                except Old:
                    continue
            game.pause_for(.6)
        raise Stuck('点了领取，但没看到结果')

    # ---- 一局接一局 ----
    def run(self) -> None:
        game = self.game
        now = game.where()[0]
        if now not in (*INSIDE, *END):
            now = visit(game, '咖啡工坊', INSIDE)
        failures = 0
        while True:
            if now == 'cafe_receipt':
                need = self.unit_cost if self.mode == 'daily' else max(2, self.min_idle)
                if self.claiming:
                    seen_idle = balance(300, 'cafe_receipt')(game.look())
                    if seen_idle is not None:
                        self.idle = seen_idle
                enough_idle = self.idle is None or self.idle >= need
                more = self.done < self.rounds and (not self.claiming or (self.spare >= need and enough_idle))
                if more and game.wait(lambda p: p.one('^重新挑战$', pages.RIGHT), 1.5):
                    game.press_word('^重新挑战$', pages.RIGHT, lambda p: pages.recognize(p) != 'cafe_receipt', '重新挑战', seconds=10.)
                    now = game.wait_page((*INSIDE, 'cafe_receipt'), 10.) or game.where()[0]
                if now == 'cafe_receipt':
                    game.press_word('^退出$', pages.LEFT, lambda p: pages.recognize(p) == 'cafe_levels', '回到咖啡菜单', seconds=10.)
                    now = 'cafe_levels'
            if now == 'cafe_levels':
                need = self.unit_cost if self.mode == 'daily' else max(2, self.min_idle)
                if self.done >= self.rounds or self.claiming and (self.spare < need or (self.idle is not None and self.idle < need)):
                    break
                try:
                    self.start()
                except Skip:
                    if not self.done:
                        leave(game)
                        raise
                    break
                now = 'cafe'
            if now == 'cafe':
                game.ctx.note(f'咖啡第 {self.done + 1} 局')
                self.make()
            if not self.settle():
                failures += 1
                if failures >= 2:
                    raise Stuck('连续两局营业失败')
            now = game.wait_page((*INSIDE, 'cafe_receipt'), 15.)
            if not now:
                raise Stuck('领奖后没有回到咖啡工坊')
        leave(game)


def locked(page: Page, y: int) -> bool:
    """这一关左边有没有锁。锁的小图来自 MaaSP。"""
    lock = cv2.cvtColor(picture('cafe_lock'), cv2.COLOR_BGR2GRAY)
    patch = cv2.cvtColor(page.image[y - 22:min(y + 22, HEIGHT), 258:306], cv2.COLOR_BGR2GRAY)
    return bool(cv2.matchTemplate(patch, lock, cv2.TM_CCOEFF_NORMED).max() >= .7)


def confirm_end(game: Game) -> None:
    """「是否结束当前日常营业关卡？」右边的确认按钮。"""
    def act(page: Page):
        game.click(page.one('^(确认|确定|退出)$', (640, 390, 900, 460)) or (754, 426), page)
    game.until(act, lambda page: pages.recognize(page) != 'cafe_end_ask', '确认结束营业', seconds=8.)


def confirm_quit(game: Game) -> None:
    """「是否退出咖啡工坊？」右边的按钮。它是深色字，常认不出来，认不出时点「返回」对称的位置。"""
    def act(page: Page):
        game.click(page.one('^(退出|确认|确定)$', (640, 390, 900, 460)) or (755, 423), page)
    game.until(act, lambda page: pages.recognize(page) != 'quit_cafe', '确认退出', seconds=8.)


def leave(game: Game) -> None:
    """从咖啡菜单回到大世界。"""
    if game.where()[0] == 'cafe_levels':
        game.until(lambda page: game.click((1228, 41), page),
                   lambda page: pages.recognize(page) in ('quit_cafe', 'loading', 'world'), '离开咖啡工坊')
    if game.wait_page(('quit_cafe', 'loading', 'world'), 4.) == 'quit_cafe':
        confirm_quit(game)
    game.home()


def run(game: Game, params) -> str:
    job = Coffee(game, params.get('mode', 'daily'), params.get('claim', True), params.get('rounds', 1),
                 params.get('budget', 20), params.get('min_idle', 0))
    if job.rounds < 1:
        raise Skip('今天已经做够局数')
    if job.claiming and job.spare < 2:
        raise Skip('今天的空闲行程已经花到上限')
    job.run()
    if not job.done:
        raise Skip('空闲行程不够，没有做')
    spent = game.spent.get('leisure', 0)
    return f'做了 {job.done} 局' + (f'，花了 {spent} 空闲行程' if spent else '，没有领奖')
