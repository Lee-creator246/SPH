"""把 sph 里的任务接到一条龙上：每一步用什么设置、哪些今天不用做、做完记下什么。"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import replace
from typing import Any, Callable, Mapping

from sph import window
from sph.game import Game, NeedUser, Stopped, Stuck
from sph.runner import Skip, Step
from sph.steps import coffee, estate, gift, hotel, launch, leaving, rewards, survey, training, vine

from . import evidence, paths, stamina
from .catalog import BY_ID, defaults
from .contracts import Env, QueueConfig, RunContext, Status, StepResult
from .pause import PAUSE

CLOSE_WAIT = 12.            # 关游戏最多等多久


def hotel_cannot(params: Mapping[str, Any]) -> str:
    level = params.get('level', 'glory')
    if level not in hotel.LEVELS:
        return f'旅馆层级设置无效：{level!r}'
    diff = params.get('difficulty', 0)
    if isinstance(diff, bool) or not isinstance(diff, int) or diff not in range(len(hotel.TABS) + 1):
        return f'旅馆难度设置无效：{diff!r}'
    incentive = params.get('incentive', False)
    if not isinstance(incentive, bool):
        return f'旅馆住宿激励开关设置无效：{incentive!r}'
    incentive_double = params.get('incentive_double', False)
    if not isinstance(incentive_double, bool):
        return f'旅馆住宿激励双倍开关设置无效：{incentive_double!r}'
    budget = params.get('incentive_budget', 60)
    if isinstance(budget, bool) or not isinstance(budget, int) or not (60 <= budget <= 240 and budget % 60 == 0):
        return f'旅馆住宿激励精力上限设置无效：{budget!r}'
    return ''


class _WarnRelay(logging.Handler):
    """把 sph.* 的 WARNING 落盘到运行日志（通过 ctx.note），相同内容不重复刷屏。"""

    def __init__(self, ctx: RunContext):
        super().__init__(logging.WARNING)
        self._ctx = ctx
        self._seen: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            return
        if not msg or msg in self._seen:
            return
        self._seen.add(msg)
        self._ctx.note(msg)


class Kept(Step):
    """出错时留一张截图；没在付东西的话，回大世界再试一次。"""
    again: Callable[[RunContext], StepResult] | None = None     # 怎么回大世界。没有就不重试

    def once(self, ctx: RunContext, params: Mapping[str, Any]) -> StepResult:
        self.game = None
        sph_log = logging.getLogger('sph')
        relay = None if any(isinstance(h, _WarnRelay) for h in sph_log.handlers) else _WarnRelay(ctx)
        if relay is not None:
            sph_log.addHandler(relay)
        try:
            result = super().run(ctx, params)
        finally:
            if relay is not None:
                sph_log.removeHandler(relay)
        if result.status == Status.FAILED and self.game is not None and self.game.seen is not None:
            evidence.keep(self.game.seen, self.id or 'home')
        return result

    def run(self, ctx: RunContext, params: Mapping[str, Any]) -> StepResult:
        result = self.once(ctx, params)
        # 参数不对、要用户处理的、不知道花没花出去的，重试没有用或者有危险
        if result.status != Status.FAILED or result.fatal or result.uncertain or self.game is None or self.again is None:
            return result
        ctx.note(f'没做成：{result.message}。回大世界再试一次')
        back = self.again(ctx)
        if back.status == Status.STOPPED:
            return replace(back, data=result.data)
        return self.once(ctx, params) if back.status == Status.OK else result


class World:
    """两步之间：回大世界、关游戏。"""

    def __init__(self, box: 'RealToolbox'):
        self.box = box
        self.upcoming = ''              # 马上要做哪一步。停在它自己的页面时不用退出来

    def go_home(self, ctx: RunContext) -> StepResult:
        def work(game: Game, _params) -> str:
            hwnd = game.find()
            if not hwnd:
                raise NeedUser('游戏没有打开')
            game.hwnd = hwnd
            game.show()
            step = leaving.owner(game.where()[0])
            if step and step == self.upcoming:
                return f'接着做没做完的{BY_ID[step].name}'
            if step:
                game.camera.close()             # 避免收尾时对同一窗口再开第二个 WGC 截图流
                self.box.finish(ctx, step)
            else:
                game.home()
            return '已在大世界'
        return Kept(work, self.box.make).run(ctx, {})

    def back(self, ctx: RunContext, step: str) -> StepResult:
        """step 没做成，回大世界给它再试一次。停在它自己的页面时不用退出来。"""
        before, self.upcoming = self.upcoming, step
        try:
            return self.go_home(ctx)
        finally:
            self.upcoming = before

    def close_game(self, ctx: RunContext) -> StepResult:
        """和点右上角的叉一样，不强行结束。"""
        hwnd = window.find_game()
        if not hwnd:
            return StepResult(Status.OK, '游戏已关闭')
        window.close(hwnd)
        end = time.monotonic() + CLOSE_WAIT
        while time.monotonic() < end:
            if ctx.wait(.3):
                return StepResult(Status.STOPPED, '已取消')
            if not window.find_game():
                return StepResult(Status.OK, '游戏已关闭')
        return StepResult(Status.FAILED, f'等了 {CLOSE_WAIT:.0f} 秒游戏还没关，请手动关闭')


class RealToolbox:
    def __init__(self, env: Env, new_game=Game):
        self.env, self.new_game = env, new_game
        self.queue: QueueConfig | None = None
        self.reset_hour = 5
        self.games: list[Game] = []     # 正在用的，叫停时松开它们按着的键
        self.world = World(self)
        self.runners = {
            'launch': self.step('launch', lambda game, params: launch.run(game, env.launcher_path, env.monthly_prompt)),
            'survey': self.step('survey', self.survey),
            'training': self.step('training', lambda game, params: training.run(game, params, self.account_week())),
            'estate': self.step('estate', estate.run),
            'coffee': self.step('coffee', coffee.run),
            'vine': self.step('vine', vine.run),
            'gift': self.step('gift', gift.run, gift.cannot),
            'rewards': self.step('rewards', rewards.run),
            'hotel': self.step('hotel', self.hotel, hotel_cannot),
        }
        for id, runner in self.runners.items():
            if id not in ('launch', 'hotel'):   # 旅馆自带单间重来与原处停下机制，外层不再翻倍重试
                runner.again = lambda ctx, id=id: self.world.back(ctx, id)
        if set(self.runners) != set(BY_ID):
            raise RuntimeError('任务和清单对不上')

    # ---- 搭起来 ----
    def make(self, ctx: RunContext) -> Game:
        game = self.new_game(ctx, gate=PAUSE.hold, held=PAUSE.total)
        game.monthly = self.env.monthly_prompt
        game.on_pause = PAUSE.before
        self.games = [*self.games[-2:], game]
        return game

    def step(self, id: str, work, cannot=lambda params: '') -> Kept:
        def filled(game: Game, params: Mapping[str, Any]):
            if id != 'launch':
                hwnd = game.find()
                if not hwnd:
                    raise NeedUser('游戏没有打开')
                game.hwnd = hwnd
                game.show()
            return work(game, self.settings(id, params))
        return Kept(filled, self.make, cannot, id)

    def settings(self, id: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """没写的用默认值，再加上战斗习惯。"""
        if params is None:
            params = next((i.params for i in getattr(self.queue, 'items', ()) if i.id == id), {})
        return {**defaults(id), 'guard': self.env.guard, 'dodge': self.env.dodge, **params}

    def prepare(self, cfg: QueueConfig) -> None:
        self.queue, self.reset_hour = cfg, cfg.reset_hour

    def watch(self) -> None:
        """界面每 28 毫秒叫一次。按了停止或游戏失去焦点时，马上松开还按着的键。"""
        for game in tuple(self.games):
            if not game.hands.held:
                continue
            if game.ctx.stop.is_set() or (game.hwnd and not game.hands.port.ready(game.hwnd)):
                game.hands.release()

    def release(self) -> None:
        for game in self.games:
            game.hands.release()

    # ---- 账号记录 ----
    def account(self) -> stamina.Account:
        return stamina.Account(paths.STATE, self.reset_hour)

    def account_week(self) -> stamina.WeeklyCount:
        return stamina.WeeklyCount(paths.STATE, self.reset_hour)

    def finish(self, ctx: RunContext, step: str) -> None:
        """收好上次没做完的。花掉的算在那个任务头上。"""
        work = Kept(lambda game, _: leaving.finish(game, step, self.settings(step), self.account_week()) or '收好了',
                    self.make, id=step, final=False)
        done = work.run(ctx, {})
        if done.uncertain:
            from . import store
            try:
                store.Progress(paths.STATE, self.reset_hour).put(step, done)
            except OSError:
                pass
        if done.status == Status.STOPPED:
            raise Stopped
        if done.fatal:
            raise NeedUser(done.message)
        if done.status != Status.OK:
            raise Stuck(done.message)

    # ---- 要看账号记录的两步 ----
    def weekly_to_check(self, account: stamina.Account) -> str:
        """这次要点开看次数的周本。没勾选、没到开始那天、这周在游戏里看到领满了，都不用看。"""
        item = next((i for i in getattr(self.queue, 'items', ()) if i.id == 'training' and i.enabled), None)
        if item is None:
            return ''
        params = self.settings('training', item.params)
        full = account.weekly_from_game() and account.weekly_done() >= stamina.WEEKLY_LIMIT
        return params['weekly_name'] if params['weekly'] and account.today() >= params['weekly_from'] and not full else ''

    def survey(self, game: Game, _params) -> StepResult:
        account, note = self.account(), game.ctx.note
        week = account.week()
        weekly = self.weekly_to_check(account)
        found = survey.look_over(game, weekly, account.hotel_points() != stamina.HOTEL_LIMIT)
        if account.week() == week:              # 刚好跨过每周刷新时，看到的是上周的
            if found.hotel_points is not None:
                account.set_hotel_points(found.hotel_points)
            if found.weekly_left is not None:
                account.set_weekly_left(found.weekly_left)
        if weekly and found.weekly_left is None:
            note(f'没读到周本次数，先按记录算：本周已领 {account.weekly_done()}/{stamina.WEEKLY_LIMIT} 次')
        for key, value in (('stamina', found.energy), ('vouchers', found.idle)):
            if value is not None:
                account.note(key, value)
        items = [(i.id, i.enabled and i.id not in game.ctx.today, i.params) for i in getattr(self.queue, 'items', ())]
        hotel_done = account.hotel_points() == stamina.HOTEL_LIMIT and account.hotel_claimed()
        lines, skip, done = stamina.plan_today(found.energy, found.idle, account.weekly_done(), account.today(), items,
                                               found if found.score is not None else None, hotel_done=hotel_done)
        for line in filter(None, (*lines, stamina.hotel_line(account.hotel_points()))):
            note('今日计划 · ' + line)
        if found.energy is None and found.idle is None:
            raise Stuck('体力和空闲行程都没读到，后面的步骤到时各自核对')
        text = ' · '.join((f'体力 {found.energy}/240' if found.energy is not None else '体力没读到',
                           f'空闲行程 {found.idle}/300' if found.idle is not None else '空闲行程没读到'))
        if done:
            text += ' · 已完成：' + '、'.join(BY_ID[k].name for k in done)
        if skip:
            text += ' · 跳过：' + '、'.join(BY_ID[k].name for k in skip)
        return StepResult(
            Status.OK,
            text,
            data={'stamina': found.energy, 'vouchers': found.idle, 'skip': skip, 'done': done},
        )

    def hotel(self, game: Game, params: Mapping[str, Any]) -> str:
        account = self.account()
        week = account.week()
        if os.environ.get('SPH_HOTEL_ANYWAY') == '1':       # 只有这一次启动时专门设了才有，实机验证用
            params = {**params, 'anyway': True}
        elif account.hotel_points() == stamina.HOTEL_LIMIT and (account.hotel_claimed() or not params['claim']) \
                and leaving.owner(game.where()[0]) != 'hotel':
            raise Skip(f'旅馆每周积分已满 {stamina.HOTEL_LIMIT}')
        try:
            return hotel.run(game, params)
        finally:
            if account.week() == week:
                if 'hotel_points' in game.facts:
                    account.set_hotel_points(game.facts['hotel_points'])
                if game.facts.get('hotel_claimed'):
                    account.set_hotel_claimed()


def build(env: Env) -> RealToolbox:
    return RealToolbox(env)
