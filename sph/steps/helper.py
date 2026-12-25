"""帮手：自动战斗、推进对话、跟随任务。开着就一直帮，直到用户点停。

用户自己也在玩，所以规矩和别的任务不一样：
- 切到别的窗口时松开按键等着，不把游戏抢回前台。
- 只在有把握时动手；对话有几个选项、提示要花东西、走不过去时，都留给用户。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

import cv2
import numpy as np

from .. import pages
from ..boxes import BUS, DetectionBox
from ..fighting import Fight, Style, in_battle
from ..game import Game, NoView, Old, Stuck
from ..reading import Box, Page, closeup
from ..servo import CALIBRATOR, VisualStuckDetector
from ..walking import PROMPT, find_picture_box, turn_for

CHOICES: Box = (820, 280, 1180, 540)        # 对话右边的选项（避开底部台词与右侧按键表）
SPEECH: Box = (200, 520, 1080, 700)         # 对话下面的台词
CORNER: Box = (1105, 10, 1275, 95)          # 剧情右上角的「暂停」「快进」
SKIP_TOP: Box = (900, 0, 1280, 100)         # 剧情右上角的「跳过」
SKIP_ASK: Box = (340, 220, 940, 440)        # 「是否跳过剧情」弹窗正文
SKIP_OK: Box = (600, 380, 900, 520)         # 「确认跳过剧情」按钮
GOAL: Box = (40, 150, 475, 250)             # 左上角追踪的任务
# 出现这些字就不替用户决定
CARE = re.compile('支付|购买|消耗|花费|充值|兑换|解锁|放弃|删除|重置|退出|分解|提交|交付|交出|上交|抽取|使用|不可|确认')
SKIP_BAN = re.compile('支付|购买|消耗|花费|充值|兑换|解锁|放弃|删除|重置|退出|分解|提交|交付|交出|上交|抽取|使用|不可')
HUD_NOISE = re.compile('Ctrl|Shift|Tab|Alt|Esc|Space|简化模式|功能轮盘|召唤马匹|冲刺|缓行|奔跑')
NON_WALK = re.compile('休息至|等待至|调整时间|切换时间|拍照|摄影|换装|制作|烹饪|合成|升级|强化|编队')
SPEAK = re.compile('询问|交谈|对话|问问|打听|沟通|谈谈|搭话|聊聊|交涉|问候|拜访|找.+谈')
HANDS_ON = re.compile('^(对话|交谈|询问|搭话|调查|查看|检查|探查|搜寻|拾取|收集|阅读|激活|点亮|启动|打开|开启)$')
REFUSE = re.compile('历练|挑战|搭乘|骑乘|传送|离开|商店|旅馆|咖啡|红藤')


# ---- 剧情 ----

def _bars() -> np.ndarray:
    """「暂停」的两条竖线。自己画的形状，不是截图。"""
    shape = np.zeros((30, 26), np.uint8)
    cv2.rectangle(shape, (6, 6), (9, 23), 255, -1)
    cv2.rectangle(shape, (16, 6), (19, 23), 255, -1)
    return cv2.GaussianBlur(shape, (3, 3), 0)


def _arrows() -> np.ndarray:
    """「快进」的两个箭头。"""
    shape = np.zeros((28, 32), np.uint8)
    for x in (6, 16):
        cv2.fillPoly(shape, [np.array([(x, 6), (x + 10, 14), (x, 22)], np.int32)], 255)
    return cv2.GaussianBlur(shape, (3, 3), 0)


SIGNS = (_bars(), _arrows())


def in_story(page: Page) -> bool:
    """在演剧情：右上角有「暂停」或「快进」，或者写着「自动」「跳过」。"""
    if pages.recognize(page):
        return False
    if page.has('^(自动|跳过|隐藏|回顾)$', (900, 0, 1280, 100)):
        return True
    l, t, r, b = CORNER
    corner = cv2.cvtColor(page.image[t:b, l:r], cv2.COLOR_BGR2GRAY)
    if corner.max() < 190:
        return False
    for sign in SIGNS:
        for k in (.8, 1., 1.2):
            tmpl = cv2.resize(sign, None, fx=k, fy=k)
            _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(corner, tmpl, cv2.TM_CCOEFF_NORMED))
            if score > .82:
                patch = corner[y:y + tmpl.shape[0], x:x + tmpl.shape[1]]
                if patch.size and int(patch.max()) >= 190 and int(patch.max()) - int(patch.min()) >= 120:
                    return True
    return False


def skip_confirm(page: Page):
    """确认跳过剧情弹窗上的确认按钮。"""
    if pages.recognize(page):
        return None
    if not page.has('跳过.*剧情|是否跳过', SKIP_ASK) or page.has(SKIP_BAN.pattern, SKIP_ASK):
        return None
    return page.one('^(确认|确定|跳过)$', SKIP_OK)


def choices(page: Page) -> list[str]:
    """右边有几个选项，每个写着什么。同一个选项的字可能分成几块。"""
    rows: list[list] = []
    for word in sorted((w for w in page.words if w.inside(CHOICES)
                        and re.search('[\u4e00-\u9fff]', w.text) and not HUD_NOISE.search(w.text)), key=lambda w: w.y):
        if rows and word.y - rows[-1][-1].y < 14:
            rows[-1].append(word)
        else:
            rows.append([word])
    out = []
    for row in rows:
        text = ''.join(w.text for w in sorted(row, key=lambda w: w.x))
        if len(re.findall('[\u4e00-\u9fff]', text)) < 2 or len(text) > 24:
            continue
        row_y = row[0].y
        if row_y > 515 and any(w.x < 780 and abs(w.y - row_y) < 16 and re.search('[\u4e00-\u9fff]', w.text) for w in page.words):
            continue
        out.append(text)
    return out


# ---- 任务 ----

@dataclass(frozen=True)
class Goal:
    text: str
    metres: int | None          # 离目标几米，没写是 None

    @property
    def done(self) -> bool:
        """「3/3」这种，已经够了，等游戏换下一步。"""
        found = re.search(r'(\d+)/(\d+)', self.text)
        return bool(found) and int(found[1]) >= int(found[2]) > 0


def read_goal(page: Page) -> Goal | None:
    """左上角追踪的任务。没有追踪返回 None。"""
    metres, lines = None, []
    for word in closeup(page, GOAL, 2.).words:
        if found := re.fullmatch(r'(\d{1,4})(m|M|米)', word.text):
            metres = int(found[1])
        elif re.fullmatch('已(到|抵)达', word.text):
            metres = 0
        elif re.search('[\u4e00-\u9fff]{2}', word.text):
            lines.append(word)
    text = ''.join(w.text for w in sorted(lines, key=lambda w: (w.y // 12, w.x)))
    return Goal(text, metres) if len(text) >= 4 else None


def fits(goal: Goal, offer: str) -> bool:
    """「F」提示的这件事，是不是任务要做的。拿不准就不按。"""
    if len(offer) < 2 or CARE.search(offer + goal.text) or REFUSE.search(offer) or goal.done:
        return False
    if goal.metres is None:
        return offer in goal.text
    if goal.metres > 8:
        return False
    if offer in goal.text or HANDS_ON.match(offer):
        return True
    # 提示有时只写人名
    return bool(SPEAK.search(goal.text) and re.fullmatch('[\u4e00-\u9fff·]{2,10}', offer))


def in_field(page: Page) -> bool:
    """大世界或室内/剧情场景中可自由移动的画面。"""
    now = pages.recognize(page)
    if now == 'world':
        return True
    if now:
        return False
    if page.has('[缓爱]行|奔跑|冲刺|跳跃', (1100, 560, 1280, 720)):
        return True
    return read_goal(page) is not None and (mark(page) is not None or page.has('[\u4e00-\u9fff]{2}', PROMPT))


def mark(page: Page) -> tuple[int, int] | None:
    """任务目标的粉白色标记。"""
    try:
        box = find_picture_box(page, 'quest_mark', .76, label='任务标记', kind='quest', color='#ff80ab', source='helper')
        return (int(box.cx), int(box.cy)) if box is not None else None
    except FileNotFoundError:
        return None


# ---- 帮手 ----

class Helper:
    PRESS = .9                  # 对话隔多久点一下
    SAME = 4                    # 走了这么多步，距离一点没近，就绕一下
    GIVE_UP = 5                 # 绕了几次还不行，交给用户

    def __init__(self, game: Game, params: Mapping[str, Any]):
        self.game, self.params = game, params       # 开关可能中途改，每一眼都重新看
        self.said = ''
        self.pressed: dict[str, int] = {}
        self.story_seen = 0
        self.stuck = VisualStuckDetector(stuck_seconds=1.5)
        self.calibrator = CALIBRATOR
        self.fresh('')

    battle = property(lambda self: bool(self.params.get('battle')))
    talk = property(lambda self: bool(self.params.get('talk')))
    quest = property(lambda self: bool(self.params.get('quest')))

    @property
    def style(self) -> Style:
        return Style(True, self.params.get('guard', True), self.params.get('dodge', True))

    def fresh(self, goal: str) -> None:
        self.goal, self.best, self.same, self.around, self.before, self.blind, self.last_spot = goal, None, 0, 0, None, 0, None
        self.stuck.reset()

    def say(self, text: str) -> None:
        """同一句话只说一次。"""
        if text != self.said:
            self.said = text
            self.game.ctx.note(text)

    def run(self) -> str:
        game = self.game
        game.polite = True
        while True:
            try:
                if not self.awake():
                    self.say('等你切回游戏')
                    game.hands.release()
                    game.pause_for(.4)
                    continue
                game.pause_for(self.step(game.look()))
            except Old:
                game.hands.release()
            except NoView as error:         # 最小化、正在切换画面
                game.hands.release()
                self.say(f'看不到游戏画面：{error}')
                game.pause_for(1.)

    def awake(self) -> bool:
        game = self.game
        if not game.hwnd or not game.hands.port.ready(game.hwnd):
            game.hwnd = game.find()
        return bool(game.hwnd) and game.hands.port.ready(game.hwnd)

    def step(self, page: Page) -> float:
        """看一眼，做一件事，返回歇多久再看。"""
        if in_battle(page):
            self.game.hands.lift('w')
            self.story_seen = 0
            if not self.battle:
                self.say('战斗中，等你打完')
                return .5
            return self.fight()
        if self.talk and (ok := skip_confirm(page)):
            self.game.hands.lift('w')
            self.story_seen = 0
            self.say('确认跳过剧情')
            self.game.click(ok, page)
            return .6
        if in_story(page):
            self.game.hands.lift('w')
            if not self.talk:
                return .5
            explicit = page.has('^(自动|跳过|隐藏|回顾)$', (900, 0, 1280, 100)) or page.has('[\u4e00-\u9fff]{2}', SPEECH) or bool(choices(page))
            self.story_seen += 1
            if not explicit and self.story_seen < 2:
                return .25
            return self.speak(page)
        self.story_seen = 0
        if self.quest and in_field(page):
            return self.follow(page)
        self.game.hands.lift('w')
        self.say('等待战斗' if self.battle and not (self.talk or self.quest) else
                 '等待对话' if self.talk and not self.quest else '等待下一步')
        return .3

    def fight(self) -> float:
        self.say('自动战斗')
        out_since, last_call = None, 0.

        def over(page: Page) -> bool:
            nonlocal out_since, last_call
            now = self.game.clock()
            if pages.recognize(page) in ('world', 'trial_done', 'claim_energy', 'trial_clear',
                                         'hotel_pick', 'hotel_done', 'hotel_lost') or in_story(page):
                return True
            if out_since is None or now - last_call > Fight.GLANCE * 2.5:
                out_since = now
            last_call = now
            return now - out_since >= 6.

        try:
            won = Fight(self.game, self.style).run(over, 3600., 5., stop=lambda: not self.battle)
            self.say('已关闭自动战斗' if not self.battle else '这一场打完了' if won else '这一场没打过，等你处理')
        except NoView:
            raise
        except Stuck as error:
            self.say(str(error))
        return .5

    def speak(self, page: Page) -> float:
        game = self.game
        if ok := skip_confirm(page):
            self.say('确认跳过剧情')
            game.click(ok, page)
            return .6
        options = choices(page)
        if len(options) > 1:
            self.say('对话有几个选项，等你来选')
            return .4
        if options and CARE.search(options[0]):
            self.say(f'「{options[0]}」要你自己决定')
            return .4
        if not options and (skip_btn := page.one('^跳过(剧情)?$', SKIP_TOP)):
            self.say('跳过剧情')
            game.click(skip_btn, page)
            return .6
        self.say('推进对话')
        if options:
            game.tap('f')
        else:
            game.click((640, 662), page)
        return self.PRESS

    def follow(self, page: Page) -> float:
        game, goal = self.game, read_goal(page)
        if goal is None:
            self.say('没有追踪任务，请先在任务页点「追踪」')
            return .8
        if goal.text != self.goal:
            self.fresh(goal.text)
            self.pressed.clear()
        if CARE.search(goal.text):
            self.say(f'「{goal.text}」要你自己处理')
            return .8
        if NON_WALK.search(goal.text):
            self.say(f'「{goal.text}」需要你自己操作')
            return .8
        offer_word = next((w for w in closeup(page, PROMPT, 1.5).words
                           if w.x > 660 and re.search('[\u4e00-\u9fff]{2}', w.text)), None)
        offer = re.sub(r'^[|丨F\[\]【】]+', '', offer_word.text) if offer_word else ''
        if offer_word is not None:
            BUS.publish(
                [DetectionBox(float(offer_word.box[0]), float(offer_word.box[1]),
                              float(offer_word.box[2]), float(offer_word.box[3]),
                              label=f'F {offer}', score=1.0, kind='interact', color='#ffd54f')],
                source='helper',
                update_aim=False,
            )
        press_key = f'{goal.text}|{offer}'
        if offer and fits(goal, offer) and self.pressed.get(press_key, 0) < 3:
            game.hands.lift('w')
            self.pressed[press_key] = self.pressed.get(press_key, 0) + 1
            self.say(f'{goal.text}：{offer}')
            game.tap('f')
            return 1.2
        if goal.done:
            game.hands.lift('w')
            self.say(f'{goal.text}：等任务更新')
            return .6
        return self.move(page, goal)

    def move(self, page: Page, goal: Goal) -> float:
        game = self.game
        if self.around >= self.GIVE_UP:
            game.hands.lift('w')
            self.say(f'{goal.text}：走不过去，请你带一段路')
            if self.best is not None and goal.metres is not None and abs(goal.metres - self.best) > 6:
                self.fresh(self.goal)               # 用户带过去了，接着跟
            return .6
        if goal.metres is not None and goal.metres <= 1:
            game.hands.lift('w')
            self.say(f'{goal.text}：到了，等你操作')
            return .6
        spot = mark(page)
        if spot is None:
            game.hands.lift('w')
            BUS.publish([], aim=None, source='helper')
            self.stuck.reset()
            self.blind += 1
            if self.blind > 24:                     # 转了几圈都没有
                self.say(f'{goal.text}：没看到任务标记，请你转向目标')
                return .6
            if self.blind > 2:                      # 先多看两眼，可能只是被挡了一下
                game.turn(1300)
            return .2
        self.blind = 0
        box = DetectionBox.around(float(spot[0]), float(spot[1]), 44.0, 44.0, '任务标记', score=1.0, kind='quest', color='#ff80ab')
        BUS.publish([box], aim=(640.0, box.cy), source='helper')
        self.say(f'{goal.text}：跟着标记走')
        amount, walk = turn_for(*spot, self.before)
        self.before = spot[0] - 640
        if amount:
            game.turn(amount)
            game.pause_for(.10)
        if not walk:
            game.hands.lift('w')
            self.last_spot = None
            self.stuck.reset()
            return .12
        near = goal.metres is not None and goal.metres < 9
        if goal.metres is not None:
            if self.best is None or goal.metres < self.best:
                self.best, self.same = goal.metres, 0
            else:
                self.same += 1
        else:
            self.same = self.same + 1 if self.last_spot and abs(spot[0] - self.last_spot[0]) < 10 and abs(spot[1] - self.last_spot[1]) < 4 else 0
            self.last_spot = spot
        visual_stuck = self.stuck.observe(box, game.clock(), moving=True)
        if self.same >= self.SAME or visual_stuck:
            self.last_spot = None
            self.dodge()
            return .16
        game.hands.lift('w')
        game.tap('w', .20 if near else .35)
        return .16

    def dodge(self) -> None:
        """被挡住了：先跳，再左右绕。"""
        game = self.game
        game.hands.lift('w')
        self.around, self.same = self.around + 1, 0
        self.stuck.reset()
        if self.around % 3 == 1:
            game.tap('space')
            game.tap('w', .6)
        else:
            game.tap('s', .35)
            game.tap('d' if self.around % 3 == 2 else 'a', .8)
            game.tap('w', .5)


def run(game: Game, params: Mapping[str, Any]) -> str:
    """params：battle、talk、quest 开哪几样，guard、dodge 战斗里要不要化解、闪避。"""
    if not any(params.get(key) for key in ('battle', 'talk', 'quest')):
        return '没有打开任何帮手'
    return Helper(game, params).run()
