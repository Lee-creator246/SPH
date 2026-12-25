"""没有游戏也能跑的假工具箱，给界面和编排开发、测试用。"""
from .catalog import STEPS
from .contracts import Status, StepResult


class FakeRunner:
    def __init__(self, result=None, seconds=0.0):
        self.result = result or StepResult(Status.OK, '完成（模拟）')
        self.seconds, self.calls = seconds, 0

    def run(self, ctx, params):
        self.calls += 1
        ctx.note('模拟运行中')
        if ctx.wait(self.seconds):
            return StepResult(Status.STOPPED, '已停止')
        return self.result

    def abort(self):
        pass


class FakeWorld:
    def __init__(self):
        self.log = []

    def go_home(self, ctx):
        self.log.append('home')
        return StepResult(Status.OK, '已在大世界')

    def close_game(self, ctx):
        self.log.append('close')
        return StepResult(Status.OK, '游戏已关闭')


class FakeToolbox:
    def __init__(self, seconds=0.0, **results):
        self.runners = {s.id: FakeRunner(results.get(s.id), seconds) for s in STEPS}
        self.world, self.released = FakeWorld(), 0

    def watch(self):
        pass

    def release(self):
        self.released += 1
