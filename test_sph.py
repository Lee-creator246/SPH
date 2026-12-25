"""sph 的离线测试：假游戏、假鼠标，不打开真游戏，也不需要 Windows。"""
from collections import Counter
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

import numpy as np

from dragon.contracts import RunContext, Status
from sph import pages
from sph.canvas import BadSize, Canvas
from sph.capture import Camera, NoPicture
from sph.game import Game, NeedUser, Stopped, Stuck
from sph.hands import Hands, LostFocus
from sph.reading import Page, Word, tidy
from sph.runner import Step
from sph import install
from sph.fighting import Fight, Style
from sph.hotel import crossing, gauge, sight, supply
from sph.steps import affairs, coffee, estate, gift, helper, hotel, launch, rewards, survey, topup, training, trials, vine
from sph.vine import play as vine_play, shop as vine_shop
from sph.vine.hand import Card as Face
from sph.vine.score import BASE, Knower, Table, evaluate
from sph.vine.table import Look, Offer
from sph.walking import reward_mark, picture, turn_for, walk_to


def word(text, x, y, w=60, h=20):
    return Word(text, (x - w // 2, y - h // 2, x + w // 2, y + h // 2))


def page(*words, image=None):
    return Page(np.zeros((720, 1280, 3), np.uint8) if image is None else image, lambda _: words, time.monotonic())


class FakePort:
    """记下发出去的操作，点击和按键转给假游戏。"""
    def __init__(self, world=None):
        self.log, self.world, self.front, self.at, self.pull = [], world, True, (0, 0), None

    def key(self, name, down):
        self.log.append((name, down))
        if hasattr(self.world, 'hold'):
            self.world.hold(name, down)
        if down and self.world:
            self.world.key(name)

    def button(self, name, down):
        self.log.append((name, down))
        if down and self.world:
            self.world.click(*self.at) if name == 'left' else self.world.key(name)

    def turn(self, dx, dy):
        self.log.append(('turn', dx, dy))
        if hasattr(self.world, 'turn'):
            self.world.turn(dx)

    def wheel(self, n): self.log.append(('wheel', n))
    def move(self, x, y): self.at = (x, y)
    def where(self): return self.pull or self.at
    def ready(self, hwnd): return self.front
    def origin(self, hwnd): return 0, 0


class Fake:
    """一个只有文字的假游戏。screens 是每一页的字，rules 写按什么去哪一页。"""
    def __init__(self, start, screens, rules):
        self.now, self.screens, self.rules, self.trace = start, screens, rules, []
        self.dead = 0           # 前几下点击不起作用，模拟游戏丢点击

    def _go(self, what):
        self.trace.append((self.now, what))
        if self.dead:
            self.dead -= 1
            return
        target = self.rules.get((self.now, what))
        if callable(target):
            target(self)
        elif target:
            self.now = target

    def key(self, name): self._go(name)

    def click(self, x, y):
        hit = next((w.text for w in self.words() if w.box[0] <= x <= w.box[2] and w.box[1] <= y <= w.box[3]), (x, y))
        self._go(hit)

    def words(self):
        got = self.screens[self.now]
        return got(self) if callable(got) else got


# 画面本身没有内容，颜色记着横竖坐标：放大一小块重新识字时，假的识字才知道看的是哪里
RULER = np.dstack([np.tile(np.arange(1280) // 8, (720, 1)), np.tile(np.arange(720) // 8, (1280, 1)).T,
                   np.full((720, 1280), 30)]).astype(np.uint8)


class FakeCamera:
    def __init__(self, world): self.world = world
    def shoot(self, hwnd, newer_than=0., timeout=1.): return RULER.copy(), time.monotonic()
    def close(self): pass


def fake_read(world):
    def read(image):
        if image.shape == RULER.shape:
            return list(world.words())
        h, w = image.shape[:2]
        x0, y0 = (int(v) * 8 for v in image[2, 2, :2])
        x1, y1 = (int(v) * 8 + 8 for v in image[-3, -3, :2])
        k = w / max(1, x1 - x0)
        look = getattr(world, 'closer', world.words)
        return [Word(t.text, tuple(round(v * k) for v in (t.box[0] - x0, t.box[1] - y0, t.box[2] - x0, t.box[3] - y0)))
                for t in look() if x0 <= t.x < x1 and y0 <= t.y < y1]
    return read


def play(world, ctx=None):
    ctx = ctx or RunContext()
    ctx.notes = []
    ctx.note = ctx.notes.append
    game = Game(ctx, FakeCamera(world), Hands(FakePort(world)), fake_read(world), lambda: 1)
    game.pause_for = lambda s: Game.pause_for(game, min(s, .002))
    game.hands.sleep = game.pause_for
    wait = game.wait
    game.wait = lambda test, seconds=8., every=.25: wait(test, min(seconds, .05), .002)
    return game


WORLD = [word('功能轮盘Tab', 1200, 690), word('缓行Ctrl', 1214, 663)]
MENU = [word('脱离卡死', 1000, 440), word('侦探行令', 980, 310), word('地产', 905, 385)]
GAINED = [word('获得奖励', 640, 200), word('点击空白处关闭', 640, 660, 160)]


class CanvasTests(unittest.TestCase):
    def test_same_ratio_scales_both_ways(self):
        c = Canvas.fit(np.full((1440, 2560, 3), 90, np.uint8))
        self.assertEqual(c.shrink(np.zeros((1440, 2560, 3), np.uint8)).shape, (720, 1280, 3))
        self.assertEqual(c.to_window(640, 360), (1281, 721))
        self.assertEqual(c.to_window(1279.9, 719.9), (2559, 1439))

    def test_black_bars_are_cut_and_offsets_come_back(self):
        image = np.zeros((1200, 1920, 3), np.uint8)
        image[60:1140] = 120
        c = Canvas.fit(image)
        self.assertEqual((c.left, c.top, c.width, c.height), (0, 60, 1920, 1080))
        self.assertEqual(c.to_window(0, 0), (0, 60))
        self.assertTrue((c.shrink(image) > 100).all())

    def test_other_ratios_and_small_windows_are_refused(self):
        c = Canvas.fit(np.full((1200, 1920, 3), 120, np.uint8))      # 16:10 原生支持
        self.assertEqual((c.left, c.top, c.width, c.height), (0, 0, 1920, 1200))
        with self.assertRaisesRegex(BadSize, '16∶9'):
            Canvas.fit(np.full((1000, 1000, 3), 120, np.uint8))
        with self.assertRaisesRegex(BadSize, '太小'):
            Canvas.fit(np.zeros((360, 640, 3), np.uint8))


class ReadingTests(unittest.TestCase):
    def test_text_is_normalised(self):
        self.assertEqual(tidy('冲刺 Shift：４２／240'), '冲刺Shift:42/240')

    def test_reads_once_and_finds_by_place(self):
        reads = []
        p = Page(np.zeros((720, 1280, 3), np.uint8), lambda _: reads.append(1) or [word('前往', 1000, 300), word('前往', 1000, 430)])
        self.assertIsNone(p.one('前往'))                      # 有两处，不猜
        self.assertEqual(p.one('前往', (900, 400, 1100, 460)).y, 430)
        self.assertEqual(len(reads), 1)

    def test_fraction_checks_the_limit(self):
        p = page(word('0/3', 100, 78), word('42/240+', 1118, 39))
        self.assertEqual(p.fraction((900, 0, 1280, 60), 240), (42, 240))
        self.assertIsNone(p.fraction((0, 60, 300, 100), 240))


class PageTests(unittest.TestCase):
    def test_vine_words_seen_in_recordings(self):
        # 2026-12-24 用旧录像核对时读到的字：「下一回合」「火漆印章」常漏一个字
        shop = [word('知情者0/5', 216, 155), word('更换', 498, 644), word('下回合', 803, 644)]
        self.assertEqual(pages.recognize(page(*shop)), 'vine_shop')
        self.assertEqual(pages.recognize(page(word('知情者0/5', 216, 94), word('漆印章0/2', 1072, 230))), 'vine_play')

    def test_popup_wins_over_the_page_below(self):
        self.assertEqual(pages.recognize(page(*WORLD, *GAINED)), 'gained')

    def test_unknown_is_empty(self):
        self.assertEqual(pages.recognize(page(word('随便什么字', 640, 300))), '')

    def test_words_in_the_wrong_place_do_not_count(self):
        self.assertEqual(pages.recognize(page(word('城市地产', 640, 400))), '')

    def test_cards_with_one_id_agree(self):
        for card in pages.CARDS:
            first = pages.BY_ID[card.id]
            self.assertEqual((card.name, card.hold), (first.name, first.hold))

    def test_words_seen_on_real_recordings(self):
        """电脑上用旧录像查出来漏认的页面。文字和位置照录像里认到的写，包括认错的字。"""
        for want, words in {
            'world': [('能轮盘Tab', 1202, 690), ('缓行Ctrl', 1213, 663)],
            'title': [('公告', 1237, 181), ('退出', 1237, 664), ('CL', 600, 500)],
            'loading': [('正在检查资源完整性', 631, 612)],
            'updated': [('更新已完成,请重新启动游戏', 640, 357), ('确认', 643, 476)],
            'settings': [('设置', 85, 33)],
            'affairs': [('城中动向', 85, 44), ('咖啡工坊', 300, 400), ('红藤秘弈', 600, 400)],
            'hotel_hall': [('希尔伯特旅馆', 104, 46), ('辉煌岁月层级', 822, 654)],
            'hotel_room': [('层级难度', 106, 169), ('1/12', 54, 110)],
            'hotel_pick': [('催化剂选择', 112, 43)],
            'hotel_card': [('获得礼宾卡', 642, 38), ('点击空白处关闭', 640, 660)],
            'hotel_pause': [('暂停中', 118, 63), ('保留进度', 126, 596)],
            'hotel_lost': [('战斗失败', 638, 160), ('终止并结算', 470, 661)],
            'battle': [('击败奥本', 111, 180), ('简化模式', 1203, 339)],
            'cafe_levels': [('咖啡工坊', 105, 42), ('日常营业', 118, 81)],
            'cafe_bill': [('营业完成', 639, 133), ('跳过并退出', 412, 658), ('重新挑战', 640, 658), ('领取奖励', 865, 658)],
            'cafe': [('3:23', 640, 32)],
            'cafe_pause': [('暂停中', 118, 63), ('继续制作', 125, 596)],
            'vine_rival': [('红藤秘弈', 103, 43), ('挑战', 1120, 630)],
            'vine_play': [('知情者', 216, 94), ('火漆印章', 1072, 229)],
            'vine_done': [('竞秘成功', 640, 132), ('领取奖励', 808, 656)],
            'vine_pause': [('暂停中', 118, 63), ('暂时离开', 127, 597)],
            'trial_done': [('历练成坊', 638, 159), ('确认', 640, 657)],
        }.items():
            self.assertEqual(pages.recognize(page(*(word(*w) for w in words))), want)

    def test_cafe_and_hotel_edge_cases_from_recordings(self):
        # 咖啡领奖页淡入或精力不足时，只读到「营业完成」和「跳过并退出」也能认出
        self.assertEqual(pages.recognize(page(word('营业完成', 639, 157), word('跳过并退出', 415, 682))), 'cafe_bill')
        # 旅馆房间没读出完整楼层时，靠「层级难度」加任务/进度/残缺楼层补认；门牌飘到上方不会误认成商店或随机事件
        for words in (
            [('辉煌岁月层级难度III', 106, 169), ('选择一扇门进入下一房间', 125, 203), ('随机事件', 921, 106)],
            [('辉煌岁月层级难度I', 108, 169), ('进度', 53, 87), ('随机事件', 809, 55)],
            [('辉煌岁月层级难度III', 103, 169), ('/12', 62, 111)],
            [('补给商店', 156, 48), ('进度', 50, 87), ('10/12', 62, 109), ('辉煌岁月层级难度川', 104, 169)],
            [('6/12', 55, 109), ('选择一扇门进入下一房间', 124, 203)],
        ):
            self.assertEqual(pages.recognize(page(*(word(*w) for w in words))), 'hotel_room')
        # 真正的旅馆商店仍能认出；房间里只有飘动的「随机事件」门牌和移动按键，不误认成随机事件
        self.assertEqual(pages.recognize(page(word('商店', 88, 41), word('余额', 1133, 39))), 'hotel_shop')
        self.assertEqual(pages.recognize(page(word('随机事件', 809, 55), word('缓行Ctrl', 1213, 690))), '')
        self.assertEqual(pages.recognize(page(word('随机事件', 640, 80), word('调查一番', 900, 320))), 'hotel_event')
        # 旅馆暂停淡入时，进度和层级难度在更下方，不误认成房间
        self.assertEqual(pages.recognize(page(word('进度', 56, 124), word('8/12', 59, 146), word('辉煌岁月层级难度I', 112, 221))), '')
        # 大世界「奔跑Ctrl」、咖啡结束关卡确认、战斗暂停、周本历练完成、红藤回合胜利、债探行令
        self.assertEqual(pages.recognize(page(word('功能轮盘Tab', 1210, 689), word('奔跑Ctrl', 1214, 663))), 'world')
        self.assertEqual(pages.recognize(page(word('结束经营', 638, 276), word('是否结束当前的常营业关卡?', 637, 351))), 'cafe_end_ask')
        self.assertEqual(pages.recognize(page(word('暂停中', 119, 62), word('退出战斗', 127, 655))), 'battle_pause')
        self.assertEqual(pages.recognize(page(word('历练完成', 78, 179))), 'trial_clear')
        self.assertEqual(pages.recognize(page(word('竞秘成功', 299, 347), word('[秘密线索]获得', 917, 305))), 'vine_round')
        self.assertEqual(pages.recognize(page(word('债探行令', 96, 32))), 'pass')
        # 回归：活跃度 0 与 >100、旅馆商店带 + 余额、重案回顾竖卡前往、红藤 rounds=0 停止、帮手「已到达」、战令付费拦截
        self.assertEqual(rewards.activity(page(word('160', 250, 543))), 160)
        self.assertEqual(rewards.activity(page(word('0', 250, 543))), 0)
        self.assertIsNotNone(trials.card_button(page(word('永恒与瞬息', 409, 215), word('前往', 448, 557)), '永恒与瞬息', tall=True))
        self.assertEqual(helper.read_goal(page(word('雾都疑云', 120, 170, 90), word('已到达', 90, 216, 60))).metres, 0)
        self.assertEqual(vine.Vine(play(Fake('world', {'world': WORLD}, {})), rounds=0, claim=True, budget=50).enough(), '')
        self.assertTrue(vine.Vine(play(Fake('world', {'world': WORLD}, {})), rounds=0, claim=True, budget=50, finish_only=True).enough())
        self.assertIsNotNone(vine_shop.deal([Offer('烟熏拉格', 3, 583, 318, '提升三二互证等级')], 23, Table(), 5, 11))
        self.assertEqual(pages.recognize(page(word('行令等级提升', 640, 260), word('点击空白处关闭', 640, 620))), 'pass_up')
        self.assertEqual(pages.recognize(page(word('阶段计划', 100, 40))), 'plan')
        self.assertEqual(pages.recognize(page(word('其他设备登录', 640, 340), word('公告', 1230, 180), word('退出', 1230, 660))), 'review')
        self.assertEqual(pages.recognize(page(word('心境突破·', 120, 170), word('行', 1210, 665), word('Enter', 50, 690))), 'world')
        self.assertTrue(bool(Game.MONEY if hasattr(Game, 'MONEY') else False) or bool(__import__('sph.game', fromlist=['MONEY']).MONEY.search('等级购买')))
        self.assertTrue(bool(__import__('sph.game', fromlist=['MONEY']).MONEY.search('解锁「真理的蓝图」')))


class HandsTests(unittest.TestCase):
    def setUp(self):
        self.port = FakePort()
        self.hands = Hands(self.port, lambda s: None)

    def test_never_presses_when_game_is_not_in_front(self):
        self.port.front = False
        with self.assertRaises(LostFocus):
            self.hands.click(1, 10, 10)
        self.assertEqual(self.port.log, [])

    def test_does_not_click_while_the_user_moves_the_mouse(self):
        self.port.pull = (500, 500)
        with self.assertRaises(LostFocus):
            self.hands.click(1, 10, 10)
        self.assertEqual(self.port.log, [])

    def test_losing_focus_releases_held_keys(self):
        self.hands.press(1, 'w')
        self.port.front = False
        with self.assertRaises(LostFocus):
            self.hands.press(1, 'left')
        self.assertIn(('w', False), self.port.log)
        self.assertFalse(self.hands.held)

    def test_key_is_lifted_even_if_waiting_is_interrupted(self):
        def stop(_): raise Stopped
        self.hands.sleep = stop
        with self.assertRaises(Stopped):
            self.hands.tap(1, 'f')
        self.assertEqual(self.port.log, [('f', True), ('f', False)])

    def test_turning_adds_up_exactly(self):
        self.hands.turn(1, 701, -50)
        moves = [m for m in self.port.log if m[0] == 'turn']
        self.assertEqual((sum(m[1] for m in moves), sum(m[2] for m in moves)), (701, -50))

    def test_clear_at_ignores_click_through_overlay_and_catches_real_blocker(self):
        import ctypes
        from sph.hands import Win32Port, WS_EX_TRANSPARENT

        def run_case(hit_hwnd, z_order, props):
            """z_order: 从顶到底的顶层窗口列表。props[h] = (exstyle, visible, iconic, cloaked, rect, title, cls)。"""
            class FakeUser32:
                def __init__(self):
                    for name in ('WindowFromPoint', 'GetAncestor', 'IsChild', 'GetWindowLongW', 'GetWindow',
                                 'IsWindowVisible', 'IsIconic', 'GetWindowRect', 'GetWindowTextW', 'GetClassNameW'):
                        fn = getattr(self, name)
                        fn.__func__  # bound method
                def WindowFromPoint(self, pt): return hit_hwnd
                def GetAncestor(self, h, flag): return h
                def IsChild(self, parent, child): return False
                def GetWindowLongW(self, h, idx): return props[h][0]
                def GetWindow(self, h, cmd):
                    i = z_order.index(h)
                    return z_order[i - 1] if i > 0 else 0
                def IsWindowVisible(self, h): return props[h][1]
                def IsIconic(self, h): return props[h][2]
                def GetWindowRect(self, h, rect_ptr):
                    l, t, r, b = props[h][4]
                    rect = ctypes.cast(rect_ptr, ctypes.POINTER(ctypes.wintypes.RECT)).contents
                    rect.left, rect.top, rect.right, rect.bottom = l, t, r, b
                    return True
                def GetWindowTextW(self, h, buf, n):
                    buf.value = props[h][5]
                    return len(buf.value)
                def GetClassNameW(self, h, buf, n):
                    buf.value = props[h][6]
                    return len(buf.value)

            class FakeDwm:
                def DwmGetWindowAttribute(self, h, attr, val_ptr, size):
                    val = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents
                    val.value = 1 if props[h][3] else 0
                    return 0

            # ctypes.WinDLL 返回的对象上会直接给方法赋 argtypes/restype，用 SimpleNamespace 包一下
            from types import SimpleNamespace
            u, d = FakeUser32(), FakeDwm()
            u_ns = SimpleNamespace(**{k: SimpleNamespace(__call__=getattr(u, k)) for k in (
                'WindowFromPoint', 'GetAncestor', 'IsChild', 'GetWindowLongW', 'GetWindow',
                'IsWindowVisible', 'IsIconic', 'GetWindowRect', 'GetWindowTextW', 'GetClassNameW',
            )})
            for k in vars(u_ns):
                fn = getattr(u, k)
                class _Wrap:
                    def __init__(self, f): self._f = f
                    def __call__(self, *a): return self._f(*a)
                setattr(u_ns, k, _Wrap(fn))
            class _DwmWrap:
                def __call__(self, *a): return d.DwmGetWindowAttribute(*a)
            d_ns = SimpleNamespace(DwmGetWindowAttribute=_DwmWrap())

            def fake_dll(name):
                return u_ns if name == 'user32' else d_ns

            with unittest.mock.patch('ctypes.WinDLL', side_effect=fake_dll):
                return Win32Port().clear_at(100, 200, 300)

        # 1) 命中自家 SPH 进度穿透悬浮窗，游戏上方无真实遮挡 -> 放行
        props = {
            200: (WS_EX_TRANSPARENT | 0x80000, True, False, False, (0, 0, 500, 500), 'SPH 进度', 'Qt682QWindow'),
            100: (0, True, False, False, (0, 0, 1280, 720), 'SilverPalace', 'UnrealWindow'),
        }
        self.assertTrue(run_case(200, [200, 100], props))

        # 2) 穿透悬浮窗下面、游戏上面夹着一个真实窗口（记事本）-> 拦住并记录真实窗口
        props_blocked = {
            **props,
            300: (0, True, False, False, (100, 100, 400, 400), '记事本', 'Notepad'),
        }
        with self.assertLogs('sph.hands', level='WARNING') as cm:
            self.assertFalse(run_case(200, [200, 300, 100], props_blocked))
        self.assertTrue(any('记事本' in m for m in cm.output))

        # 3) 穿透悬浮窗下面只有 DWM 隐藏（cloaked）的 UWP 幽灵窗口 -> 放行
        props_cloaked = {
            **props,
            301: (0, True, False, True, (0, 0, 1280, 720), 'Windows Input Experience', 'ApplicationFrameWindow'),
        }
        self.assertTrue(run_case(200, [200, 301, 100], props_cloaked))

        # 4) 直接命中普通不穿透窗口 -> 拦住并记录
        with self.assertLogs('sph.hands', level='WARNING') as cm2:
            self.assertFalse(run_case(300, [300, 100], props_blocked))
        self.assertTrue(any('记事本' in m for m in cm2.output))


class Broken:
    name = '坏的'
    def __init__(self, hwnd): raise OSError('用不了')


class Good:
    name = '好的'
    picture = np.full((720, 1280, 3), 80, np.uint8)
    def __init__(self, hwnd): self.closed = False
    def next(self, newer_than, timeout): return self.picture, time.monotonic()
    def close(self): self.closed = True


class Black(Good):
    name = '黑的'
    picture = np.zeros((720, 1280, 3), np.uint8)


class CameraTests(unittest.TestCase):
    def test_falls_back_and_later_tries_the_first_choice_again(self):
        tried = []
        class First(Broken):
            def __init__(self, hwnd): tried.append(hwnd); super().__init__(hwnd)
        camera = Camera((First, Good))
        camera.shoot(7)
        self.assertEqual(camera.method, '好的')
        camera.shoot(7)
        self.assertEqual(len(tried), 1)             # 备用的能用时，不用每次都去试坏的
        camera._since -= Camera.RETRY + 1
        camera.shoot(7)
        self.assertEqual(len(tried), 2)

    def test_black_picture_is_never_returned(self):
        with self.assertRaisesRegex(NoPicture, '全黑'):
            Camera((Black,)).shoot(7)


class GameTests(unittest.TestCase):
    def test_paid_buttons_cannot_be_clicked(self):
        for text in ('购买等级', '¥30', '立即购买', '解锁行令', '前往充值'):
            world = Fake('a', {'a': [word(text, 600, 400, 90)]}, {})
            game = play(world)
            with self.assertRaisesRegex(Stuck, '真钱'):
                game.hit(lambda p: p.words[0])
            with self.assertRaisesRegex(Stuck, '真钱'):
                game.hit(lambda p: (600, 400))              # 按坐标点，也查那里写着什么
            self.assertEqual(world.trace, [])

    def test_lost_clicks_are_repeated_but_not_after_success(self):
        world = Fake('menu', {'menu': MENU, 'estate': [word('城市地产', 100, 40)]}, {('menu', '地产'): 'estate'})
        world.dead = 1
        play(world).enter('estate', '地产', (850, 340, 960, 430))
        self.assertEqual([t for t in world.trace if t[1] == '地产'], [('menu', '地产')] * 2)

    def test_home_does_not_press_keys_on_unknown_pages_forever(self):
        world = Fake('odd', {'odd': [word('没见过', 600, 300)]}, {})
        with self.assertRaisesRegex(Stuck, '没能回到大世界'):
            play(world).home()
        self.assertLessEqual(len(world.trace), 6)

    def test_home_exits_nested_unknown_menus(self):
        world = Fake('m1', {
            'm1': [word('同谋详情', 120, 40)],
            'm2': [word('同谋列表', 120, 40)],
            'm3': [word('装备详情', 120, 40)],
            'm4': [word('背包总览', 120, 40)],
            'world': WORLD,
        }, {('m1', 'esc'): 'm2', ('m2', 'esc'): 'm3', ('m3', 'esc'): 'm4', ('m4', 'esc'): 'world'})
        play(world).home()
        self.assertEqual(world.now, 'world')
        self.assertEqual([t[1] for t in world.trace], ['esc', 'esc', 'esc', 'esc'])

    def test_home_clicks_blank_overlay_on_unknown_page_unless_money(self):
        # 未知浮层（注意不被识别为 gained，因为「点击空白」放在 y=400 不在 gained 的 (300,520,980,720) 内）
        world = Fake('pop', {
            'pop': [word('提示浮层', 640, 200), word('点击空白处关闭', 640, 400, 160)],
            'world': WORLD,
        }, {('pop', '点击空白处关闭'): 'world'})
        play(world).home()
        self.assertEqual(world.now, 'world')
        self.assertEqual(world.trace, [('pop', '点击空白处关闭')])

        # 若画面含付费/充值字样，不点「点击空白」，只安全按 Esc
        paid = Fake('paid', {
            'paid': [word('立即购买', 640, 200), word('点击空白处关闭', 640, 400, 160)],
            'world': WORLD,
        }, {('paid', 'esc'): 'world'})
        play(paid).home()
        self.assertEqual(paid.now, 'world')
        self.assertEqual(paid.trace, [('paid', 'esc')])

    def test_home_clicks_safe_back_button_after_two_ineffective_escs(self):
        world = Fake('stuck_menu', {
            'stuck_menu': [word('活动界面', 120, 40), word('返回', 80, 660)],
            'world': WORLD,
        }, {('stuck_menu', '返回'): 'world'})
        play(world).home()
        self.assertEqual(world.now, 'world')
        self.assertEqual(world.trace, [('stuck_menu', 'esc'), ('stuck_menu', 'esc'), ('stuck_menu', '返回')])

        # 含 MONEY 时绝不点返回按钮；无文字时不乱点坐标
        paid = Fake('paid_menu', {'paid_menu': [word('前往充值', 640, 300), word('返回', 80, 660)]}, {})
        with self.assertRaisesRegex(Stuck, '没能回到大世界'):
            play(paid).home()
        self.assertTrue(all(act == 'esc' for _, act in paid.trace))

        blank_img = Fake('empty', {'empty': []}, {})
        with self.assertRaisesRegex(Stuck, '没能回到大世界'):
            play(blank_img).home()
        self.assertTrue(all(act == 'esc' for _, act in blank_img.trace))

    def test_clear_handles_new_safe_pages(self):
        world = Fake('week', {
            'week': [word('每周报酬', 452, 231)],
            'tier': [word('希尔伯特旅馆', 98, 42, 100), word('登记入住', 1097, 660)],
            'hall': [word('希尔伯特旅馆', 98, 42, 100), word('辉煌岁月层级', 820, 655, 110)],
            'vine_hint': [word('内幕交换', 460, 130), word('确定', 640, 650)],
            'cafe_score': [word('经营评分', 640, 260), word('点击空白继续', 640, 593, 140)],
            'world': WORLD,
        }, {
            ('week', (640, 577)): 'tier',
            ('tier', (1236, 41)): 'hall',
            ('hall', (1236, 41)): 'vine_hint',
            ('vine_hint', '确定'): 'cafe_score',
            ('cafe_score', '点击空白继续'): 'world',
        })
        play(world).home()
        self.assertEqual(world.now, 'world')
        self.assertEqual([t[1] for t in world.trace], [(640, 577), (1236, 41), (1236, 41), '确定', '点击空白继续'])

    def test_until_logs_failure_reason(self):
        world = Fake('odd', {'odd': [word('没见过', 600, 300)]}, {})
        game = play(world)
        with self.assertLogs('sph.game', level='WARNING') as cm:
            with self.assertRaisesRegex(Stuck, '测试动作没有成功'):
                game.until(lambda p: None, lambda p: False, '测试动作', tries=2, seconds=.01)
        self.assertTrue(any('count=2/2' in m and 'old_count=0' in m for m in cm.output))

        def raise_old(_):
            from sph.game import Old
            raise Old
        with self.assertLogs('sph.game', level='WARNING') as cm2:
            with self.assertRaisesRegex(Stuck, '等待旧图没有成功'):
                game.until(raise_old, lambda p: False, '等待旧图', tries=2, seconds=.01)
        self.assertTrue(any('waits=41>40' in m and 'old_count=41' in m for m in cm2.output))

    def test_hit_waits_for_focus_reason_and_reports_real_cause(self):
        from sph.game import Old
        world = Fake('a', {'a': [word('商品', 300, 300)]}, {})
        game = play(world)
        now = [0.0]
        game.clock = lambda: now[0]
        game.AWAY = 30.0
        calls = [0]

        def blocked(_target, _page):
            calls[0] += 1
            now[0] += 5.0
            raise Old('点击位置被其他窗口遮挡')

        game.click = blocked
        with self.assertLogs('sph.game', level='WARNING') as cm:
            with self.assertRaisesRegex(Stuck, '点击位置被其他窗口遮挡，等了 30 秒还是不行'):
                game.hit(lambda p: p.words[0], tries=6)
        self.assertGreaterEqual(calls[0], 7)
        self.assertEqual(game.ctx.notes.count('等待操作：点击位置被其他窗口遮挡'), 1)
        self.assertTrue(any('点击位置被其他窗口遮挡' in m for m in cm.output))

        # 遮挡超过 6 次但在 AWAY 内恢复时，仍能点成功
        game2 = play(world)
        now2 = [0.0]
        game2.clock = lambda: now2[0]
        game2.AWAY = 30.0
        left = [8]

        def recover(_target, _page):
            if left[0] > 0:
                left[0] -= 1
                now2[0] += 1.0
                raise Old('点击位置被其他窗口遮挡')

        game2.click = recover
        self.assertTrue(game2.hit(lambda p: p.words[0], tries=6))
        self.assertEqual(left[0], 0)

        # 不带焦点原因的纯旧图，依然 6 次后报电脑太忙
        game3 = play(world)
        game3.click = lambda _t, _p: (_ for _ in ()).throw(Old())
        with self.assertRaisesRegex(Stuck, '电脑太忙，识别跟不上画面'):
            game3.hit(lambda p: p.words[0], tries=6)

        # 高负载下 2.0 秒的画面仍在 FRESH=3.5 之内，可正常点击；超过 3.5 秒才判旧图
        self.assertEqual(Game.FRESH, 3.5)
        game4 = play(world)
        p_ok = game4.look()
        p_ok.at = time.monotonic() - 2.0
        game4.click(p_ok.words[0], p_ok)
        p_old = game4.look()
        p_old.at = time.monotonic() - 4.0
        with self.assertRaises(Old):
            game4.click(p_old.words[0], p_old)

    def test_toolbox_relays_sph_warnings_to_ctx_note_without_spam(self):
        import logging
        from dragon.toolbox import Kept, _WarnRelay

        world = Fake('world', {'world': WORLD}, {})
        ctx = RunContext()
        ctx.notes = []
        ctx.note = ctx.notes.append

        def work(_game, _params):
            logging.getLogger('sph.hands').warning('点击位置 (1, 2) 被窗口遮挡：title=测试')
            logging.getLogger('sph.hands').warning('点击位置 (1, 2) 被窗口遮挡：title=测试')
            return 'ok'

        step = Kept(work, lambda c: play(world, c), id='hotel')
        res = step.once(ctx, {})
        self.assertEqual(res.status, Status.OK)
        self.assertEqual(ctx.notes.count('点击位置 (1, 2) 被窗口遮挡：title=测试'), 1)
        self.assertFalse(any(isinstance(h, _WarnRelay) for h in logging.getLogger('sph').handlers))

    def test_home_stops_at_a_page_that_would_waste_energy(self):
        claim = [word('可消耗精力领取对应奖励', 514, 250, 200), word('放弃奖励', 525, 508), word('领取奖励', 754, 507)]
        world = Fake('claim', {'claim': claim}, {})
        with self.assertRaisesRegex(Stuck, '领取历练奖励'):
            play(world).home()
        self.assertEqual(world.trace, [])

    def test_home_never_leaves_a_round_in_progress(self):
        for start in ('vine_table', 'cafe', 'battle'):
            shown = {'vine_table': [word('知情者0/5', 216, 94), word('出牌(4)', 816, 460)], 'cafe': [word('3:23', 640, 32)],
                     'battle': [word('击败奥本', 111, 180), word('简化模式', 1203, 339)]}
            world = Fake(start, shown, {})
            with self.assertRaisesRegex(Stuck, '还没'):
                play(world).home()
            self.assertEqual(world.trace, [])

    def test_stop_releases_everything(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        game.hands.press(1, 'w')
        game.ctx.stop.set()
        with self.assertRaises(Stopped):
            game.look()
        self.assertFalse(game.hands.held)

    def test_wrong_window_shape_tells_the_user(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        game.camera.shoot = lambda *a: (np.full((1000, 1000, 3), 99, np.uint8), time.monotonic())
        with self.assertRaisesRegex(NeedUser, '16∶9'):
            game.look()


class IntruderTests(unittest.TestCase):
    LOST = [word('网络连接已断开，请重试', 640, 340, 200), word('重试', 640, 450)]

    def test_reconnects_while_waiting(self):
        world = Fake('lost', {'lost': self.LOST, 'world': WORLD}, {('lost', '重试'): 'world'})
        game = play(world)
        self.assertEqual(game.wait_page('world', 5.), 'world')
        self.assertEqual(game.ctx.notes, ['弹出了网络断开，点了「重试」'])

    def test_stops_after_a_few_tries(self):
        world = Fake('lost', {'lost': self.LOST}, {})
        game = play(world)
        self.assertEqual([game.brush(game.look()) for _ in range(3)], [True, True, True])
        with self.assertRaises(NeedUser):
            game.brush(game.look())

    def test_only_what_is_safe(self):
        for words, want in ((self.LOST, 'net_lost'), ([word('账号在别处登录，已断开', 640, 340, 200), word('重试', 640, 450)], ''),
                            ([word('某某邀请你组队', 640, 100, 120), word('拒绝', 560, 140), word('接受', 720, 140)], 'invite'),
                            ([word('某某邀请你', 640, 340, 120), word('拒绝', 560, 440)], ''),
                            ([word('停服公告', 640, 150), word('关闭', 640, 600)], 'notice')):
            self.assertEqual(pages.recognize(page(*words)), want)


class RewardsWorld(Fake):
    """城中漫游里有几条可领、几档可领，侦探行令只有「本周纪事」可领，邮件可领一次。"""
    def __init__(self):
        self.rows, self.mail, self.week = 2, True, True
        def gain(back, change):
            def go(w):
                change()
                w.back, w.now = back, 'gained'
            return go
        claim = lambda name, v: (lambda: setattr(self, name, v))
        super().__init__('world', {
            'world': WORLD, 'menu': MENU, 'gained': GAINED,
            'roam': lambda w: [word('待办事项', 96, 31), word('城中漫游', 104, 52), word('45', 250, 543)]
            + [word('领取', 1029, 244 + 112 * i) for i in range(w.rows)] + [word('前往', 1029, 540)],
            'trials': [word('待办事项', 96, 31), word('历练', 90, 52), word('城中漫游', 250, 159)],
            'chron': lambda w: [word('侦探行令', 97, 32), word('纪事', 90, 55), word('购买等级', 1000, 60),
                                word('当日纪事', 130, 200), word('本周纪事', 130, 380), word('本期纪事', 130, 450)]
            + ([word('全部领取', 930, 655)] if w.week else []),
            'record': [word('侦探行令', 97, 32), word('行录', 90, 55)],
            'mail': [word('邮件', 90, 40), word('领取全部', 250, 655)],
        }, {
            ('world', 'f2'): 'trials', ('trials', '城中漫游'): 'roam', ('roam', 'esc'): 'world', ('world', 'esc'): 'menu',
            ('roam', '领取'): gain('roam', lambda: setattr(self, 'rows', self.rows - 1)),
            ('gained', '点击空白处关闭'): lambda w: setattr(w, 'now', w.back),
            ('menu', '侦探行令'): 'record', ('record', (592, 42)): 'chron',
            ('chron', '全部领取'): gain('chron', claim('week', False)),
            ('chron', (531, 42)): 'record', ('record', 'esc'): 'menu', ('chron', 'esc'): 'menu',
            ('menu', (943, 216)): 'mail', ('mail', 'esc'): 'menu', ('menu', 'esc'): 'world',
            ('mail', '领取全部'): lambda w: w.mail and gain('mail', claim('mail', False))(w),
        })


class RewardsTests(unittest.TestCase):
    def test_claims_everything_once_and_returns_to_the_world(self):
        world = RewardsWorld()
        game = play(world)
        text = rewards.run(game, {'mail': True})
        self.assertEqual((world.rows, world.week, world.mail, world.now), (0, False, False, 'world'))
        self.assertEqual(text, '领了 4 次奖励')
        clicked = [t[1] for t in world.trace]
        self.assertNotIn('前往', clicked)
        self.assertNotIn('购买等级', clicked)

    def test_nothing_to_claim_is_fine(self):
        world = RewardsWorld()
        world.rows, world.week, world.mail = 0, False, False
        self.assertEqual(rewards.run(play(world), {'mail': True}), '没有可领的奖励')

    def test_mail_can_be_turned_off(self):
        world = RewardsWorld()
        rewards.run(play(world), {'mail': False})
        self.assertTrue(world.mail)

    def test_tick_is_seen_and_gift_is_not(self):
        image = np.full((720, 1280, 3), 60, np.uint8)
        image[284 - 13:284 + 13, 204:236][rewards.TICK > 90] = 230
        self.assertTrue(rewards.taken(page(image=image), 284))
        image[215:238, 208:232] = 200                       # 方方的礼盒
        self.assertFalse(rewards.taken(page(image=image), 226))


class SnackWorld(Fake):
    """城中漫游还差 20 点；背包里两种消耗品，第二格是绿色。"""
    def __init__(self, odd=False, works=True):
        self.count, self.score, self.picked, self.works = 12, 80, False, works
        roam = [word('待办事项', 96, 31), word('城中漫游', 104, 52), word('使用任意1个消耗品', 480, 223, 150), word('+20', 890, 243, 40)]

        def eat(w):
            if w.works:
                w.count, w.score = w.count - 1, 100
            w.now = 'bag'
        super().__init__('roam', {
            'world': WORLD, 'menu': MENU,
            'roam': lambda w: roam + [word(str(w.score), 250, 543), word('进度0/1' if w.score < 100 else '进度1/1', 480, 270, 80)]
            + ([word('前往', 1029, 243)] if w.score < 100 else []),
            'bag': lambda w: [word('消耗品', 80, 40), word('使用', 1108, 659), word('99', 80, 180, 24), word(str(w.count), 176, 180, 24)]
            + ([word('提神糖', 1000, 105), word(f'x{w.count}', 975, 204)] if w.picked else []),
            'ask': [word('提神糖', 400, 200), word('购买数量' if odd else '恢复生命', 640, 400, 90), word('取消', 525, 500), word('确认', 754, 500)],
        }, {('roam', '前往'): 'bag', ('bag', '使用'): 'ask', ('ask', '确认'): eat, ('ask', '取消'): 'bag', ('bag', 'esc'): 'world',
            ('bag', (176, 140)): lambda w: setattr(w, 'picked', True), ('world', 'f2'): 'roam', ('roam', 'esc'): 'world'})


class TopUpTests(unittest.TestCase):
    def go(self, world, item=True, drink=False):
        game = play(world)
        with unittest.mock.patch.object(topup, 'green', lambda page, w: w.x > 100):
            return game, topup.top_up(game, item, drink)

    def test_uses_one_green_item(self):
        world = SnackWorld()
        game, done = self.go(world)
        self.assertEqual((done, world.count, game.spent, world.now), (True, 11, {'items': 1}, 'roam'))

    def test_a_strange_question_is_cancelled(self):
        world = SnackWorld(odd=True)
        with self.assertRaisesRegex(Stuck, '已取消'):
            self.go(world)
        self.assertEqual(world.count, 12)

    def test_no_change_is_never_repeated(self):
        world = SnackWorld(works=False)
        with self.assertRaisesRegex(Stuck, '没看到数量减少'):
            self.go(world)
        self.assertEqual([t[1] for t in world.trace].count('确认'), 1)

    def test_only_when_allowed(self):
        world = SnackWorld()
        self.assertFalse(self.go(world, item=False)[1])
        self.assertEqual(world.count, 12)

    def test_choice(self):
        for args, want in (((20, 20, 30), 'item'), ((30, 20, 30), 'drink'), ((50, 20, 30), 'drink'), ((30, 20, 0), 'item'),
                           ((0, 20, 30), ''), ((30, 0, 0), '')):
            self.assertEqual(topup.choose(*args), want)

    def test_green_strip(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[160:170, 146:201] = (70, 130, 70)
        self.assertTrue(topup.green(page(image=image), word('3', 176, 180, 24)))
        self.assertFalse(topup.green(page(image=image), word('3', 80, 180, 24)))


class LaunchTests(unittest.TestCase):
    TITLE = [word('CLICK', 600, 500), word('公告', 1237, 181), word('退出', 1237, 664)]
    LOADING = [word('编译着色器 12%', 640, 612, 200)]
    MONTHLY = [word('点击领取', 641, 566)]
    UPDATED = [word('更新已完成,请重新启动游戏', 640, 357, 200), word('确认', 643, 476)]

    def start(self, first, screens=None, rules=None, **after):
        """after：看几眼以后自己变成哪一页，例如 loading=(3, 'world')。"""
        shown = {'off': [], 'launcher': [word('开始游戏', 1100, 640)], 'title': self.TITLE, 'loading': self.LOADING,
                 'world': WORLD, 'monthly': self.MONTHLY + WORLD, 'gained': GAINED, 'updated': self.UPDATED,
                 'login': [word('一键登录', 640, 454), word('登录其他账号', 640, 494)], 'odd': [word('没见过', 600, 300)]}
        shown.update(screens or {})
        counts = {}

        def watch(name):
            def words(w):
                counts[name] = counts.get(name, 0) + 1
                got = shown[name]
                if name in after and counts[name] >= after[name][0]:
                    w.now = after[name][1]
                return got
            return words
        world = Fake(first, {name: watch(name) for name in shown}, {
            ('launcher', '开始游戏'): 'loading', ('title', (640, 520)): 'loading', ('monthly', '点击领取'): 'gained',
            ('gained', '点击空白处关闭'): 'world', ('updated', '确认'): 'off', **(rules or {})})
        world.opened = 0
        in_launcher = {'off', 'launcher', *(name for name in shown if name.startswith('launcher'))}

        class Desk:
            def game(self): return int(world.now not in in_launcher)
            def launcher(self): return int(world.now in in_launcher - {'off'})
            def open_launcher(self):
                world.opened += 1
                world.now = 'launcher'
            def view(self, game): return play(world, game.ctx)
            def reachable(self, hwnd): return True
        game = play(world)
        job = launch.Launch(game, Desk())
        job.QUIET, job.LOGIN, job.CALM, job.AGAIN, job.BLINK = .4, .3, .03, .02, .001
        return world, game, job

    def test_cold_start_to_the_world_with_a_late_monthly_card(self):
        world, game, job = self.start('off', loading=(3, 'title2'), title2=(2, 'monthly'), screens={
            'title2': self.LOADING})
        self.assertEqual(job.run(), '已进入大世界')
        self.assertEqual([t[1] for t in world.trace], ['开始游戏', '点击领取', '点击空白处关闭'])
        self.assertEqual(world.opened, 1)

    def test_monthly_card_that_pops_up_after_the_world_is_claimed(self):
        world, game, job = self.start('title', loading=(2, 'early'), early=(2, 'monthly'), screens={'early': WORLD})
        job.run()
        self.assertIn('点击领取', [t[1] for t in world.trace])
        self.assertEqual(world.now, 'world')

    def test_restart_after_an_update_opens_the_launcher_again(self):
        world, game, job = self.start('launcher', rules={('launcher', '开始游戏'): lambda w: setattr(
            w, 'now', 'world' if w.opened else 'updated')})
        with unittest.mock.patch.object(launch, 'Patience', lambda s, *a: Quick(min(s, .4))):
            self.assertEqual(job.run(), '已进入大世界')
        self.assertEqual(world.opened, 1)

    def test_desk_view_binds_held_and_whole_canvas(self):
        game = play(Fake('world', {'world': WORLD}, {}))
        view = launch.Desk().view(game)
        try:
            self.assertEqual(view.held, game.held)
            self.assertEqual(view.fit, launch.Canvas.whole)
            self.assertIsInstance(view.clock(), float)
        finally:
            view.camera.close()

    def test_login_is_left_to_the_user(self):
        for first in ('login', 'launcher_login'):
            world, game, job = self.start(first, screens={'launcher_login': [word('扫码登录', 640, 300), word('开始游戏', 1100, 640)]})
            with self.assertRaisesRegex(NeedUser, '登录'):
                job.run()
            self.assertEqual(world.trace, [])
            self.assertEqual(sum('手动登录' in note for note in game.ctx.notes), 1)

    def test_a_dead_button_or_a_strange_page_does_not_go_on_forever(self):
        world, game, job = self.start('launcher', rules={('launcher', '开始游戏'): None})
        with self.assertRaisesRegex(NeedUser, '没有反应'):
            job.run()
        self.assertEqual(len(world.trace), 3)
        # 冷启动（already=False）停在未知画面时不要乱按 Esc，超时提示用户
        world, game, job = self.start('launcher', rules={('launcher', '开始游戏'): 'odd'})
        with self.assertRaisesRegex(NeedUser, '不认识'):
            job.run()
        self.assertEqual(world.trace, [('launcher', '开始游戏')])
        # 游戏本来就开着（already=True）停在按 Esc 也退不出的未知画面时，尝试 home 后很快抛 Stuck
        world, game, job = self.start('odd')
        with self.assertRaisesRegex(Stuck, '没能回到大世界'):
            job.run()
        self.assertLessEqual(len(world.trace), 6)

    def test_already_open_on_unknown_page_homes_safely(self):
        world, game, job = self.start('sub1', screens={
            'sub1': [word('角色界面', 120, 40)],
            'sub2': [word('养成界面', 120, 40)],
        }, rules={('sub1', 'esc'): 'sub2', ('sub2', 'esc'): 'world'})
        self.assertEqual(job.run(), '游戏已经开着，在大世界')
        self.assertEqual(world.now, 'world')
        self.assertEqual([t[1] for t in world.trace], ['esc', 'esc'])

    def test_restarting_on_unknown_page_does_not_press_esc(self):
        world, game, job = self.start('updated', rules={('updated', '确认'): 'odd'}, odd=(6, 'off'))
        job.RESTART = .4
        with unittest.mock.patch.object(launch, 'Patience', lambda s, *a: Quick(min(s, .4))):
            self.assertFalse(job.into_world(already=True))
        self.assertEqual(world.trace, [('updated', '确认')])

    def test_monthly_card_can_be_left_alone(self):
        world, game, job = self.start('monthly')
        job.monthly = False
        with self.assertRaisesRegex(NeedUser, '小月卡'):
            job.run()
        self.assertEqual(world.trace, [])

    def test_a_game_that_was_never_installed_is_not_downloaded(self):
        world, game, job = self.start('launcher', screens={'launcher': [word('获取游戏', 1100, 640)]})
        with self.assertRaisesRegex(NeedUser, '先装好'):
            job.run()

    def test_finds_only_the_official_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / 'SilverPalaceLauncherCN'
            (home / '1.2.3').mkdir(parents=True)
            entry = home / 'Launcher.exe'
            entry.touch()
            self.assertIsNone(install.find('', [home]))             # 只有同名的入口，不敢认
            (home / '1.2.3' / 'SilverPalaceLauncherCN.exe').touch()
            self.assertEqual(install.find('', [home]), entry)
            self.assertEqual(install.find(str(entry), []), entry)
            other = Path(folder) / 'notepad.exe'
            other.touch()
            self.assertIsNone(install.find(str(other), []))
            self.assertIsNone(install.find(str(home / 'gone.exe'), []))


class Quick(launch.Patience):
    pass


class SurveyTests(unittest.TestCase):
    ROAM = [word('待办事项', 96, 31), word('城中漫游', 104, 52), word('历练', 440, 159), word('希尔伯特旅馆', 635, 159),
            word('80', 250, 543)]

    @staticmethod
    def task(name, points, rate, y):
        return [word(name, 430, y, 140), word(f'+{points}', 890, y + 20), word(f'进度{rate}', 410, y + 47, 100)]

    def world(self, **change):
        head = [word('待办事项', 96, 31)]
        screens = {
            'world': WORLD, 'menu': MENU + [word('城中动向', 1100, 500)],
            'roam': self.ROAM + self.task('累计消耗150点精力', 60, '60/150', 223) + self.task('释放3次绝技', 20, '3/3', 334),
            'trials': head + [word('历练', 90, 52), word('74/240+', 1080, 39), word('重案回顾', 233, 541),
                              word('城中漫游', 250, 159), word('希尔伯特旅馆', 635, 159)],
            'cases': lambda w: w.screens['trials'] + [word('永恒与舜息', 470, 220, 90), word('前往', 580, 306),
                                                     word('告别与焚毁', 720, 220, 90), word('前往', 834, 306)],
            'detail': [word('进入历练', 1112, 658), word('消耗:60', 1113, 621), word('本周可收取奖励次数:1/3', 100, 79, 160)],
            'hotel': head + [word('希尔伯特旅馆', 104, 52), word('每周积分', 240, 240), word('1250/3000', 330, 240)],
            'city': [word('城中动向', 86, 44), word('7300', 1132, 41, 200)], **change}
        world = Fake('world', screens, {
            ('world', 'f2'): 'roam', ('roam', '历练'): 'trials', ('trials', '重案回顾'): 'cases', ('cases', '前往'): 'detail',
            ('trials', '希尔伯特旅馆'): 'hotel', ('roam', '希尔伯特旅馆'): 'hotel', ('detail', 'esc'): 'cases',
            ('cases', 'esc'): 'world', ('trials', 'esc'): 'world', ('hotel', 'esc'): 'world', ('roam', 'esc'): 'world',
            ('world', 'esc'): 'menu', ('menu', '城中动向'): 'city', ('city', 'esc'): 'menu', ('menu', 'esc'): 'world'})
        # 整张画面里「7/300」会认成「7300」，放大以后才对
        world.closer = lambda: [word('7/300', 1132, 41)] if world.now == 'city' else world.words()
        return world, play(world)

    def test_reads_everything_and_changes_nothing(self):
        world, game = self.world()
        found = survey.look_over(game, '永恒与瞬息')
        self.assertEqual((found.energy, found.idle, found.score, found.weekly_left, found.hotel_points), (74, 7, 80, 1, 1250))
        self.assertEqual([(t.kind, t.points, t.done, t.goal) for t in found.tasks], [('energy', 60, 60, 150), ('', 20, 3, 3)])
        self.assertEqual(world.now, 'world')
        self.assertNotIn('进入历练', [t[1] for t in world.trace])

    def test_one_missing_number_does_not_stop_the_rest(self):
        world, game = self.world(hotel=[word('待办事项', 96, 31), word('希尔伯特旅馆', 104, 52)])
        found = survey.look_over(game)
        self.assertIsNone(found.hotel_points)
        self.assertEqual((found.energy, found.idle), (74, 7))
        self.assertTrue(any('旅馆积分没看成' in note for note in game.ctx.notes))

    def test_similar_names_are_not_guessed(self):
        self.assertEqual(trials.pick([word('告别与赞毁', 1, 1), word('永恒与瞬息', 2, 2)], '告别与焚毁').text, '告别与赞毁')
        self.assertIsNone(trials.pick([word('告别与焚毁一', 1, 1), word('告别与焚毁二', 2, 2)], '告别与焚毁'))
        self.assertIsNone(trials.pick([word('资金筹集', 1, 1)], '告别与焚毁'))

    def test_wrong_limit_is_not_a_balance(self):
        read = trials.balance(240, 'trials')
        base = [word('待办事项', 96, 31), word('历练', 90, 52)]
        self.assertIsNone(read(page(*base, word('74/300', 1080, 39))))
        self.assertEqual(read(page(*base, word('260/240', 1080, 39))), 260)      # 体力可以超过上限


class WalkingTests(unittest.TestCase):
    def test_turns_towards_the_mark(self):
        self.assertEqual(turn_for(640, 300), (0, True))
        self.assertTrue(0 < turn_for(690, 300)[0] < 120 and turn_for(690, 300)[1])
        right, left = turn_for(1000, 300), turn_for(280, 300)
        self.assertEqual((right[0], right[1]), (-left[0], False))
        self.assertEqual(turn_for(600, 600), (-2600, False))                     # 在身后
        self.assertLess(turn_for(700, 300, before=-60)[0], turn_for(700, 300)[0])  # 转过头了，少转些

    def test_walks_until_there_and_turns_when_nothing_is_seen(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        place = {'angle': 2000, 'far': 5}
        turn = game.hands.port.turn
        def turned(dx, dy):
            place['angle'] -= dx
            turn(dx, dy)
        game.hands.port.turn = turned
        def key(name):
            if name == 'w' and abs(place['angle']) < 200:
                place['far'] -= 1
        world.key = key
        find = lambda page: (640 + place['angle'] // 3, 250) if abs(place['angle']) < 1500 else None
        self.assertTrue(walk_to(game, find, lambda page: place['far'] <= 0))

    def test_gives_up_when_there_is_nothing(self):
        self.assertIsNone(walk_to(play(Fake('world', {'world': WORLD}, {})), lambda page: None, lambda page: False, steps=9))

    def test_reward_mark_is_found_outside_the_minimap(self):
        mark = picture('reward_mark')
        for (x, y), want in (((700, 200), (714, 209)), ((90, 90), None)):
            image = RULER.copy()
            image[y:y + mark.shape[0], x:x + mark.shape[1]] = mark
            self.assertEqual(reward_mark(page(image=image)), want)


class TrainingWorld(Fake):
    """一个副本从头到尾。体力、周本次数会真的减少。"""
    HOLD = 4        # 战斗里看几眼以后打完

    def __init__(self, energy=100, week=None, start='world', locked=False, hints=()):
        self.energy, self.week, self.turns, self.price, self.hints = energy, week, 0, 30, list(hints)
        name = '永恒与舜息' if week is not None else '资金筹集'
        head = [word('待办事项', 96, 31)]
        side = [word('日常筹备', 233, 282), word('重案回顾', 233, 541)]
        unit = 60 if week is not None else 30
        self.unit = unit

        def go(target, change=lambda w: None):
            def act(w):
                change(w)
                w.now = target
            return act

        def battle(w):
            w.turns += 1
            if w.turns > w.HOLD and not w.hints:
                w.turns, w.now = 0, 'won'
            hint = [word(w.hints[0], 640, 460)] if w.hints else []
            return [word('击败奥本', 111, 180), word('简化模式', 1180, 339)] + hint

        def paid(w):
            w.energy -= w.price
            if w.week is not None:
                w.week -= 1
        offers = [word('消耗x60获取奖励', 534, 318, 140)] if unit == 60 else \
            [word('消耗x30获取奖励', 534, 318, 140), word('消耗x60获取2倍奖励', 534, 370, 160)]
        super().__init__(start, {
            'world': WORLD, 'menu': MENU, 'battle': battle,
            'roam': head + [word('城中漫游', 104, 52), word('历练', 440, 159)],
            'trials': lambda w: head + side + [word('历练', 90, 52), word(f'{w.energy}/240', 1080, 39)],
            'list': lambda w: w.screens['trials'](w) + [word(name, 470, 220, 90), word('前往', 580, 306)],
            'map': [word('追踪目标' if locked else '快速移动', 1087, 658)],
            'gate': WORLD + [word(name, 640, 160), word('开启历练', 720, 376)],
            'detail': lambda w: [word(name, 114, 43), word('进入历练', 1112, 658), word(f'消耗:{unit}', 1113, 621),
                                 word(f'{w.energy}/240+', 1118, 39), word(name + '·一阶', 1035, 80, 140),
                                 word('一阶', 113, 114), word('三阶', 113, 223)]
            + ([word(f'本周可收取奖励次数:{w.week}/3', 100, 79, 160)] if w.week is not None else []),
            'detail3': lambda w: [t for t in w.screens['detail'](w) if '·一阶' not in t.text] + [word(name + '·三阶', 1035, 80, 140)],
            'party': [word('快速编队', 918, 659), word('开始战斗', 1143, 659)],
            'won': WORLD + [word('领取奖励', 720, 376)],
            'claim': lambda w: [word('可消耗精力领取对应奖励', 514, 250, 200), word('放弃奖励', 525, 508),
                                word('领取奖励', 754, 507), word(f'{w.energy}/240+', 1190, 39)] + offers,
            'result': [word('历练成坊', 638, 159)] + ([word('确认', 640, 657)] if unit == 60 else
                                                 [word('退出历练', 500, 650), word('再来一次', 780, 650)]),
        }, {
            ('world', 'f2'): 'roam', ('roam', '历练'): 'trials', ('trials', '日常筹备' if unit == 30 else '重案回顾'): 'list',
            ('list', '前往'): 'map' if unit == 30 else 'detail', ('map', '快速移动'): 'gate', ('map', 'esc'): 'world',
            ('gate', 'f'): 'detail', ('detail', '进入历练'): 'party' if unit == 60 else 'battle', ('detail', 'esc'): 'world',
            ('detail3', '进入历练'): 'battle', ('detail3', 'esc'): 'world', ('detail', '三阶'): 'detail3',
            ('party', '开始战斗'): 'battle', ('won', 'f'): 'claim',
            ('claim', '消耗x60获取2倍奖励'): lambda w: setattr(w, 'price', 60),
            ('claim', '消耗x30获取奖励'): lambda w: setattr(w, 'price', 30),
            ('claim', '领取奖励'): go('result', paid), ('result', '再来一次'): 'battle', ('result', '退出历练'): 'world',
            ('result', '确认'): 'world', ('list', 'esc'): 'world', ('trials', 'esc'): 'world', ('roam', 'esc'): 'world',
            ('battle', 'right'): lambda w: w.hints and w.hints.pop(0), ('battle', 'shift'): lambda w: w.hints and w.hints.pop(0)})
        if unit == 60:
            self.price = 60


class FakeWeek:
    count, day = 0, 1
    def done(self): return self.count
    def add(self, n): self.count += n
    def set_left(self, n): self.count = 3 - n
    def today(self): return self.day
    def week(self): return 'W1'


class TrainingTests(unittest.TestCase):
    def setUp(self):
        for name, value in (('GLANCE', .001), ('REST', .001), ('AGAIN', .001)):
            patch = unittest.mock.patch.object(Fight, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def go(self, world, plan):
        game = play(world)
        job = training.Training(game, plan)
        job.run()
        return game, job

    def test_spends_everything_double_first_and_keeps_the_reserve(self):
        world = TrainingWorld(energy=125)
        game, job = self.go(world, training.Plan('日常筹备', '资金筹集', reserve=20))
        self.assertEqual((job.runs, world.energy, game.spent, game.pending), (2, 35, {'energy': 90}, {}))
        self.assertEqual(world.now, 'world')
        clicked = [t[1] for t in world.trace]
        self.assertEqual(clicked.count('快速移动'), 1)                          # 第二次用「再来一次」
        self.assertNotIn('放弃奖励', clicked)

    def test_chosen_tier_is_selected_before_entering(self):
        world = TrainingWorld(energy=30)
        self.go(world, training.Plan('日常筹备', '资金筹集', tier=3))
        self.assertIn(('detail3', '进入历练'), world.trace)
        self.assertNotIn(('detail', '进入历练'), world.trace)

    def test_weekly_stops_at_the_limit_shown_in_the_game(self):
        world = TrainingWorld(energy=240, week=2)
        game, job = self.go(world, training.Plan('重案回顾', '永恒与瞬息', double=False))
        self.assertEqual((job.runs, world.week, world.energy, job.left_this_week - job.runs_here), (2, 0, 120, 0))

    def test_too_little_energy_never_enters(self):
        world = TrainingWorld(energy=20)
        game, job = self.go(world, training.Plan('日常筹备', '资金筹集'))
        self.assertEqual((job.runs, job.last_energy, world.now), (0, 20, 'world'))
        self.assertNotIn('进入历练', [t[1] for t in world.trace])

    def test_locked_waypoint_tells_the_user(self):
        with self.assertRaisesRegex(Stuck, '手动跑到入口'):
            self.go(TrainingWorld(locked=True), training.Plan('日常筹备', '资金筹集'))

    def test_answers_hints_and_lets_go_at_the_end(self):
        world = TrainingWorld(start='battle', hints=['化解', '闪避', '化解'])
        game = play(world)
        fight = Fight(game)
        self.assertTrue(fight.run())
        self.assertEqual(fight.answered, {'化解': 2, '闪避': 1})
        self.assertFalse(game.hands.held)

    def paused_fight(self, start='battle'):
        """打着打着停下：一局要按住左键打几下才赢，暂停菜单开着时打不动。"""
        fighting = [word('击败所有敌人0/3', 130, 180, 190), word('简化模式', 1200, 340)]
        world = Fake(start, {'battle': fighting, 'pause': [word('暂停中', 90, 60), word('继续', 115, 538), word('保留进度', 135, 597)],
                             'won': WORLD}, {('battle', 'esc'): 'pause', ('pause', 'esc'): 'battle'})
        return world, play(world), []

    def test_pausing_the_script_pauses_the_game_and_opens_it_again(self):
        world, game, did = self.paused_fight()

        def extra(page):
            if not did:
                did.append(1)
                for before in tuple(game.on_pause):         # 用户按了 F10，脚本停住以前
                    before()
                self.assertEqual(world.now, 'pause')
            elif world.now == 'battle' and ('pause', 'esc') in world.trace:
                world.now = 'won'
        with unittest.mock.patch.object(Fight, 'GLANCE', .05):
            self.assertTrue(Fight(game).run(extra=extra, seconds=30.))
        self.assertEqual([t for t in world.trace if t[1] == 'esc'], [('battle', 'esc'), ('pause', 'esc')])
        self.assertEqual(game.on_pause, [])

    def test_the_users_own_pause_is_waited_for(self):
        world, game, did = self.paused_fight()

        def extra(page):
            if not did:
                did.append(1)
                world.now = 'pause'

        def look(real=game.look):
            page = real()
            if world.now == 'pause':
                if len(did) > 1:                # 已经松手等着了，就不能再按住
                    self.assertFalse(game.hands.held)
                if not game.hands.held:
                    did.append(1)
                if len(did) > 4:
                    world.now = 'won'
            return page
        game.look = look
        with unittest.mock.patch.object(Fight, 'GLANCE', .05):
            self.assertTrue(Fight(game).run(extra=extra, seconds=30.))
        self.assertNotIn(('pause', 'esc'), world.trace)

    def test_hints_can_be_turned_off(self):
        world = TrainingWorld(start='battle', hints=['闪避'])
        with self.assertRaises(Stuck):
            Fight(play(world), Style(dodge=False)).run(seconds=.2)
        self.assertNotIn('shift', [t[1] for t in world.trace])

    def test_a_lost_fight_is_not_claimed(self):
        world = TrainingWorld(start='battle')
        world.HOLD = 1
        world.screens['won'] = [word('历练失败', 640, 160)]
        self.assertFalse(Fight(play(world)).run())

    def test_whole_step_with_accounts(self):
        week = FakeWeek()
        world = TrainingWorld(energy=70, start='claim')             # 上次停在领奖页
        self.assertIn('收尾 1 局', training.run(play(world), {'weekly': False}, week))
        self.assertEqual((world.energy, week.count), (10, 0))
        world = TrainingWorld(energy=60, week=1, start='claim')
        self.assertEqual(training.leftover(play(world), {}, week), 1)
        self.assertEqual(week.count, 1)

    def test_weekly_part_records_what_the_game_shows(self):
        week, world = FakeWeek(), TrainingWorld(energy=70, week=1)
        self.assertEqual(training.weekly(play(world), {}, week), '周本 1 次')
        self.assertEqual(week.count, 3)
        self.assertEqual(training.weekly(play(world), {}, week), '')             # 领满了不再打开
        week.count, week.day = 0, 2
        self.assertEqual(training.weekly(play(world), {'weekly_from': 5}, week), '')

    def test_unknown_result_after_paying_is_uncertain_and_not_repeated(self):
        world = TrainingWorld(energy=70, start='claim')
        world.rules[('claim', '领取奖励')] = 'odd'
        world.screens['odd'] = [word('没见过', 600, 300)]
        ctx = RunContext()
        result = Step(lambda g, p: training.run(g, p, FakeWeek()), lambda ctx: play(world, ctx),
                      id='training').run(ctx, {'weekly': False})
        self.assertEqual((result.status, result.uncertain), (Status.FAILED, True))

    def test_spending_is_added_to_what_was_spent_earlier_today(self):
        ctx = RunContext()
        ctx.partial['training'] = {'energy': 60}
        def work(game, params):
            game.promise('energy', 30)
            game.paid('energy')
            self.assertEqual(ctx.partial['training'], {'energy': 90})
            raise Stuck('后面出错了')
        result = Step(work, lambda ctx: play(Fake('world', {'world': WORLD}, {}), ctx), id='training').run(ctx, {})
        self.assertEqual((result.data, result.uncertain), ({'energy': 90}, False))


class CoffeeWorld(Fake):
    """从大世界走到咖啡工坊，做一局，领奖。空闲行程会真的减少。"""
    def __init__(self, idle=50, cost=20, start='world', result='score', shares=None):
        self.idle, self.cost, self.result, self.rounds = idle, cost, result, 0
        self.most = shares or 1
        self.shares = self.most
        top = [word('咖啡工坊', 105, 42), word('日常营业', 118, 81), word('峰值营业', 230, 81)]

        def bill(w):
            return [word('领取奖励', 865, 658), word('跳过并退出', 412, 658, 100), word(f'{w.idle}/300', 1206, 40),
                    word(f'消耗:{w.cost // w.most * w.shares}', 865, 623, 100),
                    word(f'{w.shares}/{w.most}', 638, 401)]

        def pay(w):
            w.idle -= w.cost // w.most * w.shares
            w.now = 'receipt'

        def fewer(w): w.shares -= 1
        super().__init__(start, {
            'world': WORLD, 'menu': MENU + [word('城中动向', 1100, 500)],
            'city': lambda w: [word('城中动向', 86, 44), word('万能事务', 300, 300), word(f'{w.idle}/300', 1132, 41)],
            'affairs': [word('城中动向', 85, 44), word('咖啡工坊', 300, 400), word('红藤秘弈', 600, 400)],
            'panel': [word('城中动向', 85, 44), word('咖啡工坊', 300, 400), word('红藤秘弈', 600, 400), word('快速移动', 1087, 658)],
            'door': WORLD + [word('咖啡工坊', 640, 160), word('咖啡工坊', 720, 376)],
            'help': [word('咖啡小游戏玩法', 640, 200, 200), word('确定', 640, 640)],
            'levels': lambda w: top + [word(f'{w.idle}/300', 1132, 41), word('开始制作', 1110, 640), word(str(w.cost), 600, 165)],
            'score': [word('经营评分', 640, 300), word('点击空白处继续', 640, 650, 160)], 'bill': bill,
            'receipt': [word('重新挑战', 808, 656), word('退出', 470, 656)],
            'failed': [word('营业失败', 640, 160), word('重新挑战', 808, 656), word('退出', 470, 656)],
            'cafe': [word('3:23', 640, 32)],
        }, {
            ('world', 'esc'): 'menu', ('menu', 'esc'): 'world', ('menu', '城中动向'): 'city', ('city', '万能事务'): 'affairs',
            ('affairs', '咖啡工坊'): 'panel', ('panel', '快速移动'): 'door', ('door', 'f'): 'help', ('help', '确定'): 'levels',
            ('levels', '开始制作'): 'cafe', ('score', (640, 540)): 'bill', ('bill', '领取奖励'): pay, ('bill', '跳过并退出'): 'levels',
            ('bill', coffee.MINUS): fewer, ('receipt', '退出'): 'levels', ('failed', '退出'): 'levels',
            ('levels', (1228, 41)): 'world'})

    def count(self, what): return sum(1 for _, did in self.trace if did == what)


class CoffeeTests(unittest.TestCase):
    def setUp(self):
        def make(job):
            world = job.game.camera.world
            world.rounds += 1
            world.now = world.result
        for thing, name, value in ((coffee.Coffee, 'make', make), (coffee, 'locked', lambda page, y: y > 500)):
            patch = unittest.mock.patch.object(thing, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def go(self, world, **params):
        ctx = RunContext()
        return Step(coffee.run, lambda c: play(world, c), id='coffee').run(ctx, params), ctx

    def test_walks_in_makes_one_claims_and_comes_back(self):
        world = CoffeeWorld()
        done, _ = self.go(world)
        self.assertEqual((done.status, world.now, world.idle), (Status.OK, 'world', 30))
        self.assertEqual(done.data, {'leisure': 20, 'rounds': 1})
        self.assertEqual(world.count('领取奖励'), 1)

    def test_does_not_start_what_it_cannot_afford(self):
        for world, params in ((CoffeeWorld(idle=7), {}), (CoffeeWorld(), {'budget': 10})):
            done, _ = self.go(world, **params)
            self.assertEqual((done.status, world.rounds, world.now), (Status.SKIPPED, 0, 'world'))

    def test_playing_without_claiming_costs_nothing(self):
        world = CoffeeWorld(idle=0)
        done, _ = self.go(world, claim=False, rounds=2)
        self.assertEqual((done.status, world.rounds, world.idle, world.count('领取奖励')), (Status.OK, 2, 0, 0))

    def test_peak_takes_fewer_shares_when_the_budget_is_small(self):
        world = CoffeeWorld(idle=100, cost=50, shares=5)
        done, _ = self.go(world, mode='peak', budget=30)
        self.assertEqual((done.status, world.idle), (Status.OK, 70))

    def test_two_failures_in_a_row_stop(self):
        world = CoffeeWorld(result='failed')
        done, _ = self.go(world)
        self.assertEqual((done.status, world.rounds, world.idle), (Status.FAILED, 2, 50))

    def test_claim_without_an_answer_is_not_repeated(self):
        world = CoffeeWorld(start='bill')
        world.rules['bill', '领取奖励'] = None
        done, ctx = self.go(world)
        self.assertEqual((done.status, done.uncertain, world.count('领取奖励')), (Status.FAILED, True, 1))

    def test_a_bill_that_does_not_add_up_is_not_read(self):
        base = [word('领取奖励', 865, 658), word('跳过并退出', 412, 658, 100)]
        self.assertIsNone(coffee.read_bill(page(*base, word('消耗:51', 865, 623), word('5/5', 638, 401))))
        self.assertEqual(coffee.read_bill(page(*base, word('消耗:', 780, 623), word('50', 840, 623, 30), word('5/5', 638, 401))),
                         coffee.Bill(5, 5, 50))

    def test_plans_rounds_upfront_from_idle_and_exits_without_extra_round(self):
        # 现有空闲行程 35，预算 100，设了 5 局日常（每局 20）：应提前算好只做 1 局，领完剩 15 直接退出，不再点「重新挑战」
        world = CoffeeWorld(idle=35, start='levels')
        game = play(world)
        with unittest.mock.patch.object(coffee.Coffee, 'make', lambda s: setattr(world, 'now', 'bill')):
            summary = coffee.run(game, {'mode': 'daily', 'claim': True, 'rounds': 5, 'budget': 100})
        self.assertEqual(summary, '做了 1 局，花了 20 空闲行程')
        self.assertEqual(world.idle, 15)
        self.assertTrue(any('本次计划做 1 局' in n for n in game.ctx.notes))


class TasterTests(unittest.TestCase):
    """步骤图来自 sp-auto-coffee 自带的模板。"""
    def setUp(self):
        self.config = coffee.core.load_config(coffee.CONFIG)
        self.world = CoffeeWorld(start='cafe')
        self.taster = coffee.Taster(self.config, play(self.world), False)

    def frame(self, step=None):
        import cv2
        w, h = self.config.baseline
        image = np.full((h, w, 3), 40, np.uint8)
        if step is not None:
            sign = self.config.steps[step].signature
            part = coffee.core.imread_color(sign.template_path)
            image[sign.roi.y + 20:sign.roi.y + 20 + part.shape[0], sign.roi.x + 20:sign.roi.x + 20 + part.shape[1]] = part
        small = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)

    def test_every_step_is_recognised_in_a_small_window(self):
        for number, step in enumerate(self.config.steps):
            frame = self.frame(number)
            seen = [self.taster.analyze(frame).step for _ in range(2)]
            self.assertEqual(seen[1] and seen[1].name, step.name)
        self.assertIsNone(self.taster.analyze(self.frame()).step)

    def test_settlement_is_found_by_its_words(self):
        self.world.now = 'score'
        self.assertFalse(self.taster.analyze(self.frame()).is_end)
        self.taster._blank -= 3
        self.assertTrue(self.taster.analyze(self.frame()).is_end)


class VineWorld(Fake):
    """红藤秘弈：选对手、选关、打牌（一下就打完）、结算。"""
    def __init__(self, idle=50, start='world', results=('win',), most=6):
        self.idle, self.results, self.most, self.shares, self.games = idle, list(results), most, most, 0
        head = [word('红藤秘弈', 98, 33), word('关卡选择', 106, 51)]

        def begin(w):
            w.games += 1
            w.now = 'table'

        def bill(w, dx=0):
            return [word(f'{w.shares}/{w.most}', 640, 401), word(str(w.shares * 5000), 640, 493),
                    word(str(w.shares * 5), 828 + dx, 626, 30), word('领取', 808 + dx, 659), word(f'{w.idle}/300', 1132, 41)]

        def pay(w):
            w.idle -= 5 * w.shares
            w.now += '_paid'

        def change(n):
            def act(w): w.shares = min(w.most, max(1, w.shares + n))
            return act
        won, lost = word('竞秘成功', 640, 130, 100), word('竞秘失败', 640, 130, 100)
        again, away = word('重新挑战', 810, 659, 80), word('离开', 467, 659)
        super().__init__(start, {
            'world': WORLD, 'menu': MENU + [word('城中动向', 1100, 500)], 'city': [word('城中动向', 86, 44), word('万能事务', 300, 300)],
            'affairs': [word('城中动向', 85, 44), word('咖啡工坊', 300, 400), word('红藤秘弈', 600, 400)],
            'panel': [word('城中动向', 85, 44), word('咖啡工坊', 300, 400), word('红藤秘弈', 600, 400), word('快速移动', 1087, 658)],
            'door': WORLD + [word('红藤秘弈', 640, 160), word('红藤秘弈', 720, 376)],
            'rival': [word('红藤秘弈', 98, 42), word('挑战', 1107, 632)],
            'levels': lambda w: head + [word(f'{w.idle}/300', 1132, 41), word('开始竞秘', 1118, 660, 100)],
            'saved': lambda w: head + [word(f'{w.idle}/300', 1132, 41), word('结算', 1038, 660), word('继续游戏', 1184, 660, 100)],
            'table': [word('知情者0/5', 217, 94, 80), word('出牌(4)', 816, 461)],
            'last': [word('结算', 466, 646), word('红藤尽头', 813, 646, 90)],
            'win': [won, word('点击空白处继续', 640, 666, 160)], 'loss': [lost, word('点击空白处继续', 640, 666, 160)],
            'win_bill': lambda w: [won, word('跳过', 467, 659), *bill(w)], 'loss_bill': lambda w: [lost, word('重新挑战', 649, 660, 80), *bill(w, 64)],
            'sure': [word('是否放弃本次奖励?', 640, 340, 200), word('取消', 510, 480), word('确定', 770, 480)],
            'win_bill_paid': [won, again, away], 'loss_bill_paid': [lost, again, away],
        }, {
            ('world', 'esc'): 'menu', ('menu', 'esc'): 'world', ('menu', '城中动向'): 'city', ('city', '万能事务'): 'affairs',
            ('affairs', '红藤秘弈'): 'panel', ('panel', '快速移动'): 'door', ('door', 'f'): 'rival', ('rival', '挑战'): 'levels',
            ('rival', 'esc'): 'world', ('levels', 'esc'): 'rival', ('levels', '开始竞秘'): begin, ('saved', '继续游戏'): begin,
            ('last', '结算'): 'win', ('win', '点击空白处继续'): 'win_bill', ('loss', '点击空白处继续'): 'loss_bill',
            ('win_bill', '领取'): pay, ('loss_bill', '领取'): pay, ('win_bill', vine.MORE): change(1), ('win_bill', vine.FEWER): change(-1),
            ('loss_bill', vine.FEWER): change(-1), ('win_bill', '跳过'): 'sure', ('sure', '确定'): 'win_bill_paid',
            ('loss_bill', '重新挑战'): begin, ('win_bill_paid', '重新挑战'): begin, ('loss_bill_paid', '重新挑战'): begin,
            ('win_bill_paid', '离开'): 'levels', ('loss_bill_paid', '离开'): 'levels', ('loss_bill', (426, 659)): 'levels'})

    def closer(self): return self.words()
    def count(self, what): return sum(1 for _, did in self.trace if did == what)


class VineTests(unittest.TestCase):
    def go(self, world, **params):
        def turn(seat):
            world.now = 'last' if world.results.pop(0) == 'win' else 'loss'

        def number(page, box, pattern):
            import re
            for w in world.words():
                if box[0] <= w.x <= box[2] and box[1] <= w.y <= box[3] and (m := re.search(pattern, w.text)):
                    return tuple(int(n) for n in m.groups())
        ctx = RunContext()
        with unittest.mock.patch.object(vine.Seat, 'turn', turn), unittest.mock.patch.object(vine, 'number', number):
            return Step(vine.run, lambda c: play(world, c), id='vine').run(ctx, params)

    def test_one_game_without_claiming(self):
        world = VineWorld()
        done = self.go(world)
        self.assertEqual((done.status, world.now, world.games, world.idle, world.count('领取')), (Status.OK, 'world', 1, 50, 0))
        self.assertEqual(done.data, {'rounds': 1})
        self.assertEqual(world.count('红藤尽头'), 0)

    def test_claims_only_up_to_the_budget(self):
        world = VineWorld(results=['win'] * 3, most=2)
        done = self.go(world, claim=True, budget=15)
        self.assertEqual((done.status, world.games, world.idle, done.data), (Status.OK, 2, 35, {'leisure': 15, 'rounds': 2}))

    def test_stops_when_there_is_no_leisure_left(self):
        world = VineWorld(idle=7, results=['win', 'win'])
        done = self.go(world, claim=True, budget=50)
        self.assertEqual((done.status, world.games, world.idle), (Status.OK, 1, 2))

    def test_loss_is_retried_only_when_wanted(self):
        world = VineWorld(results=['loss', 'win'])
        self.assertEqual((self.go(world, rounds=2).status, world.games, world.now), (Status.OK, 2, 'world'))
        world = VineWorld(results=['loss', 'win'])
        done = self.go(world, rounds=2, retry_loss=False)
        self.assertEqual((done.status, world.games, world.now), (Status.OK, 1, 'world'))

    def test_an_unfinished_game_is_continued(self):
        world = VineWorld(start='saved')
        self.assertEqual((self.go(world).status, world.games, world.count('结算')), (Status.OK, 1, 1))

    def test_claim_without_an_answer_is_not_repeated(self):
        world = VineWorld(start='win_bill')
        world.rules['win_bill', '领取'] = None
        done = self.go(world, claim=True)
        self.assertEqual((done.status, done.uncertain, world.count('领取')), (Status.FAILED, True, 1))

    def test_a_bill_that_does_not_add_up_is_not_paid(self):
        world = VineWorld(start='win_bill')
        real = world.screens['win_bill']
        world.screens['win_bill'] = lambda w: [w_ if w_.text != '30' else word('60', 828, 626, 30) for w_ in real(w)]
        done = self.go(world, claim=True)
        self.assertEqual((done.status, world.count('领取')), (Status.FAILED, 0))


class SeatTests(unittest.TestCase):
    """坐在牌桌前：手牌和数字由测试给，看它点了哪里。"""
    FACES = ('8Y', '8B', '3R', '5G', '5Y', '9B', '9R', 'KG')

    def setUp(self):
        self.look = Look(1, 8, 0, 100, 4, 4, 8)
        self.up = set()
        test = self

        class Table_(Fake):
            def click(self, x, y):
                if (x, y) in (vine.PLAY, vine.DISCARD):
                    self.trace.append(('table', 'play' if (x, y) == vine.PLAY else 'drop', tuple(sorted(test.up))))
                    test.look = Look(1, 8, 0, 100, test.look.plays - ((x, y) == vine.PLAY),
                                     test.look.discards - ((x, y) == vine.DISCARD), 8)
                    test.up = set()
                elif y > 500:
                    test.up ^= {(x - 300) // 80}
        self.world = Table_('table', {'table': [word('知情者0/5', 217, 94, 80), word('出牌(4)', 816, 461)]}, {})
        for name, value in (('read_look', lambda page: self.look), ('number', lambda *a: None), ('read_hand', lambda image, count: [
                Face(face, 300 + 80 * i, 600 - 30 * (i in self.up), i in self.up) for i, face in enumerate(self.FACES)])):
            patch = unittest.mock.patch.object(vine, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_raises_the_right_cards_and_submits_once(self):
        seat = vine.Seat(play(self.world))
        plan = vine_play.plan(self.FACES, Table(), 100, 4, 4, [])
        self.up = {0, 1}                    # 上次停在一半，先放下
        seat.turn()
        self.assertEqual(self.up, set())
        seat.turn()
        self.assertEqual(self.world.trace, [('table', 'drop' if plan.discard else 'play', tuple(sorted(plan.picks)))])

    def test_never_submits_what_it_could_not_check(self):
        seat = vine.Seat(play(self.world))
        with unittest.mock.patch.object(vine, 'read_hand', lambda image, count: None):
            self.assertRaises(Stuck, seat.turn)
        self.assertEqual(self.world.trace, [])


class VineScoreTests(unittest.TestCase):
    def test_score_follows_the_table(self):
        chips, mult = BASE['成对']
        got = evaluate(('5Y', '5B'), Table())
        self.assertEqual((got.name, got.score), ('成对', (chips + 10) * mult))
        self.assertEqual(evaluate(('9Y', '5Y', '6Y', '7Y', '8Y'), Table()).name, '族中秘闻')

    def test_takes_the_win_when_it_is_there(self):
        plan = vine_play.plan(('9Y', '9B', '9R', '9G', '3B', '4R', '6G', '2Y'), Table(), 100, 4, 4, [])
        self.assertFalse(plan.discard)
        self.assertEqual({0, 1, 2, 3} & set(plan.picks), {0, 1, 2, 3})
        self.assertGreaterEqual(plan.score, 100)

    def test_shop_never_buys_what_it_cannot_pay_or_place(self):
        offer = Offer('三位之冠', 4, 585, 320, '')
        self.assertIsNone(vine_shop.deal([offer], 3, Table(), 5, 7, False))
        self.assertIsNone(vine_shop.deal([offer], 20, Table(knowers=(Knower('守财奴'),) * 5), 0, 7, False))


class HotelWorld(Fake):
    """旅馆：房间里能转头、能走路。门在某个方向上，走近了门牌会升高，走到头就进下一间。"""
    LAST = 3

    def __init__(self, start='world', points=2000, lose=0, wall=0):
        self.points, self.lose, self.wall, self.room = points, lose, wall, 1
        self.yaw, self.far, self.walking, self.state = 0., 300., False, 'start'
        top = [word('希尔伯特旅馆', 98, 42, 100)]
        roam = [word('待办事项', 96, 31), word('希尔伯特旅馆', 637, 158, 120)]

        def tile(w): return roam + [word(f'每周积分{w.points}/3000', 330, 238, 200), word('希尔伯特旅馆', 384, 460, 110)]

        def won(w): w.now, w.state = ('pick', 'door') if w.room < w.LAST else ('room', 'leave')

        def fight(w):
            if w.state != 'fight':
                return
            if w.lose:
                w.lose -= 1
                w.now = 'lost'
            else:
                won(w)

        def again(w): w.now, w.state = 'room', 'fight'

        def pressed(w):
            if w.state == 'start':
                w.state = 'fight'
            elif w.state == 'leave':
                w.now = 'done'

        def leave(w):
            w.points = min(3000, w.points + 1000)
            w.now, w.room, w.state = 'world', 1, 'start'

        def resumed(w): w.now, w.far, w.yaw, w.wall = 'room', 300., 0., 0
        super().__init__(start, {
            'world': WORLD, 'gate': WORLD + [word('希尔伯特旅馆', 740, 376, 110)],
            'todo': [word('待办事项', 96, 31), word('城中漫游', 105, 52), word('城中漫游', 250, 158), word('希尔伯特旅馆', 637, 158, 120)],
            'tile': tile, 'hall': top + [word('辉煌岁月层级', 820, 655, 110)],
            'tier': top + [word('登记入住', 1097, 660)], 'saved': top + [word('续订客房', 1097, 660)],
            'pick': [word('催化剂选择', 120, 45, 90), word('确认', 1139, 662)],
            'lost': [word('战斗失败', 640, 160, 90), word('终止并结算', 471, 662, 90), word('重新挑战', 809, 662)],
            'pause': [word('暂停中', 90, 60), word('继续', 115, 538), word('保留进度', 135, 597), word('退出战斗', 135, 656)],
            'done': [word('退房离店', 300, 100), word('退出', 530, 659), word('重新挑战', 751, 659)],
            'week': [word('每周报酬', 452, 231)], 'got': [word('已获得', 640, 158), word('点击空白区域关闭', 640, 664, 160)],
            'room': self.around,
        }, {
            ('world', 'f2'): 'todo', ('todo', '希尔伯特旅馆'): 'tile', ('tile', 'esc'): 'world', ('todo', 'esc'): 'world',
            ('tile', '希尔伯特旅馆'): 'gate', ('gate', 'f'): 'hall', ('hall', '辉煌岁月层级'): 'tier', ('tier', '登记入住'): 'room',
            ('room', 'left'): fight, ('room', 'f'): pressed, ('room', 'esc'): 'pause', ('pick', 'f'): 'room',
            ('lost', '重新挑战'): again, ('pause', '保留进度'): 'saved', ('saved', '续订客房'): resumed,
            ('done', '退出'): leave, ('hall', (1236, 41)): 'world', ('tier', (1236, 41)): 'hall',
            ('hall', (84, 209)): 'week', ('week', (392, 335)): 'got', ('got', '点击空白区域关闭'): 'week', ('week', (640, 577)): 'hall'})

    def click(self, x, y):
        if self.now == 'room':
            return self._go('left')
        super().click(x, y)

    def hold(self, name, down):
        if name == 'w':
            self.walking = down
            if not down and self.place():   # 点一下走一步
                self.far = max(0., self.far - 25)

    def turn(self, dx): self.yaw += dx / 290

    def place(self):
        """目标现在在画面哪里。看不到是 None。"""
        off = (40 - self.yaw + 180) % 360 - 180
        return round(640 + 1150 * np.tan(np.radians(off))) if abs(off) < 29 else None

    def around(self, w):
        out = [word(f'{self.room}/12', 60, 111, 60), word('辉煌岁月层级难度I', 120, 170, 150)]
        x = self.place()
        if self.walking and x:
            self.far = max(0., self.far - 25) if not self.wall or self.far > 150 else self.far
        goal = {'start': '与目标交互后开启战斗', 'fight': '击败所有敌人:0/3', 'door': '选择一扇门进入下一个房间', 'leave': '交互后结算本局'}[self.state]
        out.append(word(goal, 130, 204, 190))
        if self.state == 'fight':
            return out
        if self.state == 'door':
            if self.far <= 0:
                self.room, self.state, self.far, self.yaw = self.room + 1, 'start', 300., 0.
                return self.around(w)
            if x and self.far > 30:
                out.append(word('战斗', x, round(self.far * .8) + 24, 40))
        elif x:
            name = {'start': '战斗', 'leave': '退房离店'}[self.state]
            if self.far > 60:
                out.append(word(name, x, round(self.far * .8) + 24, 60))
            else:
                out.append(word({'start': '开启战斗', 'leave': '退房离店'}[self.state], 740, 376, 80))
        return out

    def count(self, what): return sum(1 for _, did in self.trace if did == what)


class HotelTests(unittest.TestCase):
    def test_fight_habits_come_from_the_settings(self):
        style = hotel.Stay(play(HotelWorld()), {'guard': False}).style
        self.assertEqual((style.guard, style.dodge), (False, True))

    def setUp(self):
        for thing, name, value in ((hotel, 'confirm_lit', lambda page: True), (sight, 'lit', lambda page, y: True),
                                   (crossing, 'GIVE_UP', 4.), (crossing, 'STUCK', .1), (crossing, 'LOST', .05), (crossing, 'THROUGH', .3),
                                   (gauge, 'turned', lambda before, after: None), (Fight, 'GLANCE', .05)):
            patch = unittest.mock.patch.object(thing, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def go(self, world, **params):
        return Step(hotel.run, lambda c: play(world, c), id='hotel').run(RunContext(), params)

    def test_one_stay_and_the_weekly_reward(self):
        world = HotelWorld()
        with unittest.mock.patch.object(hotel, 'ticked', lambda page, x: ('week', (392, 335)) in world.trace):
            done = self.go(world)
        self.assertEqual((done.status, world.points, world.now), (Status.OK, 3000, 'world'), done.message)
        self.assertIn('每周报酬已领', done.message)
        self.assertEqual(world.count('重新挑战'), 0)

    def test_a_reward_that_was_not_paid_is_not_written_down(self):
        world = HotelWorld(points=3000)
        world.rules['week', (392, 335)] = None
        games = []
        done = Step(lambda game, params: games.append(game) or hotel.run(game, params), lambda c: play(world, c), id='hotel') \
            .run(RunContext(), {})
        self.assertIn('每周报酬没领到', done.message)
        self.assertNotIn('hotel_claimed', games[0].facts)

    def test_a_full_week_is_played_only_when_asked(self):
        world = HotelWorld(points=3000)
        self.go(world, claim=False)
        self.assertEqual(world.count('登记入住'), 0)
        world = HotelWorld(points=3000)
        done = self.go(world, anyway=True)
        self.assertEqual((done.status, world.count('登记入住'), world.count((84, 209)), world.now), (Status.OK, 1, 0, 'world'), done.message)

    def test_going_back_never_starts_a_new_stay(self):
        world = HotelWorld(start='room', wall=1)
        world.rules['pause', '保留进度'] = 'tier'
        done = self.go(world, runs=1, claim=False)
        self.assertEqual((done.status, world.count('登记入住')), (Status.FAILED, 0))

    def test_a_fight_that_did_not_start_is_asked_for_again(self):
        world = HotelWorld(start='room')
        real, missed = world.rules['room', 'f'], []

        def pressed(w):
            if w.state == 'start' and not missed:
                missed.append(1)
            else:
                real(w)
        world.rules['room', 'f'] = pressed
        done = self.go(world, runs=1, claim=False)
        self.assertEqual((done.status, world.count('保留进度')), (Status.OK, 0), done.message)

    def test_which_difficulty_is_on_is_read_from_the_glow(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        for x, light in zip(hotel.TABS, (26, 41, 77, 36, 35)):
            image[660:690, x - 20:x + 20] = light
        self.assertEqual(hotel.difficulty_on(Page(image, lambda image: [], 0.)), 3)
        self.assertEqual(hotel.difficulty_on(Page(np.zeros_like(image), lambda image: [], 0.)), 0)

    def test_events_only_take_the_free_choice(self):
        def ask(*rows, said=()):
            words = [word('随机事件', 546, 256, 60), *(word(t, 900, 347 + 46 * i, 100) for i, t in enumerate(rows)), *said]
            world = Fake('talk', {'talk': words}, {})
            stay = hotel.Stay(play(world), {})
            try:
                stay.answer(stay.game.look())
            except hotel.Lost:
                return None
            return world.trace[-1][1]
        self.assertEqual(ask('食肉者狂欢', '减脂沙拉'), '食肉者狂欢')
        self.assertEqual(ask('无能为力', '建议住下'), '建议住下')
        self.assertEqual(ask('挂断电话'), '挂断电话')
        self.assertIsNone(ask('买下它', '不买'))
        self.assertIsNone(ask(said=[word('这一步要消耗60精力', 640, 600, 300)]))

    def test_a_lost_fight_is_tried_again_but_not_forever(self):
        world = HotelWorld(start='room', lose=1)
        done = self.go(world, runs=1, claim=False)
        self.assertEqual((done.status, world.count('重新挑战')), (Status.OK, 1), done.message)
        world = HotelWorld(start='room', lose=9)
        done = self.go(world, runs=1)
        self.assertEqual((done.status, world.now, world.count('重新挑战'), world.count('终止并结算')), (Status.FAILED, 'lost', 2, 0))

    def test_a_blocked_door_is_left_and_the_room_is_continued(self):
        world = HotelWorld(start='room', wall=1)
        done = self.go(world, runs=1, claim=False)
        self.assertEqual((done.status, world.count('保留进度'), world.count('续订客房')), (Status.OK, 1, 1), done.message)
        self.assertEqual(world.count('退出战斗'), 0)

    def test_door_rules(self):
        a, b, c = sight.Door('hard', 600, 100), sight.Door('normal', 900, 100), sight.Door('supply', 300, 100)
        self.assertEqual(sight.choose([a, b, c], 2, 12), b)
        self.assertEqual(sight.choose([a, b, c], 3, 12), c)
        self.assertEqual(sight.choose([a, sight.Door('final', 1, 1)], 11, 12).kind, 'final')
        self.assertIsNone(sight.choose([c], 2, 12))
        self.assertEqual(sight.choose([c], 2, 12, loose=True), c)
        self.assertEqual([sight.kind_of(t) for t in ('战斗', '精英战斗', '首领战斗', '卜给商店', '随机事件', '开启战斗', '击败所有敌人')],
                         ['normal', 'hard', 'final', 'supply', 'event', '', ''])

    def test_far_doors_are_found_by_their_swords(self):
        """第 5 间一进门，对面的门字太小读不出。"""
        icon = sight.picture('hotel_battle')
        image = np.full((720, 1280, 3), 45, np.uint8)
        for x, size, tint in ((300, 16, (0, 0, 40)), (900, 24, (60, 0, 0))):      # 红的普通，蓝的困难
            small = sight.cv2.resize(icon, (size, round(size * icon.shape[0] / icon.shape[1])), interpolation=sight.cv2.INTER_AREA)
            h = small.shape[0]
            image[190:190 + h, x:x + size] = np.clip(small.astype(int) * 4 // 5 + np.array(tint), 0, 255)
        found = sorted(sight.doors(Page(image, lambda image: [], 0.)), key=lambda d: d.x)
        self.assertEqual([d.kind for d in found], ['normal', 'hard'])
        self.assertTrue(abs(found[0].x - 308) < 4 and abs(found[1].x - 912) < 4 and all(abs(d.y - 200) < 8 for d in found))
        self.assertEqual(sight.doors(Page(np.full((720, 1280, 3), 45, np.uint8), lambda image: [], 0.)), [])

    def test_a_door_on_the_left_is_not_taken_for_the_task(self):
        words = [word('选择一扇门进入下一个房间', 130, 204, 190), word('补给商店', 250, 120, 64), word('随机事件', 130, 226, 60)]
        world = Fake('room', {'room': words}, {})
        self.assertEqual([d.kind for d in sight.doors(play(world).look())], ['supply'])

    def test_turning_is_measured(self):
        rng = np.random.default_rng(1)
        wide = np.kron(rng.integers(0, 255, (120, 400), np.uint8), np.ones((6, 6), np.uint8))
        wide = np.dstack([wide] * 3)
        real = self._turned(wide[:, 400:1680], wide[:, 600:1880])
        self.assertAlmostEqual(real, gauge.degrees(740, 540), delta=1.)
        self.assertEqual((gauge.scale(2900, 10.), gauge.scale(2900, 43.), gauge.scale(2900, 20.)), (gauge.NORMAL, gauge.FAST, None))

    def test_check_in_returns_when_already_in_room(self):
        for start in ('pick', 'room'):
            world = HotelWorld(start=start)
            hotel.Stay(play(world), {}).check_in()
            self.assertEqual(world.trace, [])

    def test_check_in_returns_when_level_click_enters_room_directly(self):
        world = HotelWorld(start='hall')
        world.rules['hall', '辉煌岁月层级'] = 'pick'
        hotel.Stay(play(world), {}).check_in()
        self.assertEqual(world.trace, [('hall', '辉煌岁月层级')])

    def test_check_in_returns_if_room_appears_before_clicking_confirm(self):
        world = HotelWorld(start='tier')
        seen = []
        orig_tier = world.screens['tier']

        def shifting_tier(w):
            seen.append(1)
            if len(seen) >= 3:
                w.now = 'pick'
                return w.screens['pick']
            return orig_tier

        world.screens['tier'] = shifting_tier
        hotel.Stay(play(world), {}).check_in()
        self.assertEqual(world.count('登记入住'), 0)

    def test_check_in_matches_level_without_suffix_and_without_confusion(self):
        world = HotelWorld(start='hall')
        top = [word('希尔伯特旅馆', 98, 42, 100)]
        world.screens['hall'] = top + [word('窃语与秘辛层级', 820, 655, 110), word('辉煌岁月', 1050, 655, 110)]
        world.rules['hall', '辉煌岁月'] = 'tier'
        hotel.Stay(play(world), {'level': 'glory'}).check_in()
        self.assertEqual(world.count('辉煌岁月'), 1)
        self.assertEqual(world.count('登记入住'), 1)

    def test_look_hotel_page_tolerates_icon_noise_and_wider_box(self):
        world = HotelWorld(start='todo')
        world.screens['todo'] = [word('待办事项', 96, 31), word('城中漫游', 105, 52), word('企希尔伯特旅馆', 550, 130, 120)]
        world.rules['todo', '企希尔伯特旅馆'] = 'tile'
        hotel.look_hotel_page(play(world))
        self.assertEqual(world.now, 'tile')
        self.assertEqual(world.trace, [('todo', '企希尔伯特旅馆')])

    _turned = staticmethod(gauge.turned)


class SupplyTests(unittest.TestCase):
    def test_best_quality_first_and_healing_when_hurt(self):
        shown = [supply.Item('甲', 80, 4, False, 0, 0), supply.Item('乙', 40, 4, False, 0, 0), supply.Item('恢复药', 30, 2, False, 0, 0),
                 supply.Item('丙', 10, 4, True, 0, 0)]
        self.assertEqual(supply.pick(shown, 100, set(), False).name, '乙')
        self.assertEqual(supply.pick(shown, 100, set(), True).name, '恢复药')
        self.assertIsNone(supply.pick(shown, 20, set(), False))

    def test_does_not_buy_when_the_price_differs_or_it_costs_energy(self):
        bright = np.full((720, 1280, 3), 200, np.uint8)
        read = lambda *words: Page(bright, lambda image: [Word(w.text, tuple(round((v - o) * 2) for v, o in zip(w.box, (896, 533) * 2)))
                                                          for w in words], time.monotonic())
        self.assertEqual(supply.buy_button(read(word('60', 1100, 600), word('购买', 1100, 660)), 60), (1100, 660))
        self.assertIsNone(supply.buy_button(read(word('90', 1100, 600), word('购买', 1100, 660)), 60))
        self.assertIsNone(supply.buy_button(read(word('60', 1100, 600), word('消耗体力', 1000, 600), word('购买', 1100, 660)), 60))


class GiftWorld(Fake):
    """赠礼：bag 是背包里的（格子颜色, 礼物名），stock 是商店里买得到的。"""
    NAME, GOLD = '阿芙', '观赏型液银生物'

    def __init__(self, bag=(), shared=9, left=3, bond=2, coins=50000, stock=True, crew=('劳伦', '阿芙', '蓝舌')):
        self.bag, self.shared, self.left, self.bond, self.coins = list(bag), shared, left, bond, coins
        self.crew, self.who, self.chosen, self.bought, self.scrolled = crew, 0, None, 0, 0
        self.lag, self.slow = 0, ()             # 在 slow 这几页动手以后，前 lag 眼看到的还是旧画面
        self.eye, self.until, self.before = 0, 0, []
        self.stale, self.name_until = '', 0     # 赠礼页换了格子，名字还停在上一件
        self.lefts = {name: left for name in crew}
        self.faces, self.load = True, 1
        self.order = 1                          # 购买页上选了几个
        self.cheer = ''                         # 刚送完时右边冒出来的字
        self.many, self.closes = True, True     # 同一格能不能点好几下；送完会不会退出赠礼页
        side = [word('默契等级', 1190, 110, 80)]

        def profile(w):
            return [word('侧写', 85, 32), word(crew[w.who], 125, 52), word('赠礼', 562, 162), word(str(w.bond), 455, 230, 30)]

        def visitor(w):
            return side + [word(crew[w.who], 1060, 153), word('赠送礼物', 995, 375, 80), word('更换访客', 980, 423, 80), word('离开', 970, 475)]

        def bag_page(w):
            out = side + [word(crew[w.who], 1060, 153), word('赠送礼物', 106, 43, 80), word(crew[w.who] + '今日可接受', 1185, 481, 120),
                          word(f'{w.lefts[crew[w.who]]}/3(+0)', 1200, 507), word(f'今日可赠送:{w.shared}', 1190, 537, 120)]
            out += [word(str(w.stack(i)), 90 + round(63.33 * i), 609, 12) for i in range(len(w.piles())) if i != w.chosen]
            if w.chosen is None:
                return out + [word('请选择要赠送的礼物', 1178, 664, 150)]
            return out + [word('赠送', 1168, 659), word('清空选择', 991, 658, 80), word(w.stale if w.eye < w.name_until else w.piles()[w.chosen][1], 220, 446, 120),
                          word(f'{w.load}/{w.stack(w.chosen)}', 73 + round(63.33 * w.chosen), 609, 30)]

        def step(n):
            def go(w): w.who = min(max(w.who + n, 0), len(crew) - 1)
            return go

        def send(w):
            name = crew[w.who]
            item = w.piles()[w.chosen]
            for _ in range(w.load):
                w.bag.remove(item)
            w.lefts[name] -= w.load
            w.left, w.shared = w.left - w.load, w.shared - w.load
            w.cheer, w.chosen = f'{name}默契度+{400 * w.load}', None
            w.now = 'office' if w.closes else 'got'

        def buy(w):
            w.coins, w.bought, w.now = w.coins - 10000 * w.order, w.bought + w.order, 'bought'
            w.bag += [('gold', self.GOLD)] * w.order

        def more(n):
            def go(w): w.order = max(1, w.order + n)
            return go

        def card(w): w.now, w.order = 'offer', 1
        def unpick(w): w.chosen = None
        def out(w): w.now, w.chosen = 'visitor', None
        def shop(w): return [word('银河商港', 100, 42), word('礼物', 200, 120), word('花束', 400, 120)]
        super().__init__('world', {
            'world': WORLD, 'menu': MENU + [word('同谋', 757, 382), word('背包', 373, 398), word('银河商港', 979, 382, 80)],
            'partner': profile, 'visitor': visitor, 'bag': bag_page, 'got': GAINED, 'bought': GAINED,
            'ask': lambda w: [word(f'是否返回事务所,向{crew[w.who]}赠送礼物?', 640, 352, 300), word('取消', 525, 426), word('确认', 754, 426)],
            'office': lambda w: WORLD + [word('互动', 720, 350), word('对话', 720, 401)] + ([word(w.cheer, 1155, 271, 130)] if w.cheer else []), 'words': [word('你来了', 640, 600)],
            'shop': shop, 'list': lambda w: shop(w) + [word(str(w.coins), 1106, 40, 50)] + ([word(self.GOLD, 400, 300, 130)] if stock else [word('永生花束', 400, 300, 90)]),
            'offer': lambda w: [word(str(w.coins), 1216, 40, 50), word('道具详情', 363, 194), word(self.GOLD, 626, 235, 130), word(f'兑换数量:{w.order}', 605, 393, 90),
                                word(str(10000 * w.order), 905, 393, 50), word('限购:99/99', 640, 463, 80), word('取消', 525, 508), word('确认', 754, 508)],
        }, {
            ('world', 'esc'): 'menu', ('menu', 'esc'): 'world', ('menu', '同谋'): 'partner', ('partner', 'e'): step(1),
            ('partner', 'q'): step(-1), ('partner', 'esc'): 'menu', ('partner', '赠礼'): 'ask', ('ask', '确认'): 'office',
            ('ask', '取消'): 'partner', ('office', 'f'): 'words', ('words', (640, 400)): 'visitor', ('visitor', '赠送礼物'): 'bag',
            ('visitor', '离开'): 'world', ('bag', '赠送'): send, ('bag', '清空选择'): unpick, ('bag', (1231, 41)): out,
            ('got', '点击空白处关闭'): 'bag', ('menu', '银河商港'): 'shop', ('shop', '礼物'): 'list', ('list', self.GOLD): card,
            ('offer', '确认'): buy, ('offer', (860, 428)): more(1), ('offer', '取消'): 'list', ('bought', '点击空白处关闭'): 'list', ('list', 'esc'): 'menu', ('offer', 'esc'): 'list', ('shop', 'esc'): 'menu'})

    def piles(self):
        """赠礼页的格子：同一种礼物叠在一起。"""
        return list(dict.fromkeys(self.bag))

    def stack(self, i): return self.bag.count(self.piles()[i])

    def words(self):
        return self.before if self.eye < self.until else super().words()

    def _late(self):
        if self.now in self.slow:
            self.before, self.until = super().words(), self.eye + self.lag

    def key(self, name):
        self._late()
        super().key(name)

    def click(self, x, y):
        self._late()
        if self.now == 'bag' and self.chosen is not None:
            self.stale = self.piles()[self.chosen][1]
        if self.now == 'bag' and y == 594:
            self.trace.append(('bag', 'tile'))
            spot = round((x - 73) / 63.33)
            self.load = min(self.load + 1, self.stack(spot)) if spot == self.chosen and self.many else 1
            self.chosen = spot
            if 'name' in self.slow:
                self.name_until = self.eye + self.lag * 2 if self.stale else 0
            return
        if self.now == 'partner' and y == gift.BAR:
            self.trace.append(('partner', 'face'))
            self.who = round((x - 320) / 80)
            return
        super().click(x, y)

    def orders(self): return self.trace.count(('offer', '确认'))
    def count(self, what): return sum(1 for _, did in self.trace if did == what)


def watched(world, ctx):
    """每看一眼，假游戏就记一次，用来模拟画面换得慢。"""
    game = play(world, ctx)
    look = game.look

    def once(*args, **how):
        world.eye += 1
        return look(*args, **how)
    game.look = once

    def wait(test, seconds=8., every=.25):      # 按看了几眼算，不按时间算：电脑忙的时候结果也一样
        for _ in range(8 + 2 * world.lag):
            if got := test(game.look()):
                return got
            game.brush(game.seen)
        return None
    game.wait = wait
    return game


class GiftTests(unittest.TestCase):
    def setUp(self):
        patch = unittest.mock.patch.object(gift, 'keep')       # 测试里不留截图
        patch.start()
        self.addCleanup(patch.stop)

    def go(self, world, **params):
        """返回结果。礼物栏的格子由假游戏直接给出，看颜色另有测试。"""
        def seen(_):
            return [gift.Tile(round(73 + 63.33 * i), tier, item == world.GOLD) for i, (tier, item) in enumerate(world.piles())]

        def heads(_): return {n: 320 + 80 * i for i, n in enumerate(world.crew) if n in gift.FACES} if world.faces else {}
        names = params.pop('names', (world.NAME,))
        only = {slot: (names[i] if i < len(names) else '') for i, slot in enumerate(gift.SLOTS)}
        with unittest.mock.patch.multiple(gift, tiles=seen, faces=heads, plus=lambda _: (860, 428)):
            return Step(gift.run, lambda ctx: watched(world, ctx), gift.cannot, 'gift').run(RunContext(), {**only, **params})

    def test_sends_until_the_daily_limit(self):
        world = GiftWorld([('blue', '糖果礼盒')] + [('gold', GiftWorld.GOLD)] * 4)
        done = self.go(world)
        self.assertEqual((done.status, done.message), (Status.OK, '送出 3 份'))
        self.assertEqual((world.left, world.shared, world.now, len(world.bag)), (0, 6, 'world', 2))

    def test_gifts_already_given_today_count(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 4, left=2)
        self.assertEqual(self.go(world, each=2).message, '送出 1 份')
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 4, left=0)
        self.assertEqual(self.go(world).status, Status.SKIPPED)

    def test_a_gift_they_do_not_like_is_put_back(self):
        world = GiftWorld([('gold', '永生花束'), ('', GiftWorld.GOLD)])     # 第二格颜色没看准，靠名字认出来
        self.assertEqual(self.go(world, each=1).message, '送出 1 份')
        self.assertEqual(world.bag, [('gold', '永生花束')])

    def test_enough_means_no_shopping(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual((world.bought, world.count('银河商港')), (0, 0))

    def test_sends_what_there_is_then_buys_exactly_what_is_missing(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)])
        done = self.go(world)
        self.assertEqual((done.message, world.bought, done.data['coins'], world.bag), ('送出 3 份，补买花了 20000 古董币', 2, 20000, []))
        self.assertEqual([did for did in world.trace if did in (('bag', '赠送'), ('offer', '确认'))], [('bag', '赠送'), ('offer', '确认'), ('bag', '赠送')])   # 一次买 2 个
        world = GiftWorld([('gold', GiftWorld.GOLD)], left=2)           # 今天已经收过 1 份，只缺 1 个
        self.assertEqual((self.go(world).message, world.bought), ('送出 2 份，补买花了 10000 古董币', 1))

    # 份数一律以赠礼页上显示的为准：这个人还能收几份、今天合计还能送几份、每人设定几份，取最小的
    def test_the_total_left_today_limits_sending_and_buying(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3, shared=1)
        self.assertEqual((self.go(world).message, world.shared, world.bought), ('送出 1 份', 0, 0))
        world = GiftWorld(shared=1)                                     # 合计只剩 1 份，最多买 1 个
        self.assertEqual((self.go(world).message, world.bought), ('送出 1 份，补买花了 10000 古董币', 1))
        world = GiftWorld(left=2, shared=12)                            # 合计上限显示 12
        self.assertEqual((self.go(world, each=2).message, world.bought), ('送出 1 份，补买花了 10000 古董币', 1))

    def test_someone_full_today_is_passed_over_without_buying(self):
        world = GiftWorld(crew=('劳伦', '阿芙', '法索'))
        world.lefts['阿芙'] = 0
        self.assertEqual((self.go(world, names=('阿芙', '法索')).message, world.bought), ('送出 3 份，补买花了 30000 古董币', 3))
        self.assertEqual(world.lefts, {'劳伦': 3, '阿芙': 0, '法索': 0})

    def test_no_gifts_left_today_ends_everything(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3, shared=0, crew=('劳伦', '阿芙', '法索'))
        self.assertEqual(self.go(world, names=('阿芙', '法索')).status, Status.SKIPPED)
        self.assertEqual((world.count('赠送'), world.count('银河商港'), world.count('赠礼')), (0, 0, 1))      # 第二位不用再去

    def test_full_bond_on_the_gift_page_means_no_buying(self):
        world = GiftWorld()
        page = world.screens['bag']
        world.screens['bag'] = lambda w: [word('10', 1190, 150, 30)] + page(w)        # 侧写上没看出来，赠礼页上才看到满级
        self.go(world)
        self.assertEqual((world.count('赠送'), world.count('银河商港')), (0, 0))

    def test_unreadable_or_wrong_counts_stop(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        page = world.screens['bag']
        world.screens['bag'] = lambda w: [x for x in page(w) if '可赠送:' not in x.text]
        self.assertEqual((self.go(world).status, world.count('赠送'), world.count('银河商港')), (Status.FAILED, 0, 0))
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)               # 送完以后读不清：不猜，不再送
        page2 = world.screens['bag']
        world.screens['bag'] = lambda w: [x for x in page2(w) if not w.count('赠送') or '可赠送:' not in x.text]
        done = self.go(world, each=1)
        self.assertEqual((done.status, done.uncertain, world.count('赠送')), (Status.FAILED, True, 1))

    def test_bought_gifts_must_show_up(self):
        for bag, bought in (([('gold', GiftWorld.GOLD)], 2), ([], 3)):
            world = GiftWorld(bag)

            def lost(w): w.coins, w.bought, w.now = w.coins - 10000 * w.order, w.bought + w.order, 'bought'       # 扣了钱，背包里没有
            world.rules[('offer', '确认')] = lost
            done = self.go(world)
            self.assertEqual((done.status, done.fatal, world.bought), (Status.FAILED, True, bought))      # 停下，不再买

    def test_shopping_stops_at_the_limit_or_when_money_runs_out(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)])
        done = self.go(world, coins=10000)
        self.assertEqual((world.bought, done.message), (1, '送出 2 份，补买花了 10000 古董币；阿芙 的礼物不够'))
        for options in (dict(coins=9999), dict(restock=False)):
            world = GiftWorld([('gold', GiftWorld.GOLD)])
            self.assertIn('送出 1 份', self.go(world, **options).message)
            self.assertEqual(world.count('银河商港'), 0)
        world = GiftWorld([('gold', GiftWorld.GOLD)], coins=9000)
        self.assertIn('送出 1 份', self.go(world).message)
        self.assertEqual(world.bought, 0)

    def test_none_in_the_bag_means_buying_all_three(self):
        world = GiftWorld([('gold', '永生花束')])                       # 有别的礼物，没有对方喜欢的
        self.assertEqual((self.go(world).message, world.bought), ('送出 3 份，补买花了 30000 古董币', 3))

    def test_no_heart_means_no_gift(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        world.GOLD = '没有爱心'                                         # 表里写着喜欢，游戏里却没有爱心
        self.assertIn('送出 0 份', self.go(world).message)
        self.assertEqual((world.count('赠送'), len(world.bag)), (0, 3))

    def test_special_gifts_are_left_alone(self):
        world = GiftWorld([('gold', '石英仪器套组')] + [('gold', GiftWorld.GOLD)] * 3)
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual(world.bag, [('gold', '石英仪器套组')])

    def test_two_people_who_like_the_same_gift(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 4, crew=('劳伦', '阿芙', '法索'))
        self.assertEqual((self.go(world, names=('阿芙', '法索')).message, world.bought), ('送出 6 份，补买花了 20000 古董币', 2))

    def test_shop_without_the_gift_does_not_stop_the_rest(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)], stock=False)
        done = self.go(world)
        self.assertEqual((done.status, world.bought, world.now), (Status.OK, 0, 'world'))

    def test_an_unconfirmed_purchase_is_not_repeated(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)])
        world.rules[('offer', '确认')] = None
        done = self.go(world)
        self.assertEqual((done.status, done.uncertain, world.orders()), (Status.FAILED, True, 1))

    def test_people_who_need_nothing(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)], bond=10)
        self.assertEqual(self.go(world).status, Status.SKIPPED)
        world = GiftWorld([('gold', GiftWorld.GOLD)])
        self.assertEqual(self.go(world, names=('摩戈',)).status, Status.SKIPPED)
        self.assertEqual(world.count('赠礼'), 0)
        self.assertEqual(self.go(GiftWorld(), names=()).status, Status.FAILED)

    def test_a_name_misread_by_one_character(self):
        class Flowers(GiftWorld):
            GOLD = '永生花束'
        world = Flowers([('gold', '永生花束')], crew=('劳伦', '厄什票', '蓝舌'))        # 实机把「厄什栗」认成这样
        self.assertEqual(self.go(world, names=('厄什栗',), each=1).message, '送出 1 份')
        self.assertEqual(world.count('取消'), 0)
        self.assertEqual([gift.who_is(t) for t in ('厄什票', '是否返回事务所,向厄什栗赠送礼物?', '边沁', '边心', '灰姑娘')],
                         ['厄什栗', '厄什栗', '边沁', '', ''])

    # 点完后前几眼还是旧画面：四处都要等换完再读
    def test_slow_screen_when_turning_partners(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3, crew=('劳伦', '格林', '阿芙', '蓝舌'))
        world.lag, world.slow = 4, ('partner',)
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual(world.count('取消'), 0)                          # 没有点到别人的赠礼

    def test_slow_screen_when_buying(self):
        world = GiftWorld()
        world.lag, world.slow = 4, ('list', 'offer', 'bought')
        self.assertEqual((self.go(world).message, world.bought, world.orders()), ('送出 3 份，补买花了 30000 古董币', 3, 1))

    def test_lost_clicks_on_plus(self):
        def flaky(lost):
            world, presses = GiftWorld(), []

            def more(w):
                presses.append(1)
                if len(presses) > lost:         # 前几下没反应
                    w.order += 1
            world.rules[('offer', (860, 428))] = more
            return self.go(world), world
        done, world = flaky(2)
        self.assertEqual((done.message, world.bought, world.orders()), ('送出 3 份，补买花了 30000 古董币', 3, 1))
        done, world = flaky(99)                 # 一直没反应：停下，不买
        self.assertEqual((world.bought, world.orders(), world.count((860, 428))), (0, 0, 3))
        self.assertIn('数量还是 1', done.message)

    def test_paused_on_the_purchase_page_then_carries_on(self):
        import threading
        from dragon.pause import Pause
        world, pause, done = GiftWorld(), Pause(), []

        def more(w):
            w.order += 1
            if w.order == 2:
                pause.pause()                   # 数量加到一半按了 F10
        world.rules[('offer', (860, 428))] = more

        def rig(ctx):
            game = watched(world, ctx)
            game.gate, game.held = pause.hold, pause.total
            return game
        with unittest.mock.patch.multiple(gift, tiles=lambda _: [gift.Tile(round(73 + 63.33 * i), 'gold', True) for i in range(len(world.piles()))],
                                          faces=lambda _: {}, plus=lambda _: (860, 428)):
            work = threading.Thread(target=lambda: done.append(Step(gift.run, rig, gift.cannot, 'gift').run(RunContext(), {'first': '阿芙'})))
            work.start()
            for _ in range(200):
                if pause.paused:
                    break
                time.sleep(.05)
            time.sleep(.3)
            self.assertEqual((world.order, world.orders()), (2, 0))     # 停住了
            pause.resume()
            work.join(30)
        self.assertEqual((done[0].message, world.bought), ('送出 3 份，补买花了 30000 古董币', 3))

    def test_a_purchase_page_that_does_not_add_up_is_not_confirmed(self):
        def price(w): return [word('道具详情', 363, 194), word(w.GOLD, 626, 235, 130), word(f'兑换数量:{w.order}', 605, 393, 90),
                              word(str(12000 * w.order), 905, 393, 50), word('取消', 525, 508), word('确认', 754, 508)]
        def other(w): return [word('道具详情', 363, 194), word('限量口红', 626, 235, 130), word(f'兑换数量:{w.order}', 605, 393, 90),
                              word(str(10000 * w.order), 905, 393, 50), word('取消', 525, 508), word('确认', 754, 508)]
        for screen in (price, other):
            world = GiftWorld()
            world.screens['offer'] = screen
            done = self.go(world)
            self.assertEqual((done.status, world.orders(), world.bought), (Status.OK, 0, 0))
            self.assertIn('商店没走通', done.message)

    def test_slow_screen_when_choosing_a_gift(self):
        world = GiftWorld([('gold', '永生花束'), ('gold', GiftWorld.GOLD)])
        world.lag, world.slow = 4, ('bag', 'name')
        self.assertEqual(self.go(world, each=2).message, '送出 2 份，补买花了 10000 古董币')   # 名字记错格子就会少买
        self.assertEqual(world.bag, [('gold', '永生花束')])

    def test_wrong_change_in_money_or_counts_stops_without_a_second_try(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)])

        def dear(w): w.coins, w.now = w.coins - 30000, 'bought'
        world.rules[('offer', '确认')] = dear
        done = self.go(world)
        self.assertEqual((done.status, done.uncertain, world.orders()), (Status.FAILED, True, 1))
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)

        def twice(w): w.lefts['阿芙'], w.shared, w.chosen = 1, 7, None
        world.rules[('bag', '赠送')] = twice
        done = self.go(world)
        self.assertEqual((done.status, done.uncertain, world.count('赠送')), (Status.FAILED, True, 1))

    def test_picks_the_person_by_face_and_sends_all_at_once(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 4)
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual((world.count('face'), world.count('e'), world.count('赠送')), (1, 0, 1))

    def test_turns_pages_when_the_face_is_not_recognised(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        world.faces = False
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual((world.count('face'), world.now), (0, 'world'))

    def test_a_face_further_along_the_row(self):
        """一屏只看得到几位：点最边上的，那排头像跟着移过去。"""
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3, crew=gift.FACES)
        world.NAME, names = '边沁', list(gift.FACES)

        def near(_):
            first = max(0, min(world.who - 3, len(names) - 8))
            return {n: 320 + 80 * i for i, n in enumerate(names[first:first + 8])}

        def tap(x, y, old=world.click):
            if world.now == 'partner' and y == gift.BAR:
                world.trace.append(('partner', 'face'))
                world.who = names.index(list(near(0))[round((x - 320) / 80)])
            else:
                old(x, y)
        world.click = tap
        with unittest.mock.patch.object(gift, 'faces', near):
            giver = gift.Giver(watched(world, RunContext()))
            self.assertEqual(gift.partner(giver.find('边沁')), '边沁')
            self.assertEqual(gift.partner(giver.find('阿芙')), '阿芙')
        self.assertEqual(world.count('face'), 7)            # 去 3 下，回来 4 下
        self.assertEqual(world.count('e'), 0)

    def test_sends_one_by_one_when_a_tile_takes_only_one(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 4)
        world.many = False
        self.assertEqual(self.go(world).message, '送出 3 份')
        self.assertEqual((world.count('赠送'), world.shared, len(world.bag)), (3, 6, 1))

    def test_the_gift_page_may_stay_open(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        world.closes = False
        self.assertEqual(self.go(world).message, '送出 3 份')

    def test_nobody_to_talk_to_after_the_last_gift(self):
        for left, status in ((3, Status.OK), (1, Status.FAILED)):       # 收满了才算数；没收满就打不开，停下
            world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
            world.rules[('office', 'f')] = lambda w: setattr(w, 'now', w.now if w.cheer else 'words')
            done = self.go(world, each=left)
            self.assertEqual((done.status, world.count('赠送'), done.uncertain), (status, 1, status is Status.FAILED))

    def test_a_dead_send_button_is_not_pressed_again(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)
        world.rules[('bag', '赠送')] = None
        done = self.go(world)
        self.assertEqual((done.status, done.uncertain, world.count('赠送')), (Status.FAILED, True, 1))

    def test_order_and_names(self):
        self.assertEqual(gift.DAY, 9)
        self.assertEqual(gift.order({'first': '阿芙'})[0], '阿芙')
        self.assertEqual(gift.order({'first': '阿芙', 'second': '阿芙', 'third': '蓝舌'}), ['阿芙', '蓝舌'])
        self.assertTrue(gift.cannot({}))
        self.assertEqual(len(gift.PARTNERS), 19)
        self.assertEqual(gift.called('《科学前沿》合订本'), '科学尖端(合订本)')
        self.assertEqual((gift.called('大耳免奶糖'), gift.called('礼物')), ('大耳兔牛奶糖', ''))

    def test_tiles_by_colour(self):
        import cv2
        hsv = np.zeros((720, 1280, 3), np.uint8)
        for i, hue in enumerate((22, 135, 107, 60)):
            x = round(73 + 63.33 * i)
            hsv[616:622, x - 22:x + 22] = (hue, 120, 240)
        hsv[573:589, 55:71] = (0, 144, 255)
        got = gift.tiles(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR))
        self.assertEqual([(t.tier, t.heart) for t in got], [('gold', True), ('purple', False), ('blue', False), ('', False)])

    def test_post_shop_talks_directly_without_reopening_partner(self):
        world = GiftWorld([('gold', GiftWorld.GOLD)])
        # 模拟实机：退出商店回到大世界后，人物仍站在同谋面前，「对话」就在眼前
        world.screens['world'] = lambda w: WORLD + ([word('互动', 720, 350), word('对话', 720, 401)] if w.bought else [])
        world.rules[('world', 'f')] = 'words'
        done = self.go(world)
        self.assertEqual((done.status, done.message, world.bought), (Status.OK, '送出 3 份，补买花了 20000 古董币', 2))
        self.assertEqual(world.count('赠礼'), 1)

    def test_quota_parses_bonus_and_send_trusts_exact_shared_drop(self):
        # 1) quota 解析 (+1) 额外额度
        bonus_page = page(word('3/3(+1)', 1190, 505, 80), word('今日可赠送:9', 1200, 535, 80))
        self.assertEqual(gift.quota(bonus_page), (4, 9))
        zero_page = page(word('0/3(+0)', 1190, 505, 80), word('今日可赠送:6', 1200, 535, 80))
        self.assertEqual(gift.quota(zero_page), (0, 6))

        # 2) 送出 3 个后合计准确 9->6，单人显示 3->1（如 (+1) 额外额度或 0 误读成 1），按合计确认送成
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)

        def shared_exact(w):
            w.bag.clear()
            w.lefts['阿芙'], w.shared, w.chosen = 1, 6, None
            w.cheer = '阿芙默契度+1200'
            w.now = 'office'

        world.rules[('bag', '赠送')] = shared_exact
        done = self.go(world, restock=False)
        self.assertEqual((done.status, done.uncertain, done.message), (Status.OK, False, '送出 3 份；阿芙 的礼物不够'))

    def test_uncounted_total_and_mood_bonus_extra_send(self):
        # 1) 不计入总次数：送 3 份后单人 3->0，合计仅扣 2（9->7），仍确认送成
        world = GiftWorld([('gold', GiftWorld.GOLD)] * 3)

        def uncounted(w):
            w.bag.clear()
            w.lefts['阿芙'], w.shared, w.chosen = 0, 7, None
            w.cheer = '阿芙默契度+1200'
            w.now = 'office'

        world.rules[('bag', '赠送')] = uncounted
        done = self.go(world)
        self.assertEqual((done.status, done.uncertain, done.message, world.shared), (Status.OK, False, '送出 3 份', 7))

        # 2) 送满 3 份后触发心情 (+1) 额外额度（显示 0/3(+1)，合计剩 6），在总次数 > 0 时继续补送第 4 份
        world2 = GiftWorld([('gold', GiftWorld.GOLD)] * 4)
        world2.bonus = 0
        orig_bag = world2.screens['bag']

        def bag_with_bonus(w):
            words = orig_bag(w)
            cur = w.lefts['阿芙']
            return [word(f'{cur}/3(+{w.bonus})', 1200, 507, 80) if x.text.startswith(f'{cur}/3') else x for x in words]

        world2.screens['bag'] = bag_with_bonus

        def send_with_mood(w):
            for _ in range(w.load):
                w.bag.remove(w.piles()[w.chosen])
            if w.lefts['阿芙'] > 0:
                w.lefts['阿芙'] -= w.load
                w.left -= w.load
                w.bonus = 1  # 送完 3 份触发心情 +1
            else:
                w.bonus = max(0, w.bonus - w.load)
            w.shared -= w.load
            w.cheer, w.chosen = f'阿芙默契度+{400 * w.load}', None
            w.now = 'office'

        world2.rules[('bag', '赠送')] = send_with_mood
        done2 = self.go(world2)
        self.assertEqual((done2.status, done2.message, world2.shared, len(world2.bag)), (Status.OK, '送出 4 份', 5, 0))


class HelperTests(unittest.TestCase):
    GOAL = [word('雾都疑云', 120, 170, 90), word('前往码头和守卫交谈', 170, 198, 200)]

    def helper(self, *words, screen=None, **on):
        world = Fake('here', {'here': list(words)}, {})
        game = play(world)
        game.look()
        return helper.Helper(game, on), game, world

    def did(self, world): return [what for _, what in world.trace]

    def test_goal_and_distance(self):
        goal = helper.read_goal(page(*self.GOAL, word('35m', 90, 216, 40)))
        self.assertEqual((goal.text, goal.metres, goal.done), ('雾都疑云前往码头和守卫交谈', 35, False))
        self.assertIsNone(helper.read_goal(page(word('35m', 90, 216, 40))))
        self.assertTrue(helper.Goal('收集线索3/3', None).done)

    def test_only_presses_what_the_task_wants(self):
        near = helper.Goal('前往码头和守卫交谈', 3)
        for offer, wanted in (('守卫', True), ('对话', True), ('老汤姆', True), ('开启历练', False), ('购买商品', False), ('F', False)):
            self.assertEqual(helper.fits(near, offer), wanted, offer)
        self.assertFalse(helper.fits(helper.Goal('前往码头和守卫交谈', 40), '对话'))
        self.assertFalse(helper.fits(helper.Goal('向守卫交付信件', 2), '对话'))

    def test_dialogue(self):
        auto = word('自动', 1100, 40)
        for words, pressed in (([auto], [(640, 662)]), ([auto, word('我明白了', 900, 480, 90)], ['f']),
                               ([auto, word('去码头', 900, 440), word('去教堂', 900, 480)], []),
                               ([auto, word('提交怀表', 900, 480, 90)], [])):
            who, game, world = self.helper(*words, talk=True)
            who.step(game.look())
            self.assertEqual(self.did(world), pressed)

    def test_story_signs_are_found_by_shape(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        self.assertFalse(helper.in_story(page(image=image)))
        image[30:48, 1130:1134] = image[30:48, 1140:1144] = 240
        self.assertTrue(helper.in_story(page(image=image)))

    def test_follows_the_mark_and_talks_when_there(self):
        who, game, world = self.helper(*WORLD, *self.GOAL, word('35m', 90, 216, 40), quest=True)
        with unittest.mock.patch.object(helper, 'mark', lambda p: (640, 300)):
            who.step(game.look())
            self.assertEqual(self.did(world), ['w'])
            for _ in range(60):
                who.step(game.look())
        self.assertIn('走不过去', who.said)
        who, game, world = self.helper(*WORLD, *self.GOAL, word('3m', 90, 216, 40), word('守卫', 735, 376), quest=True)
        for _ in range(8):
            who.step(game.look())
        self.assertEqual(self.did(world).count('f'), 3)

    def test_quest_mark_asset_is_found_outside_minimap(self):
        mark = picture('quest_mark')
        h, w = mark.shape[:2]
        image = np.full((720, 1280, 3), 40, np.uint8)
        self.assertIsNone(helper.mark(page(image=image)))
        image[100:100 + h, 100:100 + w] = mark
        self.assertIsNone(helper.mark(page(image=image)))
        image[130:130 + h, 800:800 + w] = mark
        self.assertEqual(helper.mark(page(image=image)), (800 + w // 2, 130 + h // 2))

    def test_leaves_battle_to_the_user_unless_asked(self):
        who, game, world = self.helper(word('击败敌人0/3', 120, 180, 100), word('简化模式', 1200, 340), quest=True)
        who.step(game.look())
        self.assertEqual(self.did(world), [])

    def test_waits_while_the_user_is_elsewhere(self):
        who, game, world = self.helper(word('自动', 1100, 40), talk=True)
        game.hands.port.front, rounds = False, []

        def pause(seconds):
            rounds.append(seconds)
            if len(rounds) > 3:
                raise Stopped
        game.pause_for = pause
        with self.assertRaises(Stopped):
            who.run()
        self.assertEqual((self.did(world), game.ctx.notes), ([], ['等你切回游戏']))


class EstateTests(unittest.TestCase):
    def world(self, button='一键协助'):
        screens = {'world': WORLD, 'menu': MENU, 'gained': GAINED,
                   'estate': [word('城市地产', 100, 40), word('当前可领取', 230, 78), word('1/3', 1100, 120)],
                   'help': [word('城中协助', 400, 60)] + ([word(button, 1000, 650)] if button else []),
                   'sent': [word('城中协助', 400, 60), word('召回', 1000, 650)]}
        return Fake('world', screens, {
            ('world', 'esc'): 'menu', ('menu', '地产'): 'estate', ('estate', (155, 105)): None,
            ('estate', '1/3'): 'help', ('help', '一键协助'): 'sent', ('sent', 'esc'): 'estate', ('help', 'esc'): 'estate',
            ('estate', 'esc'): 'menu', ('menu', 'esc'): 'world'})

    def test_dispatches_and_never_recalls(self):
        world = self.world()
        text = estate.run(play(world), {})
        self.assertIn('已重新派遣', text)
        self.assertEqual(world.now, 'world')
        self.assertNotIn('召回', [t[1] for t in world.trace])

    def test_already_out_is_left_alone(self):
        world = self.world('召回')
        self.assertIn('不用重新派遣', estate.run(play(world), {}))
        self.assertNotIn('召回', [t[1] for t in world.trace])


class TrialsAndSurveyFixTests(unittest.TestCase):
    def test_card_button_matches_exact_name_among_similar_technique_dungeons(self):
        p = page(
            word('英雄的道路', 450, 260), word('前往', 1100, 260),
            word('护卫的刚韧', 450, 340), word('前往', 1100, 340),
            word('凶手的执意', 450, 420), word('前往', 1100, 420),
            word('亡者的谕示', 450, 500), word('前往', 1100, 500),
            word('救星的援手', 450, 580), word('前往', 1100, 580),
        )
        for name, want_y in (('英雄的道路', 260), ('护卫的刚韧', 340), ('凶手的执意', 420), ('救星的援手', 580)):
            btn = trials.card_button(p, name)
            self.assertIsNotNone(btn, name)
            self.assertEqual(btn.y, want_y)

    def test_open_card_retries_tab_switch_and_scrolls_back_up(self):
        class TrialsWorld(Fake):
            def __init__(self):
                self.tab = '日常筹备'
                self.tab_clicks = 0
                self.offset = 3  # 初始列表滚在下面，顶部的「英雄的道路」被藏起来
                super().__init__('trials', {
                    'trials': self._trials_words,
                    'trial': [word('挑战', 1000, 620), word('英雄的道路', 200, 80)],
                }, {})

            def _trials_words(self, _w):
                base = [
                    word('待办事项', 96, 31), word('历练', 90, 52),
                    word('日常筹备', 240, 260), word('手法积累', 240, 420),
                ]
                if self.tab == '日常筹备':
                    return base + [word('资金筹集', 480, 260), word('前往', 1100, 260)]
                if self.offset == 0:
                    return base + [word('英雄的道路', 480, 260), word('前往', 1100, 260)]
                return base + [word('证人的裁决', 480, 260), word('前往', 1100, 260)]

            def click(self, x, y):
                hit = next((w.text for w in self.words() if w.box[0] <= x <= w.box[2] and w.box[1] <= y <= w.box[3]), (x, y))
                if hit == '手法积累':
                    self.tab_clicks += 1
                    if self.tab_clicks >= 2:  # 第一次点没切过去，第二次才切过去
                        self.tab = '手法积累'
                elif hit == '前往' and self.tab == '手法积累' and self.offset == 0:
                    self.now = 'trial'

        world = TrialsWorld()
        game = play(world)
        orig_scroll = game.scroll
        def fake_scroll(spot, notches):
            if notches > 0:
                world.offset = 0
            orig_scroll(spot, notches)
        game.scroll = fake_scroll

        trials.open_card(game, '手法积累', '英雄的道路')
        self.assertEqual(world.now, 'trial')
        self.assertGreaterEqual(world.tab_clicks, 2)

    def test_survey_look_roam_detects_all_five_marks_claimed(self):
        img = np.full((720, 1280, 3), 60, np.uint8)
        for y in rewards.MARKS.values():
            img[y - 13:y + 13, 204:236][rewards.TICK > 90] = 230

        class RoamClaimedWorld(Fake):
            def __init__(self):
                super().__init__('roam', {
                    'roam': [word('待办事项', 96, 31), word('城中漫游', 104, 52), word('120', 250, 543)],
                }, {})

        world = RoamClaimedWorld()
        game = play(world)
        game.camera.shoot = lambda hwnd, newer_than=0., timeout=1.: (img.copy(), time.monotonic())
        found = survey.Found()
        survey.look_roam(game, found)
        self.assertEqual(found.score, 120)
        self.assertTrue(found.roam_claimed)

    def test_training_travel_reteleports_once_when_first_walk_misses(self):
        class ReteleportWorld(Fake):
            def __init__(self):
                self.teleports = 0
                super().__init__('world', {
                    'world': WORLD,
                    'roam': [word('待办事项', 96, 31), word('城中漫游', 104, 52), word('历练', 420, 159)],
                    'trials': [word('待办事项', 96, 31), word('历练', 90, 52),
                               word('手法积累', 240, 420), word('英雄的道路', 480, 260), word('前往', 1100, 260)],
                    'map': [word('快速移动', 1000, 650)],
                    'trial': [word('英雄的道路', 200, 40), word('进入历练', 1100, 660), word('消耗30', 1100, 615)],
                }, {
                    ('world', 'f2'): 'roam',
                    ('roam', '历练'): 'trials',
                    ('trials', '前往'): 'map',
                    ('map', '快速移动'): self._tp,
                    ('world', 'f'): 'trial',
                })

            def _tp(self, w):
                self.teleports += 1
                w.now = 'world'

        world = ReteleportWorld()
        ctx = RunContext()
        game = play(world, ctx)
        job = training.Training(game, training.Plan('手法积累', '英雄的道路'))
        walk_calls = []

        def fake_walk(g, finder, arrived, steps=60, search=True):
            walk_calls.append((steps, search))
            return '' if len(walk_calls) == 1 else 'open'

        with unittest.mock.patch.object(training, 'walk_to', side_effect=fake_walk):
            got = job.travel()

        self.assertEqual(got, 'trial')
        self.assertEqual(world.teleports, 2)
        self.assertEqual(walk_calls, [(20, False), (20, False)])
        self.assertTrue(any('重新传送一次' in n for n in ctx.notes))

    def test_reach_reward_reteleports_directly_for_non_weekly_when_prompt_absent(self):
        class RewardTeleportWorld(Fake):
            def __init__(self):
                super().__init__('world', {
                    'world': WORLD,
                    'claim_energy': [word('可消耗精力领取', 640, 250), word('放弃奖励', 500, 500)],
                }, {('world', 'f'): 'claim_energy'})

        world = RewardTeleportWorld()
        ctx = RunContext()
        game = play(world, ctx)
        job = training.Training(game, training.Plan('手法积累', '英雄的道路'))
        travel_calls = []
        walk_calls = []

        with unittest.mock.patch.object(job, 'travel', side_effect=lambda: (travel_calls.append(1), 'claim')[1]), \
                unittest.mock.patch.object(training, 'walk_to', side_effect=lambda *a, **kw: (walk_calls.append(1), '')[1]):
            job.reach_reward()

        self.assertEqual(len(travel_calls), 1)
        self.assertEqual(walk_calls, [])
        self.assertEqual(world.now, 'claim_energy')
        self.assertTrue(any('重新传送到副本入口定位领奖' in n for n in ctx.notes))


class StepTests(unittest.TestCase):
    def run_step(self, work):
        world = Fake('world', {'world': WORLD}, {})
        return Step(work, lambda ctx: play(world, ctx)).run(RunContext(), {})

    def test_every_ending_becomes_one_sentence(self):
        def fail(error):
            def work(game, params): raise error
            return work
        self.assertEqual(self.run_step(lambda g, p: '好了').status, Status.OK)
        self.assertEqual(self.run_step(fail(Stopped())).status, Status.STOPPED)
        stuck = self.run_step(fail(Stuck('没找到按钮')))
        self.assertEqual((stuck.status, stuck.message, stuck.fatal), (Status.FAILED, '没找到按钮', False))
        self.assertTrue(self.run_step(fail(NeedUser('请登录'))).fatal)
        with self.assertLogs('sph.runner', 'ERROR'):
            self.assertIn('程序出错', self.run_step(fail(KeyError('x'))).message)


if __name__ == '__main__':
    unittest.main()
