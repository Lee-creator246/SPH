"""领取日常奖励：城中漫游的活跃度、侦探行令、邮件。

页面顺序、按钮位置和用词参考 YXHXianYu/MaaSP 的 assets/resource/pipeline/todo.json、pass.json、mail.json
（MIT，Copyright (c) 2024 MaaXYZ）。判断和重试的办法是自己写的。
"""
from __future__ import annotations

import cv2
import numpy as np

from .. import pages
from ..game import Game, Old, Stuck
from ..reading import Box, Page, Word, number

ROWS: Box = (960, 190, 1130, 600)               # 每条任务右边的按钮
LIST: Box = (350, 190, 700, 600)                # 任务标题区域
MARKS = {100: 226, 80: 284, 60: 342, 40: 400, 20: 458}      # 左边五档奖励的高度，横坐标 220
PLAN_TAB: Box = (170, 125, 1100, 190)           # 待办事项顶部的页签栏
PLAN_CLAIMS: Box = (170, 190, 1260, 700)        # 阶段计划里的领取按钮区域
CLAIM: Box = (800, 620, 1266, 700)              # 侦探行令右下角的「一键收取 / 全部领取」
TAKE_ALL = '^(一?键收取|全部领取|一?键领取)$'


def is_on(page_id: str):
    return lambda page: pages.recognize(page) == page_id


def close_gains(game: Game, back: str = '') -> None:
    """关掉「获得奖励」和「行令升级」，回到 back 那一页；没写 back 时，关掉就算。"""
    for _ in range(16):
        now, page = game.where()
        if now == back or not back and now not in ('gained', 'pass_up'):
            return
        try:
            if now == 'pass_up':
                game.pause_for(.5)
                fresh = game.look()
                if pages.recognize(fresh) == 'pass_up':
                    word = fresh.one('点击空白|点击空处|点击任意处|点击屏幕', (300, 500, 980, 720))
                    game.click(word if word else (640, 555), fresh)
            else:
                game.clear(now, page)
        except Old:
            continue
        game.pause_for(.6)
    raise Stuck('领取后没有回到原来的页面')


def activity(page: Page) -> int | None:
    """左下角的大数字，今天的活跃度（实机可超过 100，如 160、206；0 常需放大才读得清）。"""
    word = page.one(r'^\d{1,3}(?:/\d{2,3})?$', (195, 505, 312, 578))
    if word:
        val = int(word.text.split('/')[0])
        if val <= 300:
            return val
    if pages.recognize(page) == 'roam':
        got = number(page, (198, 508, 308, 576), r'^\D?(\d{1,3})(?:/\d{2,3})?$')
        if got and got[0] <= 300:
            return got[0]
    return None


def _tick() -> np.ndarray:
    """已领取的勾。自己画的形状，不是截图。"""
    shape = np.zeros((26, 32), np.uint8)
    cv2.polylines(shape, [np.array([(5, 13), (12, 19), (26, 7)], np.int32)], False, 255, 3, cv2.LINE_AA)
    return cv2.GaussianBlur(shape, (3, 3), 0)


TICK = _tick()


def taken(page: Page, y: int) -> bool:
    """这一档打了勾，已经领过。"""
    patch = cv2.cvtColor(page.image[y - 22:y + 22, 196:244], cv2.COLOR_BGR2GRAY)
    return bool(cv2.matchTemplate(patch, TICK, cv2.TM_CCOEFF_NORMED).max() > .6)


def open_roam(game: Game) -> None:
    if game.where()[0] == 'roam':
        return
    if game.where()[0] not in ('todo', 'trials'):
        game.home()
        game.until(lambda page: game.tap('f2'), lambda page: pages.recognize(page) in ('todo', 'trials', 'roam'),
                   '打开待办事项')
    if game.where()[0] != 'roam':
        game.press_word('^城中漫游$', (170, 135, 330, 185), is_on('roam'), '切到「城中漫游」')


FULL_ACTIVITY = 100


def roam(game: Game) -> int:
    """领完成的任务直到活跃度达到 100（或没有可领的），再领左边几档奖励。返回一共领了几次。"""
    from .trials import twice
    open_roam(game)
    count = 0
    for _ in range(12):                         # 达到 100 即认为日常活跃已完成，不再继续点任务领取
        page = game.look()
        cur = activity(page)
        if cur is not None and cur >= FULL_ACTIVITY:
            break
        ready = page.all('^领取$', ROWS)
        if not ready:
            break
        before = len(ready)
        titles = [w.text for w in page.all('.', LIST)]
        game.until(lambda p: game.click(p.all('^领取$', ROWS)[0], p) if p.all('^领取$', ROWS) else False,
                   lambda p: pages.recognize(p) == 'gained' or
                   pages.recognize(p) == 'roam' and (len(p.all('^领取$', ROWS)) < before or [w.text for w in p.all('.', LIST)] != titles),
                   '领取活跃度')
        close_gains(game, 'roam')
        count += 1
    now = twice(game, activity, 4.)
    if now is None:
        raise Stuck('没读到今天的活跃度')
    game.facts['activity'] = now
    for mark in sorted(m for m in MARKS if m <= now):
        y = MARKS[mark]
        if not game.hit(lambda p: (220, y) if pages.recognize(p) == 'roam' and not taken(p, y) else None):
            continue
        if game.wait_page('gained', 2.5):
            count += 1
            close_gains(game, 'roam')
    game.ctx.note(f'城中漫游：领了 {count} 次' if count else '城中漫游：没有可领的')
    return count


def stages(game: Game) -> int:
    """打开待办事项里的「阶段计划」页签，领取看得见的奖励按钮。"""
    if game.where()[0] not in ('todo', 'roam', 'trials', 'plan'):
        open_roam(game)
    if not game.wait(lambda p: p.has('^阶段计划$', PLAN_TAB), 1.5):
        return 0
    game.press_word('^阶段计划$', PLAN_TAB,
                    lambda p: pages.recognize(p) == 'plan' or p.has('阶段计划', (55, 42, 240, 75))
                    or p.has('阶段目标|当前阶段', PLAN_CLAIMS),
                    '切到「阶段计划」')
    count = 0
    pattern = '^(一?键领取|全部领取|领取)$'
    for _ in range(12):
        page = game.look()
        ready = page.all(pattern, PLAN_CLAIMS)
        if not ready:
            break
        before = len(ready)
        spots = [(w.x, w.y) for w in ready]
        game.until(lambda p: game.click(p.all(pattern, PLAN_CLAIMS)[0], p) if p.all(pattern, PLAN_CLAIMS) else False,
                   lambda p: pages.recognize(p) in ('gained', 'pass_up')
                   or len(p.all(pattern, PLAN_CLAIMS)) < before
                   or [(w.x, w.y) for w in p.all(pattern, PLAN_CLAIMS)] != spots,
                   '领取阶段计划奖励')
        if game.where()[0] in ('gained', 'pass_up'):
            close_gains(game)
        count += 1
    game.ctx.note(f'阶段计划：领了 {count} 次' if count else '阶段计划：没有可领的')
    return count


def claim_all(game: Game, title: str) -> int:
    """在侦探行令的一页里点「一键收取」。没有这个按钮就是没有可领的。"""
    if not game.wait(lambda p: p.has(TAKE_ALL, CLAIM), 1.5):
        return 0
    game.press_word(TAKE_ALL, CLAIM,
                    lambda p: pages.recognize(p) in ('gained', 'pass_up') or not p.has(TAKE_ALL, CLAIM),
                    f'领取「{title}」')
    close_gains(game, 'pass')
    return 1


def battle_pass(game: Game) -> int:
    """先领纪事里的经验（点一次全部领取即可），等级涨了再领行录里的奖励。不碰买等级和解锁。"""
    game.enter('pass', '^侦探行令$', (900, 250, 1070, 360))

    def tab(title: str, spot: tuple[int, int]) -> None:
        game.until(lambda p: game.click(spot, p), lambda p: p.has(title, (45, 32, 180, 85)), f'切到「{title}」')

    count = 0
    tab('纪事', (592, 42))
    count += claim_all(game, '纪事')
    tab('行录', (531, 42))
    count += claim_all(game, '行录')
    game.ctx.note(f'侦探行令：领了 {count} 次' if count else '侦探行令：没有可领的')
    return count


def mail_lit(page: Page, word: Word) -> bool:
    """邮件「领取全部」按钮是不是亮着（灰掉时直接跳过，不白等 4 秒）。"""
    x0, y0, x1, y1 = word.box
    h, w = page.image.shape[:2]
    patch = page.image[max(0, y0 - 6):min(h, y1 + 6), max(0, x0 - 12):min(w, x1 + 12)]
    if patch.size == 0:
        return True
    val = patch.max(axis=2)
    if int(val.max()) - int(val.min()) < 12:        # 无画面内容（如离线测试图）时不误判为灰
        return True
    return bool(val.mean() > 120 or np.percentile(val, 90) > 170)


def mail(game: Game) -> int:
    """点「领取全部」。不删邮件。"""
    game.menu()
    game.until(lambda p: game.click((943, 216), p) if pages.recognize(p) == 'menu' else False, is_on('mail'), '打开邮件')
    button: Box = (40, 600, 500, 710)
    pattern = '^(领取全部|全部领取|一?键领取)$'
    word = game.wait(lambda p: p.one(pattern, button), 2.)
    if not word or not mail_lit(game.look(), word):
        game.ctx.note('邮件：没有可领的')
        return 0
    if not game.hit(lambda p: p.one(pattern, button)):
        return 0
    got = bool(game.wait_page(('gained', 'pass_up'), 4.))   # 都领过时按钮还在，点了没反应
    if got:
        close_gains(game, 'mail')
        game.pause_for(.4)
        if game.where()[0] in ('gained', 'pass_up'):
            close_gains(game, 'mail')
    game.ctx.note('邮件：已领取' if got else '邮件：没有可领的')
    return int(got)


def run(game: Game, params) -> str:
    """params 和 catalog 里「领取日常奖励」的设置一致。"""
    from .topup import top_up
    count = roam(game)
    item, drink = params.get('consumable', False), params.get('coffee', False)
    if (item or drink) and top_up(game, item, drink):
        count += roam(game)
    act = game.facts.get('activity')
    if hasattr(game.ctx, 'observe'):
        game.ctx.observe('rewards', activity=act, activity_checked=True)
    if act is None or act < FULL_ACTIVITY:
        if hasattr(game.ctx, 'mark_partial'):
            reason = f'活跃度 {act}/{FULL_ACTIVITY}' if act is not None else '活跃度未读出'
            game.ctx.mark_partial('rewards', reason, {'activity': act})
    count += stages(game)
    count += battle_pass(game)
    if params.get('mail', True):
        count += mail(game)
    game.home()
    return f'领了 {count} 次奖励' if count else '没有可领的奖励'
