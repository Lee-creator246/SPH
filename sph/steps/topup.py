"""活跃度不到 100 时补一样：用 1 个绿色消耗品，或者做一局峰值营业（花 10 点空闲行程）。

两样都要用户在「领取日常奖励」里打开才会做。一样就够时先用消耗品，省下空闲行程。
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from .. import pages
from ..game import Game, Stuck
from ..reading import Box, Page, Word, number
from .rewards import ROWS, activity, close_gains, open_roam

FULL_SCORE, LEISURE = 100, 10
SHELF: Box = (30, 100, 910, 690)            # 背包左边的格子
USE: Box = (1040, 620, 1180, 695)
OWNED: Box = (925, 180, 1040, 228)          # 右边详情里的「x12」
TITLE: Box = (925, 88, 1200, 122)
POPUP: Box = (230, 120, 1050, 590)
ODD = re.compile('数量|购买|支付|兑换|出售|丢弃|分解|全部使用')


def green(page: Page, count: Word) -> bool:
    """这一格是不是绿色品质：数量上面那条底色。"""
    strip = cv2.cvtColor(page.image[count.y - 20:count.y - 10, count.x - 30:count.x + 25], cv2.COLOR_BGR2HSV).reshape(-1, 3)
    if not len(strip):
        return False
    hue, sat, light = np.median(strip, axis=0)
    return 45 <= hue <= 92 and sat >= 50 and light >= 45


def pile(page: Page) -> Word | None:
    """数量最多的那种绿色消耗品，返回写着数量的字。"""
    piles = [w for w in page.all(r'^\d{1,4}$', SHELF) if green(page, w)]
    return max(piles, key=lambda w: int(w.text), default=None)


def owned(page: Page) -> int | None:
    got = number(page, OWNED, r'^[xX×](\d{1,4})$')
    return got[0] if got else None


def eat(game: Game) -> bool:
    """从城中漫游点「前往」到背包，用 1 个绿色消耗品。没有绿色的返回 False。"""
    def row(page: Page) -> Word | None:
        task = page.one('使用.*消耗品', (350, 190, 700, 600))
        near = [w for w in page.all('^前往$', ROWS) if task and abs(w.y - task.y) < 45]
        return near[0] if len(near) == 1 else None
    if not row(game.look()):
        for _ in range(4):                  # 先滚回城中漫游列表顶部，避免前面扫任务时停在底部
            game.scroll((620, 420), 5)
            game.pause_for(.25)
            if row(game.look()):
                break
    for turn in range(5):
        if row(game.look()):
            break
        if turn < 4:
            game.scroll((620, 420), -3)
            game.pause_for(.5)
    game.until(lambda p: game.click(row(p), p) if row(p) else False, lambda p: pages.recognize(p) == 'bag', '打开消耗品背包', seconds=8.)
    if not game.wait(pile, 2.5):
        game.ctx.note('背包里没有绿色消耗品，不用别的')
        return False
    game.hit(lambda p: (w.x, w.y - 40) if (w := pile(p)) else None)
    before = game.wait(owned, 3.)
    if not before:
        raise Stuck('没读到消耗品有几个，没有使用')
    name = ''.join(w.text for w in game.look().all('..', TITLE)) or '绿色消耗品'
    game.promise('items', 1)

    def asked(page: Page) -> bool:
        return page.has('^取消$', POPUP) and page.has('^确认$', POPUP)
    if not game.hit(lambda p: p.one('^使用$', USE)):
        game.pending.pop('items', None)
        raise Stuck('没点到「使用」')
    game.wait(lambda p: asked(p) or pages.recognize(p) == 'gained' or owned(p) == before - 1, 5.)
    page = game.look()
    if asked(page):
        if any(ODD.search(w.text) for w in page.all('.', POPUP)):
            game.hit(lambda p: p.one('^取消$', POPUP))
            game.pending.pop('items', None)
            raise Stuck('使用消耗品的提示和平时不一样，已取消')
        game.hit(lambda p: p.one('^确认$', POPUP) if asked(p) else None)

    def used(page: Page):
        now = pages.recognize(page)
        if now == 'gained':
            return True
        if asked(page):                     # 用完还停在提示上，或者没点到：都不再点确认
            return None
        if now == 'bag' and (owned(page) == before - 1 or before == 1 and not page.has(re.escape(name), TITLE)):
            return True
        return before == 1 and page.has('^消耗品', (0, 0, 200, 80)) and not page.has('^使用$', USE)
    if not game.wait(used, 8.):
        raise Stuck(f'点了使用「{name}」，没看到数量减少')
    game.paid('items')
    if game.where()[0] == 'gained':
        close_gains(game)
    game.ctx.note(f'用了 1 个「{name}」')
    return True


def brew(game: Game) -> bool:
    """做一局峰值营业，领奖花 10 点空闲行程。"""
    from .coffee import run as coffee
    from ..runner import Skip
    try:
        game.ctx.note(coffee(game, {'mode': 'peak', 'claim': True, 'rounds': 1, 'budget': LEISURE, 'min_idle': LEISURE}))
        return True
    except Skip as why:
        game.ctx.note(f'没有做峰值营业：{why}')
        return False


def choose(gap: int, item: int, drink: int) -> str:
    """还差 gap 点时补哪样。item、drink 是各能加多少，0 是不能做。"""
    if gap <= 0 or not (item or drink):
        return ''
    if item >= gap or not drink:
        return 'item'
    return 'drink' if drink >= gap or drink > item or not item else 'item'


def top_up(game: Game, item: bool, drink: bool) -> bool:
    """补活跃，返回有没有补成。开始时在城中漫游，结束时在大世界。"""
    from .rewards import roam
    from .survey import tasks
    from .trials import alike, twice
    done = False
    for _ in range(2):
        open_roam(game)
        score = twice(game, activity, 4.)
        if score is None or score >= FULL_SCORE:
            break
        seen = {}
        for turn in range(5):
            fresh = 0
            for task in tasks(game.look()):
                if not any(alike(task.name, name) > .8 for name in seen):
                    seen[task.name] = task
                    fresh += 1
            if turn and not fresh:
                break
            if turn < 4 and (item and 'item' not in {t.kind for t in seen.values()} or
                             drink and 'leisure' not in {t.kind for t in seen.values()}):
                game.scroll((620, 420), -3)
                game.pause_for(.5)
            else:
                break
        open_tasks = {t.kind: t.points for t in seen.values() if t.done < t.goal}
        kind = choose(FULL_SCORE - score, open_tasks.get('item', 0) if item else 0, open_tasks.get('leisure', 0) if drink else 0)
        if not kind:
            break
        if kind == 'item':
            item = False
            did = eat(game)
        else:
            drink = False
            did = brew(game)
        done |= did
        game.home()
        if did and (item or drink):         # 先把刚做完的那条活跃领掉，再看够不够 100
            roam(game)
    return done
