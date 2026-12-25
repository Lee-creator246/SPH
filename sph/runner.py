"""把 sph.steps 里的任务接到一条龙上（dragon.contracts 里的 StepRunner）。"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from dragon.contracts import RunContext, Status, StepResult

from .game import Game, NeedUser, Stopped, Stuck

log = logging.getLogger('sph.runner')
Work = Callable[[Game, Mapping[str, Any]], 'str | StepResult']


class Skip(Exception):
    """今天不用做，文字给用户看。"""


class Step:
    """一个任务。不管里面出什么错，都松开按键、关掉截图，再返回一句能看懂的话。

    花掉的东西随时存进 ctx.partial：中途停下、关机，再开始时从剩下的接着做。
    """

    def __init__(self, work: Work, make: Callable[[RunContext], Game] = Game,
                 cannot: Callable[[Mapping[str, Any]], str] = lambda params: '', id: str = '', final: bool = True):
        self.work, self.make, self.cannot, self.id = work, make, cannot, id
        self.final = final                  # 做完就清掉「做到哪」。只是替这个任务收尾时不清
        self.game: Game | None = None       # 最近一次用的
        self._ctx: RunContext | None = None

    def run(self, ctx: RunContext, params: Mapping[str, Any]) -> StepResult:
        if why := self.cannot(params):
            return StepResult(Status.FAILED, why)
        if self.final and (why := self._surveyed(ctx)):
            return StepResult(Status.SKIPPED, f'资源盘点：{why}，今天不做')
        self._ctx = ctx
        game = self.game = self.make(ctx)
        before = game.earlier = dict(ctx.partial.get(self.id, {}))

        def total() -> dict[str, Any]:
            return {**before, **{k: before.get(k, 0) + v for k, v in game.spent.items()}}

        def ended(status: Status, message: str, fatal: bool = False) -> StepResult:
            return StepResult(status, message, fatal, uncertain=bool(game.pending), data=total())

        game.on_spend = lambda: ctx.save(self.id, total()) if self.id else None
        try:
            done = self.work(game, params)
            if isinstance(done, str):
                done = ended(Status.OK, done)
            if done.status == Status.OK and self.final:
                ctx.partial.pop(self.id, None)
            return done
        except Skip as why:
            return ended(Status.SKIPPED, str(why))
        except Stopped:
            return ended(Status.STOPPED, '已停止')
        except NeedUser as error:
            return ended(Status.FAILED, str(error), True)
        except Stuck as error:
            return ended(Status.FAILED, str(error))
        except PermissionError as error:
            return ended(Status.FAILED, str(error), True)
        except Exception as error:
            log.exception('任务出错')
            return ended(Status.FAILED, f'程序出错：{type(error).__name__}')
        finally:
            game.hands.release()
            game.camera.close()
            self._ctx = None

    def _surveyed(self, ctx: RunContext) -> str:
        """资源盘点认为这个任务今天不够一份时的原因。"""
        data = ctx.today.get('survey')
        skip = data.get('skip') if isinstance(data, Mapping) else None
        why = skip.get(self.id) if isinstance(skip, Mapping) else None
        return why if isinstance(why, str) else ''

    def abort(self) -> None:
        if self._ctx:
            self._ctx.stop.set()
