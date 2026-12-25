"""房产派遣：收地产收益，再用「一键协助」领取并重新派遣。

入口、页名和收益按钮的位置参考 YXHXianYu/MaaSP 的 assets/resource/pipeline/estate.json
（MIT，Copyright (c) 2024 MaaXYZ）。协助部分它标着没有实机验证，这里也一样。
"""
from __future__ import annotations

import re

from .. import pages
from ..game import Game, Stuck
from ..reading import Box, Page
from .rewards import close_gains

INCOME: Box = (150, 50, 330, 105)
INCOME_SPOT = 237, 76                           # INCOME 区域中心，点这里收地产收益
ASSIST: Box = (1000, 70, 1280, 180)             # 右上角「1/3」或「协助完成,可领取奖励」提示
ASSIST_BTN = 1225, 110                          # 右上角圆形协助按钮本身（提示气泡不可点）
ONE_KEY: Box = (360, 500, 1280, 710)
ASSIST_LIST: Box = (200, 140, 1260, 700)
ROSTER: Box = (120, 170, 720, 620)
DANGER = re.compile('加速|提前结束|召回|刷新')
AUTO_PICK = '^(一键选择|快速选择|自动选择|推荐选择|推荐配置)$'
CONFIRM_SEND = '^(开始协助|确认派遣|开始派遣|确认协助|派遣|确认)$'


def open_estate(game: Game) -> None:
    game.enter('estate', '地产', (850, 340, 960, 430))


def income(game: Game) -> bool:
    if not game.wait(lambda p: p.has('当前可领取|可领取收益', INCOME), 2.):
        return False
    game.hit(lambda p: INCOME_SPOT if p.has('当前可领取|可领取收益', INCOME) else None)
    got = game.wait(lambda p: pages.recognize(p) == 'gained' or p.has('古董币', (900, 180, 1280, 420)), 3.)
    if not got:                                 # 收益是 0 时点了没反应
        return False
    if game.where()[0] == 'gained':
        close_gains(game, 'estate')
    return True


def _has_free_slot(page: Page) -> bool:
    word = page.one(r'^\d+/\d+$', ASSIST)
    if not word:
        return False
    m = re.match(r'^(\d+)/(\d+)$', word.text)
    return bool(m and int(m[1]) < int(m[2]))


def _manual_dispatch(game: Game) -> bool:
    """没有一键协助按钮时，点「前往协助」手动选人并确认派遣，绝不碰加速/召回/刷新。"""
    entries = [w for w in game.look().all('^前往协助$', ASSIST_LIST) if not DANGER.search(w.text)]
    if not entries:
        return False
    first = entries[0]
    if not game.hit(lambda p: next((w for w in p.all('^前往协助$', ASSIST_LIST) if abs(w.y - first.y) < 30), None)):
        return False
    if not game.wait(lambda p: p.has(CONFIRM_SEND, ONE_KEY) or p.has(AUTO_PICK, ONE_KEY) or not p.has('^前往协助$', ASSIST_LIST), 3.):
        return False
    page = game.look()
    if pick := page.one(AUTO_PICK, ONE_KEY):
        if not DANGER.search(pick.text):
            game.hit(lambda p: p.one(AUTO_PICK, ONE_KEY))
            game.pause_for(.4)
    else:
        # 挑不带「协助中/派遣中」及危险字样的可用角色卡片点一下
        busy_ys = [w.y for w in page.all('协助中|派遣中|忙碌', ROSTER)]
        candidates = [w for w in page.all('.', ROSTER)
                      if not DANGER.search(w.text) and not re.search('协助中|派遣中|忙碌|总览|报告', w.text)
                      and all(abs(w.y - by) > 36 for by in busy_ys)]
        picked = 0
        for cand in candidates:
            if picked >= 2:
                break
            if game.hit(lambda p, c=cand: (c.x, c.y)):
                picked += 1
                game.pause_for(.25)
    confirm = game.wait(lambda p: p.one(CONFIRM_SEND, ONE_KEY), 2.)
    if not confirm or DANGER.search(confirm.text):
        return False
    game.press_word(f'^{re.escape(confirm.text)}$', ONE_KEY,
                    lambda p, old=confirm.text: pages.recognize(p) == 'gained' or p.one(f'^{re.escape(old)}$', ONE_KEY) is None,
                    confirm.text)
    if game.where()[0] == 'gained':
        close_gains(game)
    return True


def dispatch(game: Game) -> bool:
    """点右上角协助按钮，领完报告或一键协助（无一键时走「前往协助」）。看到「召回」不动。"""
    def open_assist() -> None:
        def target(p):
            if word := p.one(r'^\d+/\d+$', ASSIST):
                return word
            return ASSIST_BTN if p.has('协助完成', ASSIST) else None
        if not game.wait(target, 3.):
            raise Stuck('没找到派遣入口')
        game.until(lambda p: game.click(spot, p) if (spot := target(p)) else False,
                   lambda p: pages.recognize(p) == 'estate_report' or p.has('协助(总览|报告)|城中协助'), '打开协助')

    open_assist()
    done, reopened = False, 0
    in_progress = False
    primary = '^(再次协助|一键协助|一键领取|全部领取|再次派遣|一键派遣)$'
    for _ in range(6):                          # 先领报告、再重新派遣，最多几下
        found = game.wait(
            lambda p: p.one(primary, ONE_KEY)
            or (p.one('^确认$', ONE_KEY) if pages.recognize(p) == 'estate_report' or p.has('协助报告') else None),
            2.5,
        )
        if not found:
            page = game.look()
            if page.has('召回|协助中|派遣中|进行中', ONE_KEY) or page.has('协助中|派遣中', ASSIST_LIST):
                in_progress = True
            # 领完协助报告如果自动退回地产主界面且还有空位（如 0/N、1/3、2/3），再点一次进协助总览派遣
            if done and reopened < 2 and (_has_free_slot(page) or page.has('协助完成', ASSIST)):
                reopened += 1
                open_assist()
                continue
            if _manual_dispatch(game):
                done = True
                continue
            break
        if DANGER.search(found.text):
            if '召回' in found.text:
                in_progress = True
            break
        game.press_word(f'^{re.escape(found.text)}$', ONE_KEY,
                        lambda p, old=found.text: pages.recognize(p) == 'gained'
                        or p.one(f'^{re.escape(old)}$', ONE_KEY) is None,
                        found.text)
        done = True
        if game.where()[0] == 'gained':
            close_gains(game)
    if not in_progress:
        last = game.seen
        if last is not None and (last.has('召回|协助中|派遣中|进行中', ONE_KEY) or last.has('协助中|派遣中', ASSIST_LIST)):
            in_progress = True
    game.facts['estate_in_progress'] = in_progress
    return done


def run(game: Game, params) -> str:
    open_estate(game)
    got = income(game)
    sent = dispatch(game)
    in_progress = bool(game.facts.get('estate_in_progress', False))
    if hasattr(game.ctx, 'observe'):
        game.ctx.observe('estate', estate_in_progress=in_progress)
    if in_progress and hasattr(game.ctx, 'mark_partial'):
        game.ctx.mark_partial('estate', '协助仍在进行中，稍后再收', {'estate_in_progress': True})
    game.home()
    return '，'.join(('已收地产收益' if got else '没有可收的收益', '已重新派遣' if sent else '不用重新派遣'))
