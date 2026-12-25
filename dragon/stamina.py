"""账号记录：周本每周领了几次、旅馆每周积分、最近看到的体力和空闲行程（兑换券）。

重案回顾每周最多领 3 次奖励，只有领取时才扣次数。按游戏刷新时间（北京时间 reset_hour 点）
算“这一周”，周一刷新。游戏里周本详情页写着「本周可收取奖励次数：N/3」，看到了就以它为准
（set_left），没看到才按脚本自己领的次数累加（add）。

记录放在 state/account.json，不存 UID 或任何账号信息。文件坏了或是上一周的，周本当作本周 0 次。
以前的 state/weekly.json 只读不写，用来接上升级前的次数。
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

from .store import _BEIJING, _atomic_write, game_day

WEEKLY_LIMIT = 3
WEEKLY_UNIT = 60
HOTEL_LIMIT = 3000      # 希尔伯特旅馆每周积分上限，周一刷新
FILE = 'account.json'
OLD_FILE = 'weekly.json'


def week_of(day: str) -> str:
    year, week, _ = date.fromisoformat(day).isocalendar()
    return f'{year}-W{week:02d}'


def weekday_of(day: str) -> int:
    """1=周一 … 7=周日。"""
    return date.fromisoformat(day).isoweekday()


def _count(n, top: int) -> int | None:
    return n if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= top else None


class Account:
    """state/account.json 的读写。每次读写都重新读文件，别的步骤写的内容不会被覆盖掉。"""

    def __init__(self, folder: Path | str, reset_hour: int = 5, now=None):
        self.folder = Path(folder)
        self.path = self.folder / FILE
        self.reset_hour = reset_hour
        self._now = now

    def _clock(self) -> datetime:
        """北京时间，和 progress.json 的写法一致。"""
        return (self._now() if self._now else datetime.now(_BEIJING)).astimezone(_BEIJING)

    def _day(self) -> str:
        return game_day(self._now() if self._now else None, self.reset_hour)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            data = {}
            try:
                old = json.loads((self.folder / OLD_FILE).read_text(encoding='utf-8'))
            except (OSError, ValueError):
                old = None
            if isinstance(old, dict):
                data['weekly'] = {'week': old.get('week'), 'done': old.get('done'), 'from': 'script'}
        return data

    def _save(self, data: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    # 周本
    def weekly_done(self) -> int:
        w = self._load().get('weekly')
        if not isinstance(w, dict) or w.get('week') != week_of(self._day()):
            return 0
        return _count(w.get('done'), WEEKLY_LIMIT) or 0

    def weekly_from_game(self) -> bool:
        """本周的次数是不是从游戏里读到的（不是脚本自己估的）。"""
        w = self._load().get('weekly')
        return isinstance(w, dict) and w.get('week') == week_of(self._day()) and w.get('from') == 'game'

    def _set_weekly(self, done: int, source: str) -> int:
        data = self._load()
        data['weekly'] = {'week': week_of(self._day()), 'done': done, 'from': source}
        self._save(data)
        return done

    def add_weekly(self, claims: int) -> int:
        return self._set_weekly(min(WEEKLY_LIMIT, self.weekly_done() + max(0, claims)), 'script')

    def set_weekly_left(self, left: int) -> int:
        """游戏里显示还能领 left 次。返回本周已领次数。"""
        left = max(0, min(WEEKLY_LIMIT, left))
        return self._set_weekly(WEEKLY_LIMIT - left, 'game')

    # 旅馆
    def hotel_points(self) -> int | None:
        """本周在游戏里看到的旅馆积分；这周还没看过是 None。"""
        h = self._load().get('hotel')
        if not isinstance(h, dict) or h.get('week') != week_of(self._day()):
            return None
        return _count(h.get('points'), HOTEL_LIMIT)

    def set_hotel_points(self, points: int) -> None:
        if _count(points, HOTEL_LIMIT) is None:
            return
        claimed = self.hotel_claimed()
        data = self._load()
        data['hotel'] = {'week': week_of(self._day()), 'points': points,
                         'at': self._clock().isoformat(timespec='seconds')}
        if claimed:
            data['hotel']['claimed'] = True
        self._save(data)

    def hotel_claimed(self) -> bool:
        """本周的每周报酬是不是已经看到领完了。"""
        h = self._load().get('hotel')
        return isinstance(h, dict) and h.get('week') == week_of(self._day()) and h.get('claimed') is True

    def set_hotel_claimed(self) -> None:
        data = self._load()
        h = data.get('hotel')
        if isinstance(h, dict) and h.get('week') == week_of(self._day()):
            h['claimed'] = True
            self._save(data)

    # 体力、空闲行程：只记最近一次看到的值和时间，给面板和下次计划参考
    def note(self, key: str, value: int) -> None:
        if key not in ('stamina', 'vouchers') or _count(value, 999) is None:
            return
        data = self._load()
        data[key] = {'value': value, 'at': self._clock().isoformat(timespec='seconds'), 'day': self._day()}
        self._save(data)

    def seen(self, key: str) -> tuple[int, str] | None:
        """（数值，看到的时间）。没有记录返回 None。"""
        item = self._load().get(key)
        if not isinstance(item, dict) or _count(item.get('value'), 999) is None:
            return None
        return item['value'], str(item.get('at', ''))

    def today(self) -> int:
        return weekday_of(self._day())

    def week(self) -> str:
        """现在是哪一周。开始前后不一样，说明中途过了每周刷新，之前看到的数字不能记到新的一周。"""
        return week_of(self._day())


class WeeklyCount:
    """旧接口，清体力用：周本本周已领几次。数据在账号记录里。"""

    def __init__(self, folder: Path | str, reset_hour: int = 5, now=None):
        self.account = Account(folder, reset_hour, now)
        self.path = self.account.path

    def done(self) -> int:
        return self.account.weekly_done()

    def add(self, claims: int) -> int:
        return self.account.add_weekly(claims)

    def set_left(self, left: int) -> int:
        return self.account.set_weekly_left(left)

    def today(self) -> int:
        return self.account.today()

    def week(self) -> str:
        return self.account.week()


# ---- 资源盘点后的今日计划 ----

def hotel_line(points: int | None) -> str:
    """旅馆本周进度，给人看的一行。"""
    if points is None:
        return ''
    if points >= HOTEL_LIMIT:
        return f'旅馆：本周积分 {points}/{HOTEL_LIMIT}，已经拿满'
    return f'旅馆：本周积分 {points}/{HOTEL_LIMIT}，还差 {HOTEL_LIMIT - points}（要打就勾选「希尔伯特旅馆」）'


COFFEE_COST = {'daily': 20, 'peak': 2}     # 每局领奖花的空闲行程，和 affairs.minimum 一致
VINE_MIN = 5                                # 红藤领奖最少要剩的空闲行程，和 toolbox 里红藤的续跑判断一致


def _dungeon_unit(name: str) -> int:
    from sph.steps.trials import GROUPS
    return WEEKLY_UNIT if name in GROUPS['重案回顾'] else 30


def plan_today(stamina_now: int | None, vouchers: int | None, weekly_done: int, weekday: int,
               items, activity=None, *, hotel_done: bool = False) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """资源盘点之后，按设置算出今天各步骤大概做多少。

    items：按队列顺序的 (步骤 id, 是否勾选, 参数)。activity：盘点看到的（sph.steps.survey.Found），活跃度
    没读到时是 None。返回（给人看的几行说明，{要跳过的步骤: 原因}，{已完成的步骤: 原因}）。
    这里只做“够不够一份”的判断，真正领奖时各步骤还会按游戏里的数字再核对一次。
    """
    from .catalog import defaults
    lines: list[str] = []
    skip: dict[str, str] = {}
    done: dict[str, str] = {}
    idle = vouchers
    spend_energy = spend_idle = 0     # 按计划今天会花的体力、空闲行程
    on = {step_id: dict(params) for step_id, enabled, params in items if enabled}
    for step_id, enabled, params in items:
        if not enabled:
            continue
        if step_id == 'training':
            p = {**defaults('training'), **dict(params)}
            if stamina_now is None:
                lines.append('清体力：没读到体力，到时现看')
                continue
            reserve = p['reserve'] if isinstance(p['reserve'], int) else 0
            avail = max(0, stamina_now - reserve)
            have = f'体力 {stamina_now}' + (f'（保留 {reserve}）' if reserve else '')
            parts = []
            weekly = 0
            if p['weekly'] is True:
                if weekly_done >= WEEKLY_LIMIT:
                    parts.append('周本本周已领满')
                elif weekday < p['weekly_from']:
                    parts.append(f'周本周{"一二三四五六日"[p["weekly_from"] - 1]}才开始')
                else:
                    weekly = min(WEEKLY_LIMIT - weekly_done, avail // WEEKLY_UNIT)
                    if weekly:
                        parts.append(f'周本「{p["weekly_name"]}」{weekly} 次（{weekly * WEEKLY_UNIT} 点）')
                    else:
                        parts.append(f'周本还能领 {WEEKLY_LIMIT - weekly_done} 次，但体力不够 60')
            unit = _dungeon_unit(p['name'])
            use = (avail - weekly * WEEKLY_UNIT) // unit * unit
            if use:
                if unit == 30 and p['double'] is True:
                    pieces = [f'双倍 {use // 60} 次' if use // 60 else '', f'单倍 {use % 60 // 30} 次' if use % 60 else '']
                    detail = '、'.join(x for x in pieces if x)
                else:
                    detail = f'{use // unit} 次'
                parts.append(f'{p["name"]} {use} 点（{detail}）')
            spend_energy = weekly * WEEKLY_UNIT + use
            if weekly or use:
                lines.append(f'清体力：{have} → ' + '，'.join(parts))
            else:
                skip['training'] = f'{have}，不够一份（{unit} 点）'
                lines.append('清体力：' + '，'.join([skip['training'], *parts]) + '，今天跳过')
        elif step_id in ('coffee', 'vine'):
            p = {**defaults(step_id), **dict(params)}
            name = '咖啡' if step_id == 'coffee' else '红藤'
            if p['claim'] is not True:
                lines.append(f'{name}：不领奖，不花空闲行程')
                continue
            need = COFFEE_COST.get(p.get('mode'), 20) if step_id == 'coffee' else VINE_MIN
            if idle is None:
                lines.append(f'{name}：没读到空闲行程，到时现看')
                continue
            if idle < need:
                skip[step_id] = f'空闲行程 {idle} 点，不足一局 {need} 点'
                lines.append(f'{name}：{skip[step_id]}，今天不开')
                continue
            if step_id == 'coffee':
                rounds = min(p['rounds'], min(p['budget'], idle) // need)
                lines.append(f'咖啡：空闲行程 {idle} 点 → 最多 {rounds} 局（每局 {need} 点）')
                idle -= rounds * need
                spend_idle += rounds * need
            else:
                lines.append(f'红藤：空闲行程 {idle} 点，最多花 {min(p["budget"], idle)} 点')
                spend_idle += min(p['budget'], idle)
                idle -= min(p['budget'], idle)
    if activity is not None and 'rewards' in on:
        if activity.score is not None and activity.score >= ACTIVITY_GOAL and getattr(activity, 'roam_claimed', False):
            done['rewards'] = '今天活跃度已满 100 且每日奖励已领完'
            lines.append(f'活跃：现在 {activity.score}，每日奖励已全部领完，记为已完成「领取日常奖励」')
        else:
            lines.append(_activity_line(activity, spend_energy, spend_idle, 'estate' in on,
                                        {**defaults('rewards'), **on['rewards']}, idle))
    if hotel_done and 'hotel' in on and os.environ.get('SPH_HOTEL_ANYWAY') != '1':
        done['hotel'] = '本周旅馆积分 3000/3000 且每周报酬已领完'
        lines.append('旅馆：本周积分 3000/3000 且每周报酬已领完，记为已完成')
    return lines, skip, done


ACTIVITY_GOAL = 100


def _activity_line(activity, spend_energy: int, spend_idle: int, estate_on: bool, rewards: dict,
                   idle_left: int | None) -> str:
    """按今天的任务列表和计划，估算活跃能到多少；不到 100 时写明差多少、怎么补。"""
    total = 0
    open_rows = []
    for task in activity.tasks:
        name, pts, cur, need, key = task.name, task.points, task.done, task.goal, task.kind
        if (cur >= need or key == 'energy' and cur + spend_energy >= need
                or key == 'leisure' and cur + spend_idle >= need or key == 'estate' and estate_on):
            total += pts
        else:
            open_rows.append((name, pts, key))
    total = max(total, activity.score)
    if total >= ACTIVITY_GOAL:
        return f'活跃：现在 {activity.score}，按计划能到 {total}，够 100'
    gap = ACTIVITY_GOAL - total
    fills, wants = [], []
    filled = 0
    for name, pts, key in open_rows:
        if key == 'leisure':
            if rewards.get('coffee') is not True:
                wants.append(f'「做一局咖啡」（+{pts}）')
            elif idle_left is not None and idle_left < 10:
                wants.append(f'空闲行程不够 10 点做峰值营业（+{pts}）')
            else:
                fills.append(f'领奖时做一局峰值营业，花 10 点空闲行程（+{pts}）')
                filled += pts
        elif key == 'item':
            if rewards.get('consumable') is True:
                fills.append(f'领奖时用 1 个绿色消耗品（+{pts}）')
                filled += pts
            else:
                wants.append(f'「用 1 个绿色消耗品」（+{pts}）')
    text = f'活跃：现在 {activity.score}，按计划能到 {total}，还差 {gap}'
    if fills:
        text += '；' + '，'.join(fills)
        text += '，补上就够 100' if filled >= gap else f'，补上后还差 {gap - filled}'
    if wants:
        toggles = [w for w in wants if w.startswith('「')]
        notes = [w for w in wants if not w.startswith('「')]
        if toggles:
            text += '；可在「领取日常奖励」里打开' + '、'.join(toggles)
        if notes:
            text += ''.join('；' + w for w in notes)
    manual = [f'{name}（+{pts}）' for name, pts, key in open_rows if key not in ('leisure', 'item', 'energy', 'estate')]
    if manual:
        text += '；脚本做不了、要手动：' + '、'.join(manual)
    return text
