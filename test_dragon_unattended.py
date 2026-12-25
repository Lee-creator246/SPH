"""无人值守基础能力（单实例、防睡眠、退出码、结束动作、plan_from）单元测试。不碰游戏，不依赖界面。"""
from __future__ import annotations

import subprocess
import sys
import types
import unittest
import uuid
from pathlib import Path

from dragon.contracts import QueueItem, QueueOutcome, Status, StepResult
import dragon
import dragon.unattended as u


class _FakeProc:
    def __init__(self, returncode: int = 0):
        self.returncode = returncode
        self.stdout = ''
        self.stderr = ''


class ExitCodeTests(unittest.TestCase):
    def test_constants_match_contract(self):
        self.assertEqual(u.EXIT_OK, 0)
        self.assertEqual(u.EXIT_FAIL, 1)
        self.assertEqual(u.EXIT_PARTIAL, 2)
        self.assertEqual(u.EXIT_STUCK, 3)
        self.assertEqual(u.EXIT_ALREADY_RUNNING, 4)
        self.assertEqual(u.EXIT_BAD_ARGS, 5)
        self.assertEqual(u.EXIT_STOPPED, 6)

    def test_classify_queue_outcome(self):
        ok_out = QueueOutcome(Status.OK, 'ok', {
            'launch': StepResult(Status.OK, 'ok'),
            'training': StepResult(Status.SKIPPED, 'done'),
        })
        self.assertEqual(u.classify_exit_code(ok_out), u.EXIT_OK)

        partial_out = QueueOutcome(Status.FAILED, 'partial', {
            'launch': StepResult(Status.OK, 'ok'),
            'training': StepResult(Status.OK, 'ok'),
            'estate': StepResult(Status.FAILED, 'boom'),
        })
        self.assertEqual(u.classify_exit_code(partial_out), u.EXIT_PARTIAL)

        fail_out = QueueOutcome(Status.FAILED, 'fail', {
            'launch': StepResult(Status.FAILED, 'no game'),
            'training': StepResult(Status.OK, 'ok'),
        })
        self.assertEqual(u.classify_exit_code(fail_out), u.EXIT_FAIL)

        all_fail = QueueOutcome(Status.FAILED, 'fail', {
            'estate': StepResult(Status.FAILED, 'err'),
        })
        self.assertEqual(u.classify_exit_code(all_fail), u.EXIT_FAIL)

        stopped_out = QueueOutcome(Status.STOPPED, 'user', {
            'training': StepResult(Status.STOPPED, 'user'),
        })
        self.assertEqual(u.classify_exit_code(stopped_out), u.EXIT_STOPPED)

    def test_classify_flags_and_fine_grained_statuses(self):
        self.assertEqual(u.classify_exit_code(already_running=True), u.EXIT_ALREADY_RUNNING)
        self.assertEqual(u.classify_exit_code(bad_args=True), u.EXIT_BAD_ARGS)
        self.assertEqual(u.classify_exit_code(stuck=True), u.EXIT_STUCK)
        self.assertEqual(u.classify_exit_code(results={'rewards': 'partial', 'training': 'done'}), u.EXIT_PARTIAL)
        self.assertEqual(u.classify_exit_code(results={'training': 'done', 'estate': 'retry'}), u.EXIT_PARTIAL)
        self.assertEqual(u.classify_exit_code(results={'training': 'done'}), u.EXIT_OK)
        self.assertEqual(u.classify_exit_code(results={'training': 'fail'}), u.EXIT_FAIL)

        # Engine._run_step 捕获 StuckError 时返回 Status.FAILED + data={'stuck': True}
        stuck_out = QueueOutcome(Status.FAILED, 'stuck', {
            'launch': StepResult(Status.OK, 'ok'),
            'training': StepResult(Status.FAILED, '检测到卡住：画面长时间无变化', data={'stuck': True}),
        })
        self.assertEqual(u.classify_exit_code(stuck_out), u.EXIT_STUCK)


class SingleInstanceTests(unittest.TestCase):
    def test_name_normalization(self):
        self.assertEqual(u.SingleInstance().name, r'Local\SPH-OneDragon-Run')
        self.assertEqual(u.SingleInstance('MyLock').name, r'Local\MyLock')
        self.assertEqual(u.SingleInstance(r'Global\MyLock').name, r'Global\MyLock')

    def test_real_mutex_acquire_conflict_and_release(self):
        name = f'Local\\SPH-Test-{uuid.uuid4().hex}'
        first = u.SingleInstance(name)
        second = u.SingleInstance(name)
        with first:
            self.assertTrue(first.acquired)
            self.assertFalse(second.acquire())
            with self.assertRaises(u.AlreadyRunning):
                with second:
                    pass
        self.assertFalse(first.acquired)
        # 释放后第二个实例可以成功拿到锁
        with second:
            self.assertTrue(second.acquired)
        second.release()  # 重复释放安全

    def test_disabled_and_custom_backend_override(self):
        disabled = u.SingleInstance('ignored', enabled=False)
        with disabled:
            self.assertTrue(disabled.acquired)
        self.assertFalse(disabled.acquired)

        released = []
        held = [False]

        def backend(name: str):
            if held[0]:
                return False, lambda: None
            held[0] = True
            return True, lambda: (held.__setitem__(0, False), released.append(name))

        a = u.SingleInstance('custom', backend=backend)
        b = u.SingleInstance('custom', backend=backend)
        with a:
            self.assertFalse(b.acquire())
        self.assertEqual(released, [r'Local\custom'])
        with b:
            self.assertTrue(b.acquired)


class KeepAwakeTests(unittest.TestCase):
    def test_real_keep_awake_context_manager(self):
        ka = u.KeepAwake('SPH 单元测试防睡眠')
        with ka:
            if u.IS_WINDOWS:
                self.assertTrue(ka.active)
                self.assertIn(ka.mode, ('power_request', 'execution_state'))
        self.assertFalse(ka.active)
        self.assertEqual(ka.mode, 'noop')

    def test_power_request_path_and_cleanup(self):
        calls = []

        class FakeK32:
            def PowerCreateRequest(self, _ctx):
                calls.append(('create',))
                return 42

            def PowerSetRequest(self, handle, req_type):
                calls.append(('set', handle, req_type))
                return 1

            def PowerClearRequest(self, handle, req_type):
                calls.append(('clear', handle, req_type))
                return 1

            def CloseHandle(self, handle):
                calls.append(('close', handle))
                return 1

            def SetThreadExecutionState(self, flags):
                calls.append(('es', flags))
                return 1

        ka = u.KeepAwake('test', display=True, kernel32=FakeK32())
        with ka:
            self.assertEqual(ka.mode, 'power_request')
            self.assertTrue(ka.active)
        self.assertEqual(ka.mode, 'noop')
        self.assertIn(('create',), calls)
        self.assertIn(('set', 42, 1), calls)
        self.assertIn(('set', 42, 0), calls)
        self.assertIn(('clear', 42, 1), calls)
        self.assertIn(('clear', 42, 0), calls)
        self.assertIn(('close', 42), calls)

    def test_execution_state_fallback_when_power_request_fails(self):
        calls = []

        class FallbackK32:
            def PowerCreateRequest(self, _ctx):
                return 0  # 模拟失败

            def SetThreadExecutionState(self, flags):
                calls.append(flags)
                return 1

        ka = u.KeepAwake('test', display=False, kernel32=FallbackK32())
        with ka:
            self.assertEqual(ka.mode, 'execution_state')
            self.assertTrue(ka.active)
        self.assertEqual(ka.mode, 'noop')
        self.assertEqual(calls, [0x80000001, 0x80000000])

    def test_disabled_noop(self):
        ka = u.KeepAwake('test', enabled=False)
        with ka:
            self.assertFalse(ka.active)
            self.assertEqual(ka.mode, 'noop')


class FinishActionTests(unittest.TestCase):
    def test_none_and_close_game_and_exit(self):
        res_none = u.run_finish_action('none', u.EXIT_OK)
        self.assertFalse(res_none.executed)

        closed = []
        res_close = u.run_finish_action('close_game', u.EXIT_FAIL, close_game_fn=lambda: closed.append(True) or True)
        self.assertTrue(res_close.executed)
        self.assertEqual(len(closed), 1)

        exited = []
        res_exit = u.run_finish_action(
            'exit',
            u.EXIT_PARTIAL,
            close_game_fn=lambda: closed.append(True) or True,
            exit_fn=lambda code: exited.append(code),
        )
        self.assertTrue(res_exit.executed)
        self.assertEqual(exited, [u.EXIT_PARTIAL])

    def test_shutdown_only_runs_on_ok_or_partial(self):
        cmds = []

        def fake_run(cmd, **_kwargs):
            cmds.append(cmd)
            return _FakeProc(0)

        for code in (u.EXIT_FAIL, u.EXIT_STUCK, u.EXIT_STOPPED):
            res = u.run_finish_action('shutdown', code, close_game_fn=lambda: True, runner=fake_run)
            self.assertFalse(res.executed)
        self.assertEqual(cmds, [])

        for code in (u.EXIT_OK, u.EXIT_PARTIAL):
            res = u.run_finish_action(
                'shutdown',
                code,
                shutdown_seconds=60,
                close_game_fn=lambda: True,
                runner=fake_run,
            )
            self.assertTrue(res.executed)
        self.assertEqual(len(cmds), 2)
        self.assertEqual(cmds[0][:4], ['shutdown', '/s', '/t', '60'])

    def test_cancel_shutdown(self):
        seen = []
        ok = u.cancel_shutdown(runner=lambda cmd, **_kw: (seen.append(cmd), _FakeProc(0))[1])
        self.assertTrue(ok)
        self.assertEqual(seen, [['shutdown', '/a']])

        not_ok = u.cancel_shutdown(runner=lambda cmd, **_kw: _FakeProc(1116))
        self.assertFalse(not_ok)

    def test_sleep_and_hibernate_gating(self):
        calls = []
        fake_powrprof = types.SimpleNamespace(
            SetSuspendState=lambda hib, force, wake: (calls.append((hib, force, wake)), 1)[1]
        )
        self.assertFalse(u.run_finish_action('sleep', u.EXIT_FAIL, close_game_fn=lambda: True, powrprof=fake_powrprof).executed)
        self.assertTrue(u.run_finish_action('sleep', u.EXIT_OK, close_game_fn=lambda: True, powrprof=fake_powrprof).executed)
        self.assertTrue(u.run_finish_action('hibernate', u.EXIT_PARTIAL, close_game_fn=lambda: True, powrprof=fake_powrprof).executed)
        self.assertEqual(calls, [(False, False, False), (True, False, False)])

    def test_invalid_action_raises(self):
        with self.assertRaises(ValueError):
            u.normalize_after_run('reboot')


class PlanFromTests(unittest.TestCase):
    def test_slices_strings_and_queue_items(self):
        names = ['launch', 'survey', 'training', 'estate', 'rewards']
        self.assertEqual(u.plan_from(names, ''), names)
        self.assertEqual(u.plan_from(names, None), names)
        self.assertEqual(u.plan_from(names, 'estate'), ['estate', 'rewards'])

        items = [QueueItem(s) for s in names]
        sliced = u.plan_from(items, 'training')
        self.assertEqual([i.id for i in sliced], ['training', 'estate', 'rewards'])

    def test_supports_chinese_step_name_and_preserve(self):
        items = [QueueItem('launch'), QueueItem('survey'), QueueItem('training'), QueueItem('estate'), QueueItem('rewards')]
        sliced = u.plan_from(items, '房产派遣')
        self.assertEqual([i.id for i in sliced], ['estate', 'rewards'])

        with_launch = u.plan_from(items, 'estate', preserve=('launch',))
        self.assertEqual([i.id for i in with_launch], ['launch', 'estate', 'rewards'])

        from_launch = u.plan_from(items, 'launch', preserve=('launch',))
        self.assertEqual([i.id for i in from_launch], ['launch', 'survey', 'training', 'estate', 'rewards'])

    def test_unknown_step_raises_value_error(self):
        with self.assertRaises(ValueError):
            u.plan_from(['launch', 'training'], 'not_a_step')

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.unattended; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code], cwd=Path(__file__).parent, check=True)

    def test_dragon_unattended_callable_backward_compatibility(self):
        # 导入子模块后，app.py 里的 dragon.unattended(argv) 仍可正常调用
        self.assertTrue(dragon.unattended(['app.py', '-t', '一条龙']))
        self.assertFalse(dragon.unattended(['app.py']))


if __name__ == '__main__':
    unittest.main()
