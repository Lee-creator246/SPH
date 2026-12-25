"""做任务时用的「一双眼睛一双手」：看一眼、点一下、等到某一页。

三条规矩写在这里，每个任务都躲不开：
1. 点之前看到的画面必须够新，而且认得出是哪一页。
2. 点完一定等画面变成想要的样子，没变才再点，次数有上限。
3. 花真钱的按钮一律不点，写错了代码也点不下去。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Callable, Iterable

import numpy as np

from . import pages, window
from .canvas import Canvas
from .capture import Camera, NoPicture
from .hands import Hands, LostFocus
from .reading import FULL, Box, Page, Reader, Word

log = logging.getLogger('sph.game')

MONEY = re.compile(r'充值|支付|付款|购买等级|等级购买|购买行令|解锁行令|解锁付费|解锁「|真理的蓝图|[¥￥]\d|月卡购买|立即购买|补充体力|补充精力')


class Stopped(Exception):
    """用户按了停止。"""


class Stuck(Exception):
    """这一步做不下去了，文字给用户看。已经松开按键。"""


class Old(Exception):
    """看到的画面已经旧了，要重新看。"""


class NeedUser(Stuck):
    """要用户自己处理（登录、权限、窗口大小），后面的任务也不用做了。"""


class NoView(NeedUser):
    """看不到能用的画面。启动时很常见，平时说明游戏关了或窗口不对。"""


class Game:
    FRESH = 3.5             # 画面超过这么久就不能照着点（高负载下全图 OCR 可能超过 1.2 秒）
    AWAY = 30.              # 游戏不在前台，最多等多久
    SETTLE = .1             # 点完以后这么久的画面才算新的：截图送来的时间，比画出来晚几十毫秒

    def __init__(self, ctx, camera=None, hands: Hands | None = None, read=None, find: Callable[[], int] | None = None,
                 gate: Callable[[], object] = lambda: None, held: Callable[[], float] = lambda: 0., fit: Callable = Canvas.fit):
        self.ctx = ctx                      # contracts.RunContext：停止、进度
        self.camera = camera or Camera()
        self.hands = hands or Hands()
        self.hands.sleep = self.pause_for
        self.read = read or Reader()
        self.find = find or window.find_game
        self.gate = gate                    # 用户点了「暂停」就停在这里
        self.held = held                    # 一共暂停了多少秒
        self.fit = fit                      # 窗口怎么换算成 1280×720
        self.hwnd = 0
        self.canvas: Canvas | None = None
        self.last_act = 0.                  # 上次点击、按键的时间
        self.polite = False                 # 用户也在玩：不把游戏抢到前台，切走了就算这一下没做
        self.monthly = True                 # 弹出小月卡时要不要自动领
        self.seen: Page | None = None       # 最近看到的画面，出错时留一张用
        self.facts: dict = {}               # 顺便看到的，比如旅馆这周多少分
        self.brushed: dict[str, int] = {}   # 断线、邀请、公告各关过几次
        self.spent: dict[str, int] = {}     # 已经花掉的：体力 energy、空闲行程 leisure、银币 coins……
        self.pending: dict[str, int] = {}   # 点了领取、还没看到结果的
        self.earlier: dict[str, int] = {}   # 今天早些时候这个任务已经花掉的
        self.on_spend: Callable[[], object] = lambda: None
        self.on_pause: list = []            # 用户点「暂停」、脚本停住以前要做的事
        self.archive = None                 # 可选的未知页面存档器，未设时用全局默认

    def _archive_unknown(self, page: Page, step: str = '') -> None:
        """只读存档不认识的页面，绝不改变点击或安全逻辑，出错也不影响任务。"""
        try:
            if self.archive is not None:
                self.archive.save(page, step=step)
            else:
                from dragon.unknown_archive import record
                record(page, step=step)
        except Exception:
            pass

    def clock(self) -> float:
        """算期限用的时间，暂停的时候不走。"""
        return time.monotonic() - self.held()

    # ---- 看 ----
    def check(self) -> None:
        if self.ctx.stop.is_set():
            self.hands.release()
            raise Stopped
        self.gate()
        if self.ctx.stop.is_set():          # 暂停的时候按了停止
            raise Stopped

    def pause_for(self, seconds: float) -> None:
        if self.ctx.wait(seconds):
            self.hands.release()
            raise Stopped

    def look(self, patience: float = 12.) -> Page:
        """上次动手以后的新画面。"""
        image, at = self.shoot(self.last_act and self.last_act + self.SETTLE, patience)
        page = Page(self.canvas.shrink(image), self.read, at)
        page.full = self.canvas.cut(image)
        self.seen = page
        return page

    def shoot(self, newer_than: float = 0., patience: float = 12.) -> tuple[np.ndarray, float]:
        """原样大小的画面和它的时间。newer_than 是 0 时马上给最新的一张，抢时机的小游戏用。"""
        end, why = self.clock() + patience, '没找到游戏窗口'
        while True:
            self.check()
            if not self.hwnd or self.find() != self.hwnd:
                self.hwnd = self.find()
                if self.hwnd and window.WINDOWS and window.out_of_reach(self.hwnd):
                    self.hands.release()
                    raise NeedUser('游戏是用管理员权限打开的，请也用管理员权限打开 SPH')
            if self.hwnd:
                try:
                    image, at = self.camera.shoot(self.hwnd, newer_than)
                    self.canvas = self.fit(image)
                    return image, at
                except NoPicture as error:
                    why = str(error)
                    self.show(only_minimized=True)
                except ValueError as error:                 # 窗口大小不对，等也没用
                    self.hands.release()
                    raise NoView(str(error)) from None
            if self.clock() > end:
                self.hands.release()
                raise NoView(why)
            self.pause_for(.3)

    def where(self) -> tuple[str, Page]:
        page = self.look()
        return pages.recognize(page), page

    def wait(self, test: Callable[[Page], object], seconds: float = 8., every: float = .25):
        """等到 test 成立，返回它的结果；等不到返回 None。"""
        end = self.clock() + seconds
        while True:
            got = test(self.look())
            if got:
                return got
            if self.brush(self.seen):
                end += 8                        # 重连、关弹窗花掉的时间不算
            if self.clock() > end:
                return None
            self.pause_for(every)

    def brush(self, page: Page) -> bool:
        """游戏自己弹出来的断线、邀请、公告：确认连续两帧仍在再点重试、拒绝、关闭。点了返回 True。"""
        for name, (button, most) in pages.INTRUDERS.items():
            card = pages.BY_ID[name]
            if not pages.matches(card, page):
                continue
            if self.brushed.get(name, 0) >= most:
                if name == 'net_lost':
                    raise NeedUser(f'弹出了{card.name}，重试 {most} 次后仍未恢复')
                continue
            box = next((b for pat, b in card.need if pat == button), FULL)
            if page.one(button, box) is None:
                continue
            self.pause_for(.2)
            again = self.look()
            if not pages.matches(card, again):
                return False
            word = again.one(button, box)
            if word is None:
                return False
            try:
                self.click(word, again)
            except (Old, Stuck):
                continue
            self.brushed[name] = self.brushed.get(name, 0) + 1
            self.ctx.note(f'弹出了{card.name}，点了「{word.text}」')
            return True
        return False

    def wait_page(self, ids: str | Iterable[str], seconds: float = 8.) -> str:
        ids = {ids} if isinstance(ids, str) else set(ids)
        return self.wait(lambda page: (now := pages.recognize(page)) in ids and now, seconds) or ''

    # ---- 动 ----
    def _act(self, move: Callable[[], None]) -> None:
        """游戏不在前台就切过去；用户正在用别的窗口时等一会儿。"""
        end = self.clock() + self.AWAY
        last_focus = ''
        while True:
            self.check()
            try:
                move()
                self.last_act = time.monotonic()
                return
            except Old as error:
                if last_focus and not str(error):
                    raise Old(last_focus) from None
                raise
            except LostFocus as error:
                if self.polite:
                    raise Old from None
                reason = str(error)
                if reason != last_focus:
                    log.warning('等待操作：%s', reason)
                    last_focus = reason
                if self.clock() > end:
                    raise Stuck(f'{error}，等了 {self.AWAY:.0f} 秒还是不行') from None
                self.pause_for(.5)
                self.show()

    def show(self, only_minimized: bool = False) -> None:
        """把游戏切到前台。最小化时系统不画它，截不到图。"""
        if window.WINDOWS and self.hwnd and not self.polite and (not only_minimized or window.minimized(self.hwnd)):
            window.bring_front(self.hwnd)

    def click(self, target: Word | tuple[int, int], page: Page) -> None:
        """page 是看到 target 的那张画面：太旧就不点，由调用的人重新看。"""
        if isinstance(target, Word):
            near = [target]
            x, y = target.x, target.y
        else:
            x, y = target
            near = [w for w in page.words if w.box[0] - 6 <= x <= w.box[2] + 6 and w.box[1] - 6 <= y <= w.box[3] + 6]
        if any(MONEY.search(word.text) for word in near):
            raise Stuck('这个按钮要花真钱，没有点')
        if time.monotonic() - page.at > self.FRESH:
            raise Old
        spot = self.canvas.to_window(x, y)

        def move() -> None:
            if time.monotonic() - page.at > self.FRESH:
                raise Old
            self.hands.click(self.hwnd, *spot)
        self._act(move)

    def hit(self, pick: Callable[[Page], Word | tuple[int, int] | None], tries: int = 6) -> bool:
        """看一眼，点 pick 挑出来的地方，只点一次。没挑出来返回 False。画面旧了自动重看。"""
        stale = 0
        lost_since: float | None = None
        last_focus = ''
        while True:
            page = self.look()
            target = pick(page)
            if target is None:
                return False
            try:
                self.click(target, page)
                return True
            except Old as error:
                if why := str(error):
                    if lost_since is None:
                        lost_since = self.clock()
                    if why != last_focus:
                        last_focus = why
                        self.ctx.note(f'等待操作：{why}')
                    if self.clock() - lost_since >= self.AWAY:
                        log.warning('点击因焦点问题超时：%s', why)
                        raise Stuck(f'{why}，等了 {self.AWAY:.0f} 秒还是不行') from None
                    continue
                stale += 1
                if stale >= tries:
                    raise Stuck('电脑太忙，识别跟不上画面') from None

    def tap(self, key: str, hold: float | None = None) -> None:
        self._act(lambda: self.hands.tap(self.hwnd, key, hold))

    def turn(self, dx: int, dy: int = 0, whole: bool = False) -> None:
        self._act(lambda: self.hands.turn(self.hwnd, dx, dy, whole))

    def keep(self, name: str) -> None:
        """按住不放。按着的时候也能看画面，不用等新的一张。"""
        if not self.hands.holding(name) or not self.hands.port.ready(self.hwnd):
            self._act(lambda: self.hands.keep(self.hwnd, name))

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        """按住左键从 start 拖到 end。"""
        if self.canvas is None:
            self.look()
        spots = self.canvas.to_window(*start), self.canvas.to_window(*end)
        self._act(lambda: self.hands.drag(self.hwnd, *spots))

    # ---- 花掉的东西 ----
    def promise(self, kind: str, amount: int) -> None:
        """马上要点的这一下会花 amount。看到结果以前出了错，就不自动重来，免得多花一次。"""
        self.pending[kind] = amount

    def paid(self, kind: str, amount: int | None = None) -> None:
        """看到结果了，记下来。"""
        due = self.pending.pop(kind, 0)
        self.spent[kind] = self.spent.get(kind, 0) + (due if amount is None else amount)
        self.on_spend()

    def scroll(self, spot: tuple[int, int], notches: int) -> None:
        """把鼠标放到 spot 再滚。负数往下。"""
        if self.canvas is None:
            self.look()
        x, y = self.canvas.to_window(*spot)
        self._act(lambda: self.hands.wheel(self.hwnd, notches, x, y))

    def until(self, act: Callable[[Page], object], done: Callable[[Page], object], what: str,
              tries: int = 3, seconds: float = 5.):
        """做一下，等 done 成立；没成再做，最多 tries 次。act 返回 False 表示现在还不能做，只等不算次数。

        每次都先看 done，所以上一次其实点成了、只是画面慢，不会再点一次。
        """
        waits, count, old_count = 0, 0, 0
        lost_since: float | None = None
        while True:
            page = self.look()
            if got := done(page):
                return got
            if count >= tries or waits > 40:
                reason = f'count={count}/{tries}' if count >= tries else f'waits={waits}>40'
                log.warning('%s没有成功（%s，old_count=%d）', what, reason, old_count)
                raise Stuck(f'{what}没有成功')
            try:
                if act(page) is False:
                    lost_since = None
                    if self.brush(page):
                        continue
                    waits += 1
                    self.pause_for(.25)
                    continue
            except Old as error:            # 识字花太久或等焦点期间画面旧了，换一张新的再点
                waits += 1
                old_count += 1
                if why := str(error):
                    if lost_since is None:
                        lost_since = self.clock()
                    elif self.clock() - lost_since >= self.AWAY:
                        log.warning('%s因焦点问题超时：%s', what, why)
                        raise Stuck(f'{why}，等了 {self.AWAY:.0f} 秒还是不行') from None
                continue
            lost_since = None
            count += 1
            if got := self.wait(done, seconds):
                return got

    def press_word(self, pattern: str, box: Box, done: Callable[[Page], object], what: str, **how):
        """点一处文字，直到 done 成立。"""
        def act(page: Page):
            word = page.one(pattern, box)
            if word is None:
                return False
            self.click(word, page)
        return self.until(act, done, what, **how)

    # ---- 常走的路 ----
    def clear(self, page_id: str, page: Page) -> bool:
        """关掉挡路的弹窗。只处理认识的，不认识的不碰。"""
        if page_id in pages.INTRUDERS:
            return self.brush(page)
        if page_id == 'gained':
            word = page.one('点击空白|点击空处|点击任意处|点击屏幕', (300, 520, 980, 720))
            self.click(word if word else (640, 670), page)
        elif page_id == 'pass_up':
            word = page.one('点击空白|点击空处|点击任意处|点击屏幕|确认', (300, 420, 980, 720))
            self.click(word if word else (640, 670), page)
        elif page_id == 'card_claim':
            if not self.monthly:
                raise NeedUser('停在小月卡领取页，设置里关了自动领取')
            word = page.one('点击领取', (420, 520, 860, 700))
            if word is None:
                return False
            self.click(word, page)
        elif page_id == 'quit_cafe':
            self.click(page.one('^(退出|确认|确定)$', (640, 390, 900, 460)) or (755, 423), page)
        elif page_id == 'trial_done':
            word = page.one('^确认$', (520, 620, 760, 700)) or page.one('^退出历练$', (300, 580, 980, 710))
            if word is None:
                return False
            self.click(word, page)
        elif page_id in ('gift_ask', 'gift_visitor', 'gift_bag'):       # 这几页按 Esc 不一定有用
            word = page.one('^取消$', (440, 400, 610, 450)) if page_id == 'gift_ask' else \
                page.one('^离开$', (880, 430, 1080, 500)) if page_id == 'gift_visitor' else (1231, 41)
            if word is None:
                return False
            self.click(word, page)
        elif page_id == 'hotel_week':
            self.click((640, 577), page)
        elif page_id in ('hotel_hall', 'hotel_tier'):
            self.click((1236, 41), page)
        elif page_id == 'vine_hint':
            word = page.one('^确定$', (555, 590, 724, 706))
            if word is None:
                return False
            self.click(word, page)
        elif page_id == 'cafe_score':
            word = page.one('点击空白|点击空处|点击任意处|点击屏幕', (300, 420, 980, 720))
            self.click(word if word else (640, 593), page)
        else:
            return False
        return True

    def home(self, seconds: float = 45.) -> None:
        """回到大世界。认识的页面按 Esc 退；连续几眼都认不出就尝试安全退出，有上限不乱点。"""
        end, lost, blind = self.clock() + seconds, 0, 0
        same_esc, esc_gist, tried_back = 0, '', False
        last_page: Page | None = None
        while self.clock() < end:
            now, page = self.where()
            last_page = page
            if now == 'world':
                return
            if now == 'title':
                raise NeedUser('游戏还停在标题页，没有进入大世界')
            if now in ('login', 'updated', 'review'):
                raise NeedUser(f'游戏停在「{pages.BY_ID[now].name}」')
            if now and pages.BY_ID[now].hold:
                raise Stuck(f'停在「{pages.BY_ID[now].name}」，{pages.BY_ID[now].hold}')
            if now == 'loading':
                self.pause_for(1.)
                continue
            try:
                if not self.clear(now, page):
                    if now in pages.INTRUDERS:
                        raise Stuck(f'弹出了{pages.BY_ID[now].name}，点了多次还是没有关掉')
                    if now:
                        self.tap('esc')
                        lost = same_esc = 0
                        esc_gist, tried_back = '', False
                    else:
                        lost += 1
                        if lost < 3:        # 多半是切换动画，再看几眼
                            self.pause_for(.5)
                            continue
                        self._archive_unknown(page, 'home')
                        if blind >= 6:
                            break
                        safe_words = not any(MONEY.search(w.text) for w in page.words)
                        gist = page.gist(8)
                        blank = page.one('点击空白|点击空处|点击任意处|点击屏幕') if safe_words else None
                        if blank is not None:
                            self.click(blank, page)
                            blind, lost, same_esc = blind + 1, 0, 0
                            esc_gist, tried_back = '', False
                        elif same_esc >= 2 and gist and gist == esc_gist and not tried_back and safe_words \
                                and (back := page.one('^(返回|关闭|离开)$')) is not None:
                            self.click(back, page)
                            blind, lost, same_esc, tried_back = blind + 1, 0, 0, True
                        else:
                            self.tap('esc')
                            if gist and gist == esc_gist:
                                same_esc += 1
                            else:
                                esc_gist, same_esc, tried_back = gist, 1, False
                            blind, lost = blind + 1, 0
                else:
                    lost = same_esc = 0
                    esc_gist, tried_back = '', False
            except Old:
                continue
            self.pause_for(1.)
        summary = ''
        if last_page is not None:
            if joined := last_page.gist(8):
                log.warning('没能回到大世界，可见文字：%s', joined)
                summary = f'，画面文字：{joined[:80]}'
        raise Stuck(f'没能回到大世界{summary}')

    def menu(self) -> None:
        """在大世界按 Esc 打开主菜单。"""
        if self.where()[0] == 'menu':
            return
        self.home()
        self.until(lambda page: self.tap('esc'), lambda page: pages.recognize(page) == 'menu', '打开主菜单')

    def enter(self, page_id: str, pattern: str, box: Box) -> None:
        """从主菜单进某一页。"""
        if self.where()[0] == page_id:
            return
        self.menu()
        self.press_word(pattern, box, lambda page: pages.recognize(page) == page_id,
                        f'打开「{pages.BY_ID[page_id].name}」', seconds=7.)

