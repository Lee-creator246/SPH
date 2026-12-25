"""命令行参数解析测试。不碰游戏，不依赖界面。"""
import shlex
import subprocess
import sys
from pathlib import Path
import unittest

from dragon import cli


class CliParse(unittest.TestCase):
    def test_empty_args(self):
        opt = cli.parse([])
        self.assertFalse(opt.run)
        self.assertFalse(opt.exit_after)
        self.assertIsNone(opt.close_game)
        self.assertFalse(opt.force)
        self.assertEqual(opt.only, ())
        self.assertEqual(opt.error, '')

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

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.cli; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


if __name__ == '__main__':
    unittest.main()
