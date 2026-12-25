"""日志格式、心跳、清理与 AUTO-MAS 规则兼容性测试。不碰游戏，不依赖界面。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dragon.contracts import Event, QueueOutcome, Status, StepResult
from dragon.runlog import RunLog


class FakeClock:
    def __init__(self, start: datetime):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


def parse_like_automas(log_path: Path, start_time: datetime):
    """按 AUTO-MAS 的 AutoProxy.py + LogMonitor + log_protocol 规则读日志。"""
    lines = log_path.read_text(encoding='utf-8').splitlines(keepends=True)
    started = False
    collected: list[str] = []
    latest_time = start_time
    last_log = ''
    pushed: list[tuple[str, str]] = []
    flushed = False

    for line in lines:
        if not started:
            try:
                ts = datetime.strptime(line[0:19], '%Y-%m-%d %H:%M:%S')
            except ValueError:
                continue
            if ts > start_time:
                started = True
            else:
                continue
        collected.append(line)
        # 复刻 LogMonitor.update_latest_timestamp：去掉前 19 字符后，文本不同才更新 latest_time
        try:
            ts = datetime.strptime(line[0:19], '%Y-%m-%d %H:%M:%S')
            body = line[19:]
            if body != last_log:
                latest_time = ts
                last_log = body
        except ValueError:
            pass

        if line.startswith('@@LOGBOX@@'):
            payload = json.loads(line[len('@@LOGBOX@@'):])
            if payload.get('op') == 'push':
                pushed.append((payload.get('type', ''), str(payload.get('text', ''))))
            elif payload.get('op') == 'flush':
                flushed = True

    full = ''.join(collected)
    if '[SP_DONE]' in full:
        verdict = 'success'
    elif '[SP_FAIL]' in full:
        verdict = 'fail:[SP_FAIL]'
    elif '[SP_STOP]' in full:
        verdict = 'fail:[SP_STOP]'
    else:
        verdict = 'running'

    return {
        'verdict': verdict,
        'lines': collected,
        'latest_time': latest_time,
        'pushed': pushed,
        'flushed': flushed,
    }


class RunLogTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def test_cross_midnight_keeps_initial_filename(self):
        clock = FakeClock(datetime(2026, 12, 17, 23, 59, 30))
        log = RunLog(self.folder, now=clock)
        self.assertEqual(log.path.name, '2026-12-17.log')

        log(Event('queue_start', text='开始'))
        clock.advance(minutes=2)  # 跨过零点进入 2026-12-18 00:01:30
        log(Event('note', 'training', '零点后继续'))
        log.finish(QueueOutcome(Status.OK, '全部完成'))

        self.assertEqual([p.name for p in self.folder.glob('*.log')], ['2026-12-17.log'])
        lines = log.path.read_text(encoding='utf-8').splitlines()
        self.assertTrue(lines[0].startswith('2026-12-17 23:59:30 |'))
        self.assertTrue(lines[1].startswith('2026-12-18 00:01:30 |'))
        self.assertTrue(lines[-1].startswith('2026-12-18 00:01:30 |'))
        self.assertIn('[SP_DONE]', lines[-1])

    def test_finish_writes_summary_logbox_and_single_final_marker_once(self):
        clock = FakeClock(datetime(2026, 12, 17, 8, 30, 5))
        log = RunLog(self.folder, now=clock)
        log(Event('note', 'training', '刷副本中'))
        clock.advance(seconds=10)
        outcome = QueueOutcome(Status.OK, '刷副本：完成；房产派遣：完成')
        log.finish(outcome)
        # 重复调用 finish、以及 finish 之后的 beat 和 event 都不能再写任何内容
        clock.advance(minutes=5)
        log.finish(QueueOutcome(Status.FAILED, '不应重复写入'))
        log.beat()
        log(Event('note', 'training', '结束后不应再写'))

        lines = log.path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[1].startswith('2026-12-17 08:30:15 | INFO | [一条龙] 刷副本：完成；房产派遣：完成'))
        self.assertTrue(lines[2].startswith('@@LOGBOX@@'))
        self.assertEqual(json.loads(lines[2][10:]), {'op': 'push', 'type': 'normal', 'text': '刷副本：完成；房产派遣：完成'})
        self.assertEqual(lines[3], '@@LOGBOX@@{"op":"flush"}')
        self.assertIn('[SP_DONE]', lines[4])
        # 标记只出现一次，且只在最后一行
        joined = '\n'.join(lines)
        self.assertEqual(joined.count('[SP_DONE]'), 1)
        self.assertEqual(joined.count('[SP_FAIL]'), 0)
        self.assertEqual(joined.count('[SP_STOP]'), 0)

    def test_markers_and_newlines_in_text_are_sanitized(self):
        clock = FakeClock(datetime(2026, 12, 17, 9, 0, 0))
        log = RunLog(self.folder, now=clock)
        log(Event('note', 'training', '第一行\n第二行 包含 [SP_DONE] 和 [SP_FAIL] 和 [SP_STOP]\r\n第三行'))
        log(Event('step_end', 'training', '失败含 [SP_DONE]', result=StepResult(Status.FAILED, '失败含 [SP_DONE]')))
        clock.advance(seconds=5)
        log.finish(QueueOutcome(Status.FAILED, '刷副本：失败\n误含 [SP_DONE]'))

        lines = log.path.read_text(encoding='utf-8').splitlines()
        # 除了两行 @@LOGBOX@@，每一行前 19 字符都必须是合法时间
        for line in lines:
            if line.startswith('@@LOGBOX@@'):
                json.loads(line[10:])
            else:
                datetime.strptime(line[:19], '%Y-%m-%d %H:%M:%S')
        # 前面任何行都不能出现真实标记
        for line in lines[:-1]:
            for mark in ('[SP_DONE]', '[SP_FAIL]', '[SP_STOP]'):
                self.assertNotIn(mark, line)
        # 最后一行只有 [SP_FAIL]，没有 [SP_DONE]
        self.assertIn('[SP_FAIL]', lines[-1])
        self.assertNotIn('[SP_DONE]', lines[-1])
        self.assertEqual('\n'.join(lines).count('[SP_FAIL]'), 1)

    def test_beat_respects_60_second_interval_and_produces_unique_lines(self):
        clock = FakeClock(datetime(2026, 12, 17, 10, 0, 0))
        log = RunLog(self.folder, now=clock)
        log(Event('step_start', 'training', '刷副本', 1, 2))
        self.assertEqual(len(log.path.read_text(encoding='utf-8').splitlines()), 1)

        # 不到 60 秒不写
        clock.advance(seconds=30)
        log.beat()
        clock.advance(seconds=29)
        log.beat()
        self.assertEqual(len(log.path.read_text(encoding='utf-8').splitlines()), 1)

        # 满 60 秒写第 1 次心跳
        clock.advance(seconds=1)
        log.beat()
        # 不满 60 秒不写
        clock.advance(seconds=59)
        log.beat()
        # 再满 60 秒写第 2 次心跳
        clock.advance(seconds=1)
        log.beat()

        lines = log.path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), 3)
        # 两条心跳去掉时间前缀后的内容必须不同，否则 AUTO-MAS 不会刷新 latest_time
        self.assertNotEqual(lines[1][19:], lines[2][19:])

    def test_automas_parser_handles_success_failure_stop_and_heartbeats(self):
        # 1. 成功 + 长时间静默靠心跳保活（超过 AUTO-MAS 默认 10 分钟限制仍不卡死）
        start = datetime(2026, 12, 17, 11, 0, 0)
        clock = FakeClock(start)
        log = RunLog(self.folder / 'ok', now=clock)
        clock.advance(seconds=1)
        log(Event('queue_start', text='共 2 项'))
        log(Event('step_start', 'training', '刷副本', 1, 2))
        for _ in range(15):
            clock.advance(seconds=60)
            log.beat()
        clock.advance(seconds=5)
        log(Event('step_end', 'training', '完成（含干扰词 [SP_FAIL]）', result=StepResult(Status.OK, '完成')))
        clock.advance(seconds=1)
        log.finish(QueueOutcome(Status.OK, '刷副本：完成'))

        parsed_ok = parse_like_automas(log.path, start)
        self.assertEqual(parsed_ok['verdict'], 'success')
        self.assertTrue(parsed_ok['flushed'])
        self.assertEqual(parsed_ok['pushed'], [('normal', '刷副本：完成')])
        # 15 分钟心跳期间 latest_time 持续推进，最后一次和当前时间差 < 10 分钟
        self.assertLess((clock.current - parsed_ok['latest_time']).total_seconds(), 600)

        # 2. 失败（即使文本里混入 [SP_DONE] 也要判成失败）
        clock2 = FakeClock(start)
        log2 = RunLog(self.folder / 'fail', now=clock2)
        clock2.advance(seconds=2)
        log2(Event('note', 'training', '文本里有 [SP_DONE]'))
        clock2.advance(seconds=2)
        log2.finish(QueueOutcome(Status.FAILED, '刷副本：失败 [SP_DONE]'))
        parsed_fail = parse_like_automas(log2.path, start)
        self.assertEqual(parsed_fail['verdict'], 'fail:[SP_FAIL]')
        self.assertTrue(parsed_fail['flushed'])

        # 3. 停止 -> [SP_STOP]
        clock3 = FakeClock(start)
        log3 = RunLog(self.folder / 'stop', now=clock3)
        clock3.advance(seconds=2)
        log3.finish(QueueOutcome(Status.STOPPED, '用户已停止'))
        parsed_stop = parse_like_automas(log3.path, start)
        self.assertEqual(parsed_stop['verdict'], 'fail:[SP_STOP]')
        self.assertTrue(parsed_stop['flushed'])

    def test_no_pyside6_imported(self):
        code = 'import sys, dragon.runlog; assert not any(k.startswith("PySide6") for k in sys.modules)'
        subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                       cwd=Path(__file__).parent, check=True)


if __name__ == '__main__':
    unittest.main()
