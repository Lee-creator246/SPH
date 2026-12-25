"""上次停在牌局、旅馆、领奖页时，先妥当地离开，再回大世界。

能保存进度的就保存；已经打完、等着领奖的，按那个任务的设置领或跳过；做到一半又存不了的不动，留给用户。
"""
from __future__ import annotations

from typing import Any, Mapping

from .. import pages
from ..fighting import Fight
from ..game import Game, Stuck
from . import coffee, hotel, training, vine

OWNER = {'vine': 'vine', 'cafe': 'coffee', 'quit': 'coffee', 'hotel': 'hotel', 'battle': 'training', 'claim': 'training'}


def owner(page_id: str) -> str:
    """停在这一页，是哪个任务没做完。不是没做完的返回空串。"""
    if page_id in ('card_claim', 'hotel_week', 'hotel_tier', 'hotel_hall', 'vine_levels', 'vine_rival', 'cafe_levels'):
        return ''
    if page_id in ('battle_pause', 'trial_clear'):
        return 'training'
    return OWNER.get(page_id.split('_')[0], '')


def pause_out(game: Game, menu: str, button: str, name: str) -> None:
    """按 Esc 打开暂停菜单，点会保存进度的那个按钮。"""
    if game.where()[0] not in (menu, 'vine_quit'):
        game.until(lambda page: game.tap('esc'), lambda page: pages.recognize(page) == menu, f'暂停{name}')
    if game.where()[0] == menu:
        game.press_word(f'^{button}$', pages.KEEP, lambda page: pages.recognize(page) != menu, f'{name}保存进度', seconds=15.)
    if game.wait(lambda page: pages.recognize(page) == 'vine_quit' or pages.recognize(page) not in ('', menu), 4.) \
            and game.where()[0] == 'vine_quit':             # 「中途退出会保留当前进度，是否退出？」
        game.press_word('^确认$', (690, 405, 820, 450), lambda page: pages.recognize(page) != 'vine_quit', '确认中途退出', seconds=15.)
    game.ctx.note(f'{name}没做完，已保存进度离开')


def finish(game: Game, step: str, params: Mapping[str, Any], week: training.Week) -> None:
    """把 step 没做完的收好。结束时在大世界。"""
    now = game.where()[0]
    if now == 'world':
        return
    if step == 'vine':
        if now == 'vine_hint':
            game.hit(lambda p: p.one('^确定$', (555, 590, 724, 706)))
            now = game.wait_page(('vine_table', 'vine_play', 'vine_shop', 'vine_pause', 'vine_quit', 'vine_done', 'vine_last'), 5.) or game.where()[0]
        if now in ('vine_table', 'vine_play', 'vine_shop', 'vine_pause', 'vine_quit', 'vine_round'):
            pause_out(game, 'vine_pause', '暂时离开', '红藤牌局')
        elif now in ('vine_done', 'vine_last', 'vine_skip'):
            job = vine.Vine(game, rounds=0, claim=params.get('claim', False), budget=params.get('budget', vine.UNIT),
                            finish_only=True)
            job.run()
        else:
            game.home()
            return
    elif step == 'coffee' and now in ('cafe_pause', 'cafe_score', 'cafe_failed', 'cafe_bill', 'cafe_receipt', 'quit_cafe', 'cafe_end_ask'):
        if now == 'cafe_pause':
            game.press_word('^退出经营$', (50, 560, 260, 700), lambda page: pages.recognize(page) != 'cafe_pause', '退出咖啡经营', seconds=10.)
            now = game.wait_page(('cafe_end_ask', 'cafe_score', 'cafe_bill', 'cafe_failed', 'cafe_receipt', 'cafe_levels', 'quit_cafe', 'world'), 10.) or game.where()[0]
        if now == 'cafe_end_ask':
            coffee.confirm_end(game)
            now = game.wait_page(('cafe_score', 'cafe_bill', 'cafe_failed', 'cafe_receipt', 'cafe_levels'), 15.) or game.where()[0]
        if now not in ('quit_cafe', 'cafe_levels', 'world'):
            job = coffee.Coffee(game, params.get('mode', 'daily'), params.get('claim', True), 1, params.get('budget', 20))
            job.settle()
            if game.wait_page(('cafe_receipt', 'cafe_levels', 'world'), 15.) == 'cafe_receipt':
                game.press_word('^退出$', pages.LEFT, lambda page: pages.recognize(page) == 'cafe_levels', '回到咖啡菜单', seconds=10.)
        coffee.leave(game)
    elif step == 'hotel':
        if now == 'hotel_card':
            game.until(
                lambda p: game.click(p.one('点击空', (300, 520, 980, 720)) or (640, 640), p),
                lambda p: pages.recognize(p) != 'hotel_card',
                '关闭旅馆卡片弹窗', seconds=5.,
            )
            now = game.wait_page(('hotel_room', 'hotel_pick', 'hotel_shop', 'hotel_pause', 'hotel_done', 'hotel_incentive', 'world'), 4.) or game.where()[0]
        if now == 'world':
            return
        if now == 'hotel_incentive':
            raise Stuck('停在旅馆住宿激励页，请先手动决定是否领取')
        if now in ('hotel_shop', 'hotel_room', 'hotel_pause', 'hotel_pick'):
            if now == 'hotel_shop':
                game.until(lambda page: game.tap('esc'), lambda page: pages.recognize(page) in ('hotel_room', 'hotel_pause'), '退出旅馆商店', seconds=8.)
            elif now == 'hotel_pick':
                try:
                    game.until(lambda page: game.tap('esc'), lambda page: pages.recognize(page) == 'hotel_pause', '暂停旅馆', tries=2, seconds=3.)
                except Stuck:
                    raise Stuck('停在「旅馆选卡」，旅馆这一局还没打完，请先手动处理') from None
            pause_out(game, 'hotel_pause', '保留进度', '旅馆')
            hotel.out(game)
        elif now == 'hotel_done':
            game.press_word('^退出$', (430, 620, 640, 700), lambda page: pages.recognize(page) not in ('hotel_done', ''), '退房', seconds=30.)
            hotel.out(game)
        else:
            card = pages.BY_ID.get(now)
            raise Stuck(f'停在「{card.name}」，{card.hold or "还没做完"}' if card else '停在不认识的页面，没有乱点')
    elif step == 'training':
        if now == 'claim_energy':
            raise Stuck('停在历练领奖页，请先手动决定是否领奖')
        if now == 'battle_pause':
            game.press_word('^继续$', (50, 560, 200, 630), lambda p: pages.recognize(p) != 'battle_pause', '继续战斗')
            now = game.wait_page(('battle', 'world', 'trial_clear', 'trial_done', 'claim_energy'), 6.) or game.where()[0]
        if now == 'battle':
            game.ctx.note('当前在战斗中，等待战斗结束（最多 60 秒）')
            Fight(game, training.style_of(params)).run(seconds=60.)
            now = game.wait_page(('world', 'trial_clear', 'trial_done', 'claim_energy'), 5.) or game.where()[0]
        if now == 'claim_energy':
            raise Stuck('停在历练领奖页，请先手动决定是否领奖')
        if now == 'trial_clear':
            now = game.wait_page(('world', 'trial_done', 'claim_energy'), 4.) or now
            if now == 'claim_energy':
                raise Stuck('停在历练领奖页，请先手动决定是否领奖')
            if now == 'trial_clear':
                raise Stuck('停在历练完成页，请先手动决定是否领奖或退出')
        if now == 'world':
            return
    else:
        card = pages.BY_ID.get(now)
        raise Stuck(f'停在「{card.name}」，{card.hold or "还没做完"}' if card else '停在不认识的页面，没有乱点')
    game.home()
