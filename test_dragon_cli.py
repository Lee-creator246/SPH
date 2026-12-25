"""命令行参数解析与无界面运行测试。不碰游戏，不依赖界面。"""
import shlex
import subprocess
import sys
from pathlib import Path
import unittest

from dragon import cli
import dragon.unattended as u
from dragon.contracts import QueueConfig, QueueItem, QueueOutcome, Status, StepResult


class CliParse(unittest.TestCase):
    def test_empty_args(self):
        opt = cli.parse([])
        self.assertFalse(opt.run)
        self.assertFalse(opt.exit_after)
        self.assertIsNone(opt.close_game)
        self.assertFalse(opt.force)
        self.assertEqual(opt.only, ())
        self.assertEqual(opt.error, '')
        self.assertEqual(opt.start_from, '')
        self.assertEqual(opt.after_run, '')
        self.assertFalse(opt.cancel_shutdown)
        self.assertEqual(opt.shutdown_seconds, 60)

    def test_known_task_names_enable_run(self):
        for argv in (
            ['-t', '一条龙'],
            ['-t', 'dragon'],
            ['-t', 'DRAGON'],
            ['-t', '1'],
            ['--task', '一条龙'],
            ['--task=dragon'],
            ['-t=1'],
        ):
            with self.subTest(argv=argv):
                opt = cli.parse(argv)
                self.assertTrue(opt.run)
                self.assertEqual(opt.error, '')
                self.assertEqual(opt.only, ())

    def test_exit_force_and_close_game_flags(self):
        opt = cli.parse(['-t', '一条龙', '-e', '--close-game', '--force'])
        self.assertTrue(opt.run)
        self.assertTrue(opt.exit_after)
        self.assertIs(opt.close_game, True)
        self.assertTrue(opt.force)

        opt2 = cli.parse(['--exit', '--no-close-game'])
        self.assertFalse(opt2.run)
        self.assertTrue(opt2.exit_after)
        self.assertIs(opt2.close_game, False)

        # 同时传入时以后面的为准
        opt3 = cli.parse(['--close-game', '--no-close-game'])
        self.assertIs(opt3.close_game, False)

    def test_only_splits_strips_and_deduplicates(self):
        opt = cli.parse(['--only', 'training, rewards , training, '])
        self.assertEqual(opt.only, ('training', 'rewards'))

        opt2 = cli.parse(['--only=estate'])
        self.assertEqual(opt2.only, ('estate',))

        opt3 = cli.parse(['--only', ''])
        self.assertEqual(opt3.only, ())

    def test_from_after_run_and_cancel_shutdown_flags(self):
        opt = cli.parse(['-t', '一条龙', '--from', 'estate', '--after-run', 'shutdown', '--shutdown-seconds', '90'])
        self.assertTrue(opt.run)
        self.assertEqual(opt.error, '')
        self.assertEqual(opt.start_from, 'estate')
        self.assertEqual(opt.after_run, 'shutdown')
        self.assertEqual(opt.shutdown_seconds, 90)

        for action in u.AFTER_RUN_ACTIONS:
            with self.subTest(action=action):
                o = cli.parse(['-t', 'dragon', f'--after-run={action}', '--from=rewards'])
                self.assertEqual(o.error, '')
                self.assertEqual(o.after_run, action)
                self.assertEqual(o.start_from, 'rewards')

        cancel_opt = cli.parse(['--cancel-shutdown'])
        self.assertTrue(cancel_opt.cancel_shutdown)
        self.assertEqual(cancel_opt.error, '')

    def test_invalid_from_after_run_or_shutdown_seconds_records_error(self):
        for argv in (
            ['-t', '一条龙', '--from'],
            ['-t', '一条龙', '--from='],
            ['-t', '一条龙', '--after-run', 'reboot'],
            ['-t', '一条龙', '--after-run'],
            ['-t', '一条龙', '--after-run='],
            ['-t', '一条龙', '--shutdown-seconds', '-5'],
            ['-t', '一条龙', '--shutdown-seconds=abc'],
        ):
            with self.subTest(argv=argv):
                opt = cli.parse(argv)
                self.assertTrue(opt.error)
                self.assertTrue(opt.only[0].startswith(cli.UNKNOWN_TASK_PREFIX))

    def test_unknown_task_name_forces_unattended_failure(self):
        opt = cli.parse(['-t', '不存在的任务', '-e'])
        self.assertTrue(opt.run)
        self.assertTrue(opt.exit_after)
        self.assertIn('不存在的任务', opt.error)
        self.assertTrue(opt.only)
        self.assertTrue(opt.only[0].startswith(cli.UNKNOWN_TASK_PREFIX))

    def test_missing_or_empty_task_name_never_exits_and_fails_safely(self):
        for argv, expect_exit in (
            (['-t', ''], False),
            (['-t', '   ', '-e'], True),
            (['-t'], False),
            (['-t', '-e'], True),
            (['--task='], False),
        ):
            with self.subTest(argv=argv):
                opt = cli.parse(argv)
                self.assertTrue(opt.run)
                self.assertEqual(opt.exit_after, expect_exit)
                self.assertTrue(opt.error)
                self.assertTrue(opt.only)
                self.assertTrue(opt.only[0].startswith(cli.UNKNOWN_TASK_PREFIX))

    def test_unknown_other_arguments_are_ignored(self):
        opt = cli.parse(['--unknown', 'value', '-x', 'extra', '-t', '一条龙', '-e', '--foo=bar'])
        self.assertTrue(opt.run)
        self.assertTrue(opt.exit_after)
        self.assertEqual(opt.error, '')

        opt2 = cli.parse(['--self-test', '--unknown'])
        self.assertFalse(opt2.run)
        self.assertEqual(opt2.error, '')

    def test_automas_command_line_format(self):
        # AUTO-MAS 用 shlex.split 拆分脚本参数，去掉 python 参数和脚本路径后传给 app.py
        tokens = shlex.split('-X utf8 ../main/app.py -t 一条龙 -e --close-game')
        opt = cli.parse(tokens[3:])
        self.assertEqual(opt, cli.Options(run=True, exit_after=True, close_game=True, force=False, only=(), error=''))

    def test_options_positional_compatibility(self):
        # 接口约定里的 5 个位置参数仍可正常构造
        opt = cli.Options(True, True, None, False, ('training',))
        self.assertTrue(opt.run)
        self.assertEqual(opt.only, ('training',))
        self.assertEqual(opt.error, '')

    def test_engine_run_kwargs_and_prepare_cfg_for_run(self):
        opt = cli.parse(['-t', '一条龙', '--from', 'estate', '--after-run', 'shutdown'])
        cfg = QueueConfig([QueueItem('launch'), QueueItem('training'), QueueItem('estate'), QueueItem('rewards')], close_game=True)

        def legacy_run(c, *, only=(), force=False):
            return c

        def modern_run(c, *, only=(), force=False, start_from=''):
            return c

        cfg_legacy, kw_legacy = cli._prepare_cfg_for_run(cfg, opt, legacy_run)
        self.assertNotIn('start_from', kw_legacy)
        self.assertEqual([i.id for i in cfg_legacy.items], ['estate', 'rewards'])
        self.assertFalse(cfg_legacy.close_game)

        cfg_modern, kw_modern = cli._prepare_cfg_for_run(cfg, opt, modern_run)
        self.assertEqual(kw_modern.get('start_from'), 'estate')
        self.assertEqual([i.id for i in cfg_modern.items], ['launch', 'training', 'estate', 'rewards'])

    def test_run_cli_cancel_shutdown_and_bad_args(self):
        called = []
        code = cli.run_cli(['--cancel-shutdown'], cancel_fn=lambda: (called.append(True), True)[1])
        self.assertEqual(code, u.EXIT_OK)
        self.assertEqual(called, [True])

        self.assertEqual(cli.run_cli([]), u.EXIT_BAD_ARGS)
        self.assertEqual(cli.run_cli(['-t', '一条龙', '--after-run', 'bad']), u.EXIT_BAD_ARGS)

    def test_run_cli_single_instance_keep_awake_and_finish_action(self):
        events = []
        busy_lock = u.SingleInstance('busy', backend=lambda _n: (False, lambda: None))
        code_busy = cli.run_cli(['-t', '一条龙'], single_instance=busy_lock, keep_awake=u.KeepAwake(enabled=False))
        self.assertEqual(code_busy, u.EXIT_ALREADY_RUNNING)

        def ok_backend(name):
            events.append(('lock_acquire', name))
            return True, lambda: events.append(('lock_release', name))

        ok_lock = u.SingleInstance('test-cli', backend=ok_backend)
        awake = u.KeepAwake(enabled=False)

        def fake_exec(opt):
            events.append(('exec', opt.start_from))
            return QueueOutcome(Status.FAILED, 'partial', {
                'training': StepResult(Status.OK, 'ok'),
                'estate': StepResult(Status.FAILED, 'err'),
            })

        def fake_finish(action, exit_code, **kwargs):
            events.append(('finish', action, exit_code, kwargs.get('shutdown_seconds')))

        code = cli.run_cli(
            ['-t', '一条龙', '--from', 'training', '--after-run', 'shutdown', '--shutdown-seconds', '45'],
            single_instance=ok_lock,
            keep_awake=awake,
            execute=fake_exec,
            finish_fn=fake_finish,
        )
        self.assertEqual(code, u.EXIT_PARTIAL)
        self.assertEqual(events, [
            ('lock_acquire', r'Local\test-cli'),
            ('exec', 'training'),
            ('lock_release', r'Local\test-cli'),
            ('finish', 'shutdown', u.EXIT_PARTIAL, 45),
        ])

    def test_default_run_engine_path_wiring(self):
        import tempfile
        from unittest import mock
        from dragon import paths, prefs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            state_dir = root / 'state'
            logs_dir = root / 'logs'
            cfg_dir.mkdir()
            prefs.save(cfg_dir, prefs.Prefs(launcher='C:/fake/launcher.exe', guard=False, dodge=True, monthly=False))

            seen = {}

            class _FakeEngine:
                def __init__(self, box, progress, log):
                    seen['box'] = box
                    seen['progress'] = progress
                    seen['log'] = log

                def run(self, cfg, *, only=(), force=False, start_from=''):
                    seen['cfg'] = cfg
                    seen['only'] = only
                    seen['force'] = force
                    seen['start_from'] = start_from
                    return QueueOutcome(Status.OK, 'ok', {'estate': StepResult(Status.OK, 'ok')})

            def _fake_build(env):
                seen['env'] = env
                return object()

            opt = cli.parse(['-t', '一条龙', '--from', 'estate', '--force'])
            with (
                mock.patch.object(paths, 'CONFIG', cfg_dir),
                mock.patch.object(paths, 'STATE', state_dir),
                mock.patch.object(paths, 'LOGS', logs_dir),
                mock.patch('dragon.toolbox.build', side_effect=_fake_build),
                mock.patch('dragon.engine.Engine', _FakeEngine),
            ):
                outcome = cli._default_run_engine(opt)

            self.assertEqual(outcome.status, Status.OK)
            self.assertEqual(seen['env'].launcher_path, 'C:/fake/launcher.exe')
            self.assertFalse(seen['env'].guard)
            self.assertFalse(seen['env'].monthly_prompt)
            self.assertEqual(seen['start_from'], 'estate')
            self.assertTrue(seen['force'])

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.cli; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


if __name__ == '__main__':
    unittest.main()
