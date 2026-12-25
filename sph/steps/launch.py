"""启动游戏：打开官方启动器，点「开始游戏」，一路等到大世界。

启动器上的用词、更新后要重启游戏的处理，参考 YXHXianYu/MaaSP 的 agent/pretask_launch.py 和
assets/resource/pipeline/common.json（MIT，Copyright (c) 2024 MaaXYZ）。流程和判断是自己写的。
"""
from __future__ import annotations

import time

from .. import install, pages, window
from ..canvas import Canvas
from ..capture import Camera
from ..game import Game, NeedUser, NoView, Old
from ..reading import Box, Page

LOWER: Box = (0, 430, 1280, 720)        # 启动器下半边：开始按钮、下载进度
LOGIN = '扫码登录|手机号登录|一键登录|账号登录|获取验证码|短信验证码'


class Desk:
    """电脑上的事：窗口在不在、打开启动器。测试时换成假的。"""

    def __init__(self, chosen: str = ''):
        self.chosen = chosen

    game = staticmethod(window.find_game)
    games = staticmethod(window.game_windows)
    launcher = staticmethod(window.find_launcher)
    modal = staticmethod(window.find_launcher_modal)

    def open_launcher(self) -> None:
        path = install.find(self.chosen)
        if path is None:
            raise NeedUser('没找到官方启动器，请在设置里选一下它的位置')
        try:
            install.start(path)
        except OSError:
            raise NeedUser('启动器没有打开（可能在权限提示里点了「否」）') from None

    def view(self, game: Game) -> Game:
        """看启动器用的那双眼睛，手还是同一双。"""
        return Game(game.ctx, Camera(), game.hands, game.read, self.launcher,
                    gate=game.gate, held=game.held, fit=Canvas.whole)

    def modal_view(self, game: Game, hwnd: int) -> Game:
        """看启动器独立子提示框用的眼睛。"""
        return Game(game.ctx, Camera(), game.hands, game.read, lambda: hwnd,
                    gate=game.gate, held=game.held, fit=Canvas.whole)

    def reachable(self, hwnd: int) -> bool:
        return not (window.WINDOWS and window.out_of_reach(hwnd))


class Patience:
    """一直没有进展多久就放弃。下载、登录这种看得见在进行的不算。"""

    def __init__(self, seconds: float, clock=time.monotonic):
        self.seconds, self.clock = seconds, clock
        self.renew()

    def renew(self) -> None:
        self.end = self.clock() + self.seconds

    @property
    def over(self) -> bool:
        return self.clock() > self.end


class Launch:
    QUIET = 120.            # 启动器、游戏连续多久没有进展就停下来找用户
    LOGIN = 600.            # 等用户登录多久
    RESTART = 300.          # 更新后点完确认，等旧客户端退出/重启多久
    BLINK = 1.              # 每次看完歇多久
    CALM = 8.               # 进了大世界还要再看这么久：小月卡会晚几秒才弹出来
    CARD_SETTLE = 1.2       # 小月卡弹窗出来后稍等动画稳住再点
    AGAIN = 12.             # 点过以后，多久没反应才再点一次

    def __init__(self, game: Game, desk: Desk, monthly: bool = True):
        self.game, self.desk, self.monthly = game, desk, monthly
        self.said = ''
        self.clicked: dict[str, tuple[int, float]] = {}      # 哪个按钮点过几次、上次什么时候

    def say(self, text: str) -> None:
        if text != self.said:
            self.said = text
            self.game.ctx.note(text)

    def _has_any_game(self) -> bool:
        if self.desk.game():
            return True
        games = getattr(self.desk, 'games', None)
        return bool(games and games())

    def press(self, view: Game, name: str, target, page: Page, most: int) -> bool:
        """点一下。刚点过就先等着；点够次数还在，说明点不动。"""
        now = self.game.clock()
        count, last = self.clicked.get(name, (0, -1e9))
        if now - last < self.AGAIN:
            return False
        if count >= most:
            raise NeedUser(f'「{name}」点了 {count} 次都没有反应，请看一眼')
        try:
            view.click(target, page)
        except Old:
            return False
        self.clicked[name] = count + 1, self.game.clock()
        return True

    def dismiss_modal(self, mhwnd: int) -> bool:
        """检查并关掉启动器弹出的独立子提示框（如 -25 获取配置异常）。"""
        make = getattr(self.desk, 'modal_view', None)
        if make is None:
            return False
        mview = make(self.game, mhwnd)
        try:
            mpage = mview.look(2.)
        except NoView:
            return False
        else:
            if mpage.has('获取配置异常|网络异常|网络错误|请稍后重试') and (word := mpage.one('^(好的|确定|确认|重试)$')):
                self.press(mview, word.text, word, mpage, 3)
                return True
            return False
        finally:
            mview.camera.close()

    # ---- 启动器 ----
    def through_launcher(self) -> None:
        """从启动器打开游戏，直到游戏窗口出现。"""
        if not self.desk.launcher():
            self.say('打开官方启动器')
            self.desk.open_launcher()
        view = self.desk.view(self.game)
        idle, login, opened = Patience(self.QUIET, self.game.clock), Patience(self.LOGIN, self.game.clock), 1
        try:
            while not self.desk.game():
                self.game.check()
                if self._has_any_game():            # 多个游戏窗口（例如旧客户端还在退出），先等它退完
                    idle.renew()
                    self.game.pause_for(self.BLINK)
                    continue
                if idle.over:
                    if self.clicked.get('开始游戏') or opened >= 2:
                        raise NeedUser('启动器没有把游戏打开，请看一眼启动器')
                    self.desk.open_launcher()       # 可能缩在托盘里，再叫一次
                    opened += 1
                    idle.renew()
                if hwnd := self.desk.launcher():
                    if not self.desk.reachable(hwnd):
                        raise NeedUser('启动器是用管理员权限打开的，请也用管理员权限打开 SPH')
                    modal_fn = getattr(self.desk, 'modal', None)
                    if modal_fn and (mhwnd := modal_fn(hwnd)) and self.dismiss_modal(mhwnd):
                        self.game.pause_for(self.BLINK)
                        continue
                    state = self.one_look(view)
                    if state != 'login':
                        login.renew()
                    elif login.over:
                        raise NeedUser('启动器在等登录')
                    if state in ('busy', 'login'):
                        idle.renew()
                self.game.pause_for(self.BLINK)
        finally:
            if view.seen is not None:
                self.game.seen = view.seen
            view.camera.close()

    def one_look(self, view: Game) -> str:
        try:
            page = view.look(2.)
        except NoView:
            return ''
        if not self.desk.reachable(view.hwnd):
            raise NeedUser('启动器是用管理员权限打开的，请也用管理员权限打开 SPH')
        if page.has(LOGIN):
            self.say('启动器要登录，请手动登录，登录后会自动继续')
            return 'login'
        # 网络出错的提示盖在最上面，它的按钮和错误文字都看到才点
        if page.has('获取配置异常|网络异常|网络错误|请稍后重试') and (word := page.one('^(好的|重试)$')):
            self.press(view, word.text, word, page, 3)
            return ''
        if page.has('下载中|正在下载|解压中|校验中|更新中|安装中', LOWER):
            self.say('启动器正在更新游戏，等它做完')
            return 'busy'
        if page.has('游戏中|运行中|启动中', LOWER):
            self.say('启动器已经在打开游戏')
            return ''
        if word := page.one('^(开始|启动)游戏$', LOWER):
            if self.press(view, '开始游戏', word, page, 3):
                self.say('已点「开始游戏」，等游戏出现')
                return 'busy'
        elif word := page.one('^(立即更新|更新游戏|更新)$', LOWER):
            if self.press(view, '更新游戏', word, page, 3):
                self.say('游戏有更新，已点「更新」')
                return 'busy'
        elif page.has('^(获取游戏|安装游戏|立即安装|下载游戏)$', LOWER):
            raise NeedUser('启动器里还没有装游戏，请先装好')
        return ''

    # ---- 游戏 ----
    def into_world(self, already: bool = False) -> bool:
        """从标题页走到大世界。返回 False 表示游戏更新完关掉了，要重新打开。"""
        from . import leaving
        game = self.game
        idle, login, calm = Patience(self.QUIET, game.clock), Patience(self.LOGIN, game.clock), Patience(self.CALM, game.clock)
        restart_wait = Patience(self.RESTART, game.clock)
        before, restarting, old_hwnd, trouble, unknown = None, False, 0, '', 0
        while True:
            game.check()
            hwnd = self.desk.game()
            if not hwnd:
                if restarting:
                    if self._has_any_game():        # 新旧客户端短暂并存，等旧的退完
                        if restart_wait.over:
                            raise NeedUser('游戏更新后一直没有完成重启，请手动处理')
                        game.pause_for(self.BLINK)
                        continue
                    return False
                if idle.over:
                    raise NeedUser('游戏窗口不见了')
                game.pause_for(self.BLINK)
                continue
            if restarting and old_hwnd and hwnd != old_hwnd:
                restarting, old_hwnd = False, 0
                self.clicked.clear()
                idle.renew()
            if not self.desk.reachable(hwnd):
                raise NeedUser('游戏是用管理员权限打开的，请也用管理员权限打开 SPH')
            try:
                page = game.look(2.)
                now = pages.recognize(page)
            except NoView as error:             # 刚打开时黑屏、窗口还没到正常大小，都正常
                trouble = str(error)
                unknown = 0
                if restarting:
                    if restart_wait.over:
                        raise NeedUser('游戏更新后一直没有完成重启，请手动处理') from None
                elif idle.over:
                    raise NeedUser(trouble) from None
                game.pause_for(self.BLINK)
                continue
            unknown = 0 if now else unknown + 1
            changed = now != before
            if changed:
                before = now
                if now:                         # 换到了另一个认识的页面，算有进展
                    idle.renew()
                calm.renew()
            if now != 'login':
                login.renew()
            if now == 'world':
                if calm.over:
                    return True
            elif now in pages.INTRUDERS:
                game.brush(page)
            elif now == 'review':
                raise NeedUser('游戏弹出了协议或错误提示，请手动处理')
            elif now == 'title':
                self.say('在标题页，点击进入')
                self.press(game, '标题页', (640, 520), page, 8)
            elif now == 'loading':
                self.say('游戏正在加载')
                if page.has('编译着色器|下载|解压|校验|检查'):      # 这些可能要很久
                    idle.renew()
            elif now == 'login':
                self.say('游戏要登录，请手动登录，登录后会自动继续')
                idle.renew()
                if login.over:
                    raise NeedUser('游戏在等登录')
            elif now == 'updated':
                self.say('游戏更新完，要重新打开')
                if not restarting:
                    if (word := page.one('^确认$', (560, 440, 720, 510))) is not None:
                        if self.press(game, '确认重启', word, page, 1):
                            restarting = True
                            old_hwnd = hwnd
                            restart_wait.renew()
                else:
                    idle.renew()
                    if restart_wait.over:
                        raise NeedUser('游戏更新后一直没有完成重启，请手动处理')
            elif now == 'card_claim':
                if not self.monthly:
                    raise NeedUser('停在小月卡领取页，设置里关了自动领取')
                self.say('领取小月卡')
                if changed:
                    game.pause_for(self.CARD_SETTLE)
                    continue
                if (word := page.one('点击领取', (420, 520, 860, 700))) is not None:
                    self.press(game, '小月卡', word, page, 6)
            elif now == 'gained':
                if not self.monthly:
                    raise NeedUser('停在小月卡奖励页，设置里关了自动领取')
                if (word := page.one('点击空白|点击空处|点击任意处|点击屏幕', (300, 520, 980, 720))) is not None:
                    self.press(game, '关闭奖励', word, page, 6)
            elif now:                           # 游戏本来就开着，停在别的页面
                if already and leaving.owner(now):
                    return True
                game.home()
            elif unknown >= 3:
                game._archive_unknown(page, 'launch')
                if already and not restarting:
                    unknown = 0
                    game.home()
                    idle.renew()
                    calm.renew()
                    before = None
                    continue
            if restarting:
                idle.renew()
                if restart_wait.over:
                    raise NeedUser('游戏更新后一直没有完成重启，请手动处理')
            if idle.over:
                raise NeedUser('进游戏时停在不认识的画面，请看一眼')
            game.pause_for(self.BLINK)

    def run(self) -> str:
        for _ in range(3):                      # 更新后可能要重开，最多两次
            if not self.desk.game() and self._has_any_game():
                wait = Patience(30., self.game.clock)
                while not self.desk.game() and self._has_any_game() and not wait.over:
                    self.game.pause_for(self.BLINK)
            already = bool(self.desk.game())
            if already:
                self.game.hwnd = self.desk.game()
                self.game.show()
            else:
                self.through_launcher()
                if hwnd := self.desk.game():
                    self.game.hwnd = hwnd
                    self.game.show()
            self.clicked.clear()
            if self.into_world(already):
                return '游戏已经开着，在大世界' if already else '已进入大世界'
            self.game.hwnd = 0
            # 有时游戏会自己重开，先等一会儿
            wait = Patience(15., self.game.clock)
            while not self.desk.game() and not wait.over:
                self.game.pause_for(self.BLINK)
        raise NeedUser('游戏反复要求重启，请手动打开一次')


def run(game: Game, launcher: str = '', monthly: bool = True, desk: Desk | None = None) -> str:
    return Launch(game, desk or Desk(launcher), monthly).run()
