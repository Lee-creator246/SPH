"""一条龙各模块之间的约定。

除“底座”负责人外，任何 agent 都不要改这个文件。
确实要改时，写进交接单的“接口变更请求”，不要自己动手。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol


class Status(str, Enum):
    PENDING = 'pending'    # 还没轮到
    RUNNING = 'running'    # 正在做
    OK = 'ok'              # 做完了
    PARTIAL = 'partial'    # 做了一部分（如活跃度 < 100、协助进行中），本周期还可再跑
    RETRY = 'retry'        # 中断或可安全重试，本周期还可再跑
    SKIPPED = 'skipped'    # 不用做：今天做过、体力不足一份、没有可领的
    FAILED = 'failed'      # 没做成
    STOPPED = 'stopped'    # 用户按了 F8 或点了停止


class RecordStatus(str, Enum):
    """state/progress.json 细粒度步骤状态。"""
    WAIT = 'wait'          # 本周期还没跑
    RUNNING = 'running'    # 正在跑（崩溃后重载为 retry）
    DONE = 'done'          # 已完成，本周期不再跑
    PARTIAL = 'partial'    # 部分完成，本周期可继续跑
    RETRY = 'retry'        # 待重试（上次中断或复核降级），本周期可继续跑
    FAIL = 'fail'          # 失败（含未确认消耗）


def normalize_record_status(raw: str | RecordStatus | None, *, uncertain: bool = False) -> RecordStatus:
    """兼容旧版 progress.json 状态值（ok / failed / pending 等）并规范化为 RecordStatus。"""
    if isinstance(raw, RecordStatus):
        return raw
    val = str(raw or '').strip().lower()
    if val in ('done', 'ok', 'success'):
        return RecordStatus.DONE
    if val == 'running':
        return RecordStatus.RUNNING
    if val == 'partial':
        return RecordStatus.PARTIAL
    if val == 'retry':
        return RecordStatus.RETRY
    if val in ('fail', 'failed') or uncertain:
        return RecordStatus.FAIL
    return RecordStatus.WAIT


@dataclass(frozen=True)
class StepResult:
    status: Status
    message: str                # 一句中文，直接给用户看
    fatal: bool = False         # True：后面的也别做了（没权限、要手动登录、游戏已关闭）
    uncertain: bool = False     # True：可能已经消耗但没看到回执，今天不自动重跑
    data: Mapping[str, Any] = field(default_factory=dict)  # 给后面步骤用，只放能写进 JSON 的值


class RunContext:
    """一次队列运行共用一个。步骤里所有等待都用 wait()，这样按停止能马上停。"""

    def __init__(self, note: Callable[[str], None] = lambda text: None):
        self.stop = threading.Event()   # 直接当作任务的 stop 事件使用
        self.reason = ''                # 'user' 或 'timeout'
        self.note = note                # note('一句进度')
        self.today: dict[str, Mapping[str, Any]] = {}   # 今天已完成步骤的 data
        self.partial: dict[str, dict[str, Any]] = {}    # 今天没做完的步骤，已经做掉、花掉的部分
        self.keep_partial: Callable[[str, dict[str, Any]], None] = lambda step_id, data: None   # 存到硬盘
        self.observations: dict[str, dict[str, Any]] = {}          # 供跑完复核（reward_check）读取的观测数据
        self.partial_marks: dict[str, tuple[str, dict[str, Any]]] = {}  # 步骤运行中标记的未满/进行中状态
        self.stuck: Any = None                                     # 当前步骤绑定的 StuckDetector（可选）

    def save(self, step_id: str, data: dict[str, Any]) -> None:
        """记下这一步已经做掉的部分。中途停下、关机、再次开始时从剩下的接着做。"""
        self.partial[step_id] = dict(data)
        try:
            self.keep_partial(step_id, dict(data))
        except Exception:
            pass                        # 存不成不影响正在做的事

    def observe(self, step_id: str, **fields: Any) -> None:
        """记录步骤观测值，供整条跑完后的 reward_check 复核。"""
        self.observations.setdefault(step_id, {}).update(fields)

    def mark_partial(self, step_id: str, reason: str = '', data: Mapping[str, Any] | None = None) -> None:
        """标记该步骤本次仅部分完成（如活跃 < 100 或协助进行中），后续运行可补做。"""
        self.partial_marks[step_id] = (str(reason), dict(data or {}))

    def check_frame(self, frame: Any) -> float:
        """喂给当前步骤的 StuckDetector（若已绑定）。"""
        if self.stuck is not None:
            return self.stuck.feed_frame(frame)
        return 0.0

    def record_click(self, target: Any) -> None:
        """向当前步骤的 StuckDetector 记录一次点击（若已绑定）。"""
        if self.stuck is not None:
            self.stuck.record_click(target)

    def wait(self, seconds: float) -> bool:
        """返回 True 表示被要求停止。"""
        return self.stop.wait(seconds)


class StepRunner(Protocol):
    """一个步骤。run() 在编排线程里同步执行，做完才返回，不抛异常。"""
    def run(self, ctx: RunContext, params: Mapping[str, Any]) -> StepResult: ...
    def abort(self) -> None: ...        # 从别的线程叫停，必须立刻返回


class WorldPort(Protocol):
    def go_home(self, ctx: RunContext) -> StepResult: ...      # 回到大世界
    def close_game(self, ctx: RunContext) -> StepResult: ...   # 正常关闭游戏


@dataclass(frozen=True)
class Env:
    """任务清单以外、步骤需要知道的设置。"""
    launcher_path: str = ''
    guard: bool = True
    dodge: bool = True
    monthly_prompt: bool = True


class Toolbox(Protocol):
    runners: Mapping[str, StepRunner]   # 键就是 catalog 里的步骤 id
    world: WorldPort
    def watch(self) -> None: ...        # 界面定时器约每 28 毫秒调一次，防止鼠标一直按着
    def release(self) -> None: ...      # 松开所有按住的键和鼠标


@dataclass
class QueueItem:
    id: str
    enabled: bool = True
    params: dict[str, Any] = field(default_factory=dict)
    listed: bool = True         # 在不在一条龙的清单里。移出清单后不会做，但设置还留着，加回来接着用
    on_fail: str = ''           # '' 沿用步骤默认，或 'stop' / 'skip' / 'continue'


@dataclass
class QueueConfig:
    items: list[QueueItem]
    close_game: bool = False    # 做完后退出游戏；默认只在全部成功时
    close_on_fail: bool = False # 有任务失败也照样退出，close_game 开着才有用
    reset_hour: int = 5         # 游戏每天几点刷新（北京时间），待用户确认


@dataclass(frozen=True)
class Event:
    kind: str                   # queue_start / step_start / note / step_end / queue_end
    step: str = ''              # 步骤 id
    text: str = ''
    index: int = 0              # 第几项，从 1 开始
    total: int = 0
    result: StepResult | None = None


@dataclass(frozen=True)
class QueueOutcome:
    status: Status              # 只会是 OK / FAILED / STOPPED
    message: str
    results: Mapping[str, StepResult] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        return {Status.OK: 0, Status.STOPPED: 2}.get(self.status, 1)
