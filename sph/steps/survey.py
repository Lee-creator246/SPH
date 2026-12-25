"""资源盘点：只看不花。读体力、空闲行程、今天的活跃任务，需要时再看周本和旅馆这周还剩多少。

页面顺序参考 YXHXianYu/MaaSP 的 agent/stamina/navigation.py 和 agent/coffee/navigation.py
（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..game import Game, Old, Stuck
from ..reading import FULL, Box, Page
from .rewards import MARKS, activity, open_roam, taken
from .trials import alike, balance, open_card, open_trials, twice, weekly_left

LIST: Box = (350, 190, 700, 600)            # 任务名和进度
POINTS: Box = (840, 190, 950, 600)          # 「+60」
BODY: Box = (170, 180, 1270, 700)           # 旅馆页的内容
# 任务是哪一类：名字里的数字会变，也会认错一两个字，所以只看关键的词
KINDS = (('energy', '精力'), ('leisure', '空闲行程'), ('item', '消耗品'), ('estate', '房产|证券'), ('login', '登录'))


@dataclass(frozen=True)
class Task:
    """城中漫游里的一条任务。"""
    name: str
    points: int
    done: int
    goal: int

    @property
    def kind(self) -> str:
        return next((kind for kind, pattern in KINDS if re.search(pattern, self.name)), '')


@dataclass
class Found:
    """盘点看到的。没读到的是 None，不猜。"""
    energy: int | None = None
    idle: int | None = None
    score: int | None = None                # 现在的活跃度
    roam_claimed: bool = False              # 活跃 >= 100 且 5 档日常奖励均已打勾领取
    tasks: list[Task] = field(default_factory=list)
    weekly_left: int | None = None
    hotel_points: int | None = None


def tasks(page: Page) -> list[Task]:
    """这一屏里看得全的任务：名字、右边的「+60」、下面的「进度60/150」三样都要有。"""
    found = []
    words = page.all('.', LIST)
    for title in words:
        if re.match('进度', title.text) or re.fullmatch(r'[\d/]+', title.text):
            continue
        worth = [w for w in page.all(r'^\+?\d{1,3}$', POINTS) if 8 <= w.y - title.y <= 34]
        rate = [m for w in words if 34 <= w.y - title.y <= 60 and (m := re.search(r'进度(\d+)/(\d+)', w.text))]
        if len(worth) == 1 and len(rate) == 1 and int(rate[0][2]) > 0:
            done, goal = int(rate[0][1]), int(rate[0][2])
            found.append(Task(title.text, int(worth[0].text.lstrip('+')), min(done, goal), goal))
    return found


def week_points(page: Page) -> int | None:
    """旅馆页的「每周积分 1000/3000」。标题和数字有时连着，有时分成两段。"""
    if not page.has('每周?(积分|报酬)', BODY):
        return None
    seen = {int(m[1]) for w in page.all(r'\d/3000$', BODY) if (m := re.search(r'(\d{1,4})/3000$', w.text))}
    return seen.pop() if len(seen) == 1 and max(seen) <= 3000 else None


def look_roam(game: Game, found: Found) -> None:
    """活跃度已满 100 时直接返回；没满时翻页读全今天的活跃任务，避免后面算漏预计活跃度。"""
    open_roam(game)
    game.wait(lambda page: page.has('进度', LIST), 3.)
    found.score = twice(game, activity, 8.)
    if found.score is not None and found.score >= 100:
        page = game.seen or game.look()
        found.roam_claimed = all(taken(page, y) for y in MARKS.values())
        return
    seen: list[Task] = []
    for turn in range(5):
        fresh = 0
        for task in tasks(game.look()):
            if not any(alike(task.name, old.name) > .8 for old in seen):
                seen.append(task)
                fresh += 1
        if turn and not fresh:
            break
        if turn < 4:
            game.scroll((620, 420), -3)
            game.pause_for(.5)
    found.tasks = seen


def look_weekly(game: Game, found: Found, name: str) -> None:
    """点开周本详情页看次数，不进去打。"""
    open_card(game, '重案回顾', name)
    if not game.wait_page('trial', 8.):
        raise Stuck(f'没能打开周本「{name}」')
    found.weekly_left = twice(game, weekly_left)


def look_hotel(game: Game, found: Found) -> None:
    if game.where()[0] not in ('todo', 'roam', 'trials'):
        open_roam(game)
    game.press_word('^希尔伯特旅馆$', (560, 130, 720, 185), lambda page: page.has('每周?(积分|报酬)', BODY),
                    '切到「希尔伯特旅馆」')
    found.hotel_points = twice(game, week_points)


def look_over(game: Game, weekly: str = '', hotel: bool = True) -> Found:
    """weekly 是要看次数的周本名字，空串不看。每一项单独看：一项没看成，记一句，接着看下一项。"""
    found = Found()

    def energy() -> None:
        open_trials(game)
        found.energy = twice(game, balance(240, 'trials'))

    def idle() -> None:
        game.enter('city', '^城中动向$', FULL)
        found.idle = twice(game, balance(300, 'city'), 8.)

    jobs = [('今天的活跃任务', lambda: look_roam(game, found), lambda: found.score),
            ('体力', energy, lambda: found.energy)]
    if weekly:
        jobs.append(('周本次数', lambda: look_weekly(game, found, weekly), lambda: found.weekly_left))
    if hotel:
        jobs.append(('旅馆积分', lambda: look_hotel(game, found), lambda: found.hotel_points))
    jobs.append(('空闲行程', idle, lambda: found.idle))
    for name, job, got in jobs:
        try:
            job()
            why = '' if got() is not None else '没读清楚'
        except Old:
            why = '电脑太忙'
        except Stuck as error:
            if type(error) is not Stuck:        # 要用户处理的，后面也看不成
                raise
            why = str(error)
        if why:
            game.ctx.note(f'盘点：{name}没看成（{why}），不影响后面')
    game.home()
    return found


def run(game: Game, params) -> str:
    found = look_over(game, params.get('weekly', ''), params.get('hotel', True))
    parts = [f'体力 {found.energy}/240' if found.energy is not None else '体力没读到',
             f'空闲行程 {found.idle}/300' if found.idle is not None else '空闲行程没读到']
    if found.score is not None:
        parts.append(f'活跃 {found.score}')
    if found.weekly_left is not None:
        parts.append(f'周本还能领 {found.weekly_left} 次')
    if found.hotel_points is not None:
        parts.append(f'旅馆积分 {found.hotel_points}/3000')
    return ' · '.join(parts)
