"""一直开着的帮手：自动战斗、推进对话、跟随任务。在自己的线程里跑，几个可以一起开。"""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, Signal

from .contracts import RunContext, Status

KEYS = ('auto_combat', 'talk', 'quest')


def _run(ctx: RunContext, params: dict):
    from sph.runner import Step
    from sph.steps import helper
    return Step(helper.run).run(ctx, params)


class Helpers(QObject):
    said = Signal(str)          # 正在做什么
    ended = Signal(object, str) # (ctx, 原因)；空的是用户自己停的
    changed = Signal()

    def __init__(self, prefs, run: Callable = _run, parent=None):
        super().__init__(parent)
        self.prefs, self._run = prefs, run
        self.on: set[str] = set()
        self.params: dict = {}              # 帮手每一眼都重新看，开关改了马上生效
        self._ctx: RunContext | None = None
        self._thread: threading.Thread | None = None
        self.ended.connect(self._finish)

    @property
    def active(self) -> bool:
        return bool(self.on)

    def refresh(self) -> None:
        """按开着的帮手和设置，算出线程里要做哪几样。"""
        quest = 'quest' in self.on
        self.params.update(battle='auto_combat' in self.on or quest and self.prefs.quest_battle,
                           talk='talk' in self.on or quest and self.prefs.quest_talk, quest=quest,
                           guard=self.prefs.guard, dodge=self.prefs.dodge)

    def start(self, key: str) -> None:
        self.on.add(key)
        self.refresh()
        if self._ctx is None:
            self._ctx = ctx = RunContext(self.said.emit)
            before = self._thread
            self._thread = threading.Thread(target=self._work, args=(ctx, before), name='helpers', daemon=True)
            self._thread.start()
        self.changed.emit()

    def _work(self, ctx: RunContext, before: threading.Thread | None) -> None:
        if before is not None:
            before.join(5)                  # 上一次的还没收完尾，不能两个一起动鼠标
        if ctx.stop.is_set():
            return
        result = self._run(ctx, self.params)
        if not ctx.stop.is_set():
            self.ended.emit(ctx, result.message if result.status != Status.STOPPED else '')

    def stop(self, key: str = '') -> None:
        """停一个；不写是全停。"""
        self.on = self.on - {key} if key else set()
        self.refresh()
        if not self.on and self._ctx is not None:
            self._ctx.stop.set()
            self._ctx = None
        self.changed.emit()

    def _finish(self, ctx: object, why: str) -> None:
        """自己停下的：游戏关了、出错了。忽略已经被新线程取代的旧结束信号。"""
        if ctx is not self._ctx:
            return
        if why:
            self.said.emit(why)             # 先说原因，再当作停了：界面只把话记给还开着的帮手
        self.on.clear()
        self._ctx = None
        self.changed.emit()

    def shutdown(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.join(3)
