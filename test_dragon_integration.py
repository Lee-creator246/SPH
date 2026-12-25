"""同一天跑两次：做完的跳过，花掉的体力传给领奖。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dragon import store
from dragon.contracts import QueueConfig, QueueItem, Status, StepResult
from dragon.engine import Engine
from dragon.fake import FakeToolbox


class SameDay(unittest.TestCase):
    def test_second_run_skips_finished_and_energy_reaches_rewards(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        seen = []

        def run(**results):
            box = FakeToolbox(**results)
            original = box.runners['rewards'].run
            box.runners['rewards'].run = lambda ctx, p: (seen.append(ctx.today.get('training')), original(ctx, p))[1]
            cfg = QueueConfig([QueueItem(i) for i in ('launch', 'training', 'rewards')])
            return Engine(box, store.Progress(root), None).run(cfg), box
        first, _ = run(training=StepResult(Status.OK, '完成', data={'energy': 180}),
                       rewards=StepResult(Status.FAILED, '没认出页面'))
        second, box = run()
        self.assertEqual((first.status, second.status), (Status.FAILED, Status.OK))
        self.assertEqual(box.runners['training'].calls, 0)
        self.assertEqual(second.results['training'].status, Status.SKIPPED)
        # 第二次没有重新刷本，领奖仍然要知道今天已经消耗了 180 点
        self.assertEqual(seen, [{'energy': 180}, {'energy': 180}])
        saved = json.loads((root / 'progress.json').read_text(encoding='utf-8'))
        self.assertNotIn('launch', saved['steps'])


if __name__ == '__main__':
    unittest.main()
