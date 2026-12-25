"""战斗。游戏的「简化模式」里，按住左键会自动连招、放绝技、换人；敌人要打中时会慢下来，提示「化解」或「闪避」。

按住左键、见到提示再按右键或 Shift 的打法，来自 MurasakiYou/silver-palace-bureau 的 automation/tasks/combat.py
（MIT，Copyright (c) 2026 Murasaki）；怎样算打完参考 YXHXianYu/MaaSP 的 agent/stamina/combat.py
（MIT，Copyright (c) 2024 MaaXYZ）。提示改用识字来认，没有用它们的图片。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

import numpy as np

from . import pages
from .game import Game, Stuck
from .reading import Box, Page, closeup

HINT: Box = (500, 400, 780, 535)            # 「化解」「闪避」提示
EASY: Box = (1110, 310, 1280, 370)          # 右边的「简化模式」
GOAL: Box = (20, 150, 340, 215)             # 左上角的「击败……」


def in_battle(page: Page) -> bool:
    if page.has('历练完成', GOAL) and not page.has('^击败', GOAL):
        return False
    return page.has('^击败', GOAL) or page.has('简化模式', EASY) or page.has(r'^\d\d:\d\d\.\d\d$')


def fighting_now(page: Page) -> bool:
    """先看两小块，认不出再读整张：整张要 0.2 秒左右，这段时间化解不了。"""
    return in_battle(closeup(page, EASY, 1.)) or in_battle(closeup(page, GOAL, 1.5)) or in_battle(page)


def menu_open(page: Page) -> bool:
    """战斗的暂停菜单开着没有。先看左上角一小块，写着「暂停中」才读整张。"""
    pattern, box = pages.PAUSED
    return closeup(page, box, 1.5).has(pattern) and pages.recognize(page) in ('hotel_pause', 'battle_pause')


def progress(page: Page):
    """打到哪了：左上角的「1/3」，没有就看首领血条有多长。"""
    for word in closeup(page, GOAL, 1.5).words:
        if got := re.search(r'\d+/\d+', word.text):
            return got[0]
    bar = page.image[50:55, 447:834]
    return int(np.count_nonzero((bar.max(axis=2) > 166).sum(axis=0) >= 3)) // 8


def lost(page: Page) -> bool:
    return page.has('(战斗|历练|挑战)失败', (400, 90, 880, 270))


@dataclass
class Style:
    auto: bool = True               # False：用户自己打，只等结束
    guard: bool = True              # 见到「化解」按右键
    dodge: bool = True              # 见到「闪避」按 Shift


EXPLICIT_OVER = frozenset(('world', 'trial_clear', 'trial_done', 'claim_energy', 'hotel_done', 'hotel_pick', 'hotel_card'))


class Fight:
    REST = 0.                       # 化解、闪避时不断开左键，保留简化模式连招
    AGAIN = .45                     # 同一个提示不按两次
    HINT_EVERY = .09                # 多久识一次「化解」「闪避」提示，避免紧循环刷 OCR
    LOCK_EVERY = 12.                # 这么久没减员、没掉血，才补一次中键锁敌：正锁着时按会把锁定关掉
    HELP_AFTER = .35                # 化解、闪避以后隔这么久才叫助战
    CALM_NEED = 6                   # 战斗界面消失时的桥接次数（大招演出约 5～12 秒）
    warned = False                  # 「没看到简化模式」只提醒一次
    GLANCE = 1.                     # 多久看一次整张画面，判断打完没有

    def __init__(self, game: Game, style: Style = Style()):
        self.game, self.style = game, style
        self.answered = {'化解': 0, '闪避': 0}
        self._last, self._hint_at = 0., 0.
        self.on, self.frozen = False, False     # 正在打；暂停菜单是我们自己按开的

    def freeze(self) -> None:
        """用户点了「暂停」：战斗画面还在，就按 Esc 让游戏也停住。"""
        game, page = self.game, self.game.seen
        if self.on and not self.frozen and page is not None and time.monotonic() - page.at < 2. and fighting_now(page):
            game.hands.tap(game.hwnd, 'esc')
            self.frozen = True

    def wait_menu(self, page: Page) -> float:
        """战斗的暂停菜单开着：自己按开的就关掉，用户按开的就松手等着。返回等了多久。"""
        game, since = self.game, self.game.clock()
        game.hands.release()
        if self.frozen:
            game.pause_for(.4)
            if menu_open(game.look()):
                game.tap('esc')
        else:
            game.ctx.note('游戏暂停了，脚本也等着；关掉暂停菜单就接着打')
        self.frozen = False
        while menu_open(game.look()):
            game.pause_for(.3)
        return game.clock() - since

    def answer(self, page: Page) -> bool:
        """按提示化解或闪避。不松开左键，直接补按化解/闪避键以保持简化模式连招。"""
        now = time.monotonic()
        if now - self._last < self.AGAIN or now - self._hint_at < self.HINT_EVERY:
            return False
        self._hint_at = now
        hint = closeup(page, HINT, 2.)
        for word, key, wanted in (('化解', 'right', self.style.guard), ('闪避', 'shift', self.style.dodge)):
            if wanted and hint.has(word):
                self.game.tap(key)
                self.answered[word] += 1
                self._last = now
                return True
        return False

    def run(self, over=lambda page: pages.recognize(page) in ('world', 'trial_done', 'claim_energy', 'trial_clear'),
            seconds: float = 480., start: float = 60., extra=None, stop=None) -> bool:
        """打到 over 成立（明确结算/大世界页连续两眼，其余页面连续多眼以桥接大招演出）。返回 False 表示打输了。

        start 是最多等多久才进入战斗。extra(page)：没有化解、闪避提示时顺便做的事，比如旅馆里叫队友。stop()：外部要求提前停下。"""
        game, style = self.game, self.style
        begun, seen, calm, glance, easy, locked_at = game.clock(), False, 0, 0., None, 0.
        explicit, mark = False, None
        game.on_pause.append(self.freeze)
        try:
            while True:
                if stop and stop():
                    return True
                page = game.look()
                now = game.clock()
                if seen and (self.frozen or now - glance >= self.GLANCE):
                    if menu_open(page):
                        begun += self.wait_menu(page)
                        locked_at = glance = game.clock()
                        continue
                    self.frozen = False
                if now - glance >= self.GLANCE:
                    glance = now
                    if fighting_now(page):
                        if (at := progress(page)) != mark:
                            mark, locked_at = at, now
                        if not seen:
                            game.ctx.note('战斗开始' if style.auto else '战斗开始，请手动打')
                            if style.auto:
                                game.tap('middle')
                                locked_at = now
                        seen, calm, explicit = True, 0, False
                        self.on = True
                        if easy is None and style.auto:
                            easy = page.has('简化模式', EASY)
                            if not easy and not self.warned:
                                Fight.warned = True
                                game.ctx.note('没看到「简化模式」，只会普通攻击，建议在游戏战斗设置里打开')
                    elif lost(page):
                        return False
                    elif seen and over(page):
                        calm += 1
                        explicit = pages.recognize(page) in EXPLICIT_OVER
                        if calm >= (2 if explicit else self.CALM_NEED):
                            return True
                    else:
                        calm, explicit = 0, False
                        game.brush(page)
                        if not seen and now - begun > start:
                            raise Stuck('没有等到战斗开始')
                if now - begun > seconds:
                    raise Stuck(f'打了 {seconds / 60:.0f} 分钟还没结束')
                if not style.auto or not seen or (calm and explicit):
                    game.hands.lift('left')
                    game.pause_for(.2)
                    continue
                if now - locked_at >= self.LOCK_EVERY and time.monotonic() - self._last >= self.LOCK_EVERY:
                    game.tap('middle')
                    locked_at = now
                if not self.answer(page):
                    game.keep('left')
                    if extra and time.monotonic() - self._last > self.HELP_AFTER:
                        extra(page)
                game.pause_for(.03)
        finally:
            self.on = False
            if self.freeze in game.on_pause:
                game.on_pause.remove(self.freeze)
            game.hands.release()
