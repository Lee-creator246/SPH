"""运行日志与 AUTO-MAS 对接格式。不能导入 PySide6。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Callable

from .contracts import Event, QueueOutcome, Status

MARK = {
    Status.OK: '[SP_DONE]',
    Status.STOPPED: '[SP_STOP]',
    Status.FAILED: '[SP_FAIL]',
}
_MARK_RE = re.compile(r'\[(SP_(?:DONE|FAIL|STOP))\]')
_NEWLINE_RE = re.compile(r'[\r\n]+')


def _clean(text: object) -> str:
    """去掉换行，并替换掉正文中意外出现的结束标记，避免 AUTO-MAS 误判。"""
    raw = '' if text is None else str(text)
    single_line = _NEWLINE_RE.sub(' ', raw).strip()
    return _MARK_RE.sub(r'(\1)', single_line)


class RunLog:
    """按启动当天本地日期写日志，每行立即落盘；可直接作为 Engine 的 emit 回调。"""

    def __init__(self, folder: Path | str, now: Callable[[], datetime] = datetime.now):
        self.now = now
        self.lock = threading.Lock()
        base = Path(folder)
        base.mkdir(parents=True, exist_ok=True)
        # 文件名在创建时固定下来，跨零点也不换文件（AUTO-MAS 只盯启动当天的文件）
        self.path = base / f'{self.now():%Y-%m-%d}.log'
        self._last_write: datetime | None = None
        self._finished = False
        self._step = ''
        self._beats = 0

    def _append_unlocked(self, lines: list[str], ts: datetime) -> None:
        with self.path.open('a', encoding='utf-8', newline='\n') as f:
            for line in lines:
                f.write(line + '\n')
            f.flush()
        self._last_write = ts

    def _format_line(self, ts: datetime, level: str, step: str, text: str) -> str:
        tag = _clean(step) or '一条龙'
        return f'{ts:%Y-%m-%d %H:%M:%S} | {level} | [{tag}] {text}'

    def __call__(self, event: Event) -> None:
        with self.lock:
            if self._finished:
                return
            if event.kind == 'step_start':
                self._step = event.step
            elif event.kind in ('step_end', 'queue_end'):
                self._step = ''
            level = 'ERROR' if event.result and event.result.status == Status.FAILED else 'INFO'
            raw_text = event.text or (event.result.message if event.result else event.kind)
            ts = self.now()
            self._append_unlocked([self._format_line(ts, level, event.step, _clean(raw_text))], ts)

    def beat(self) -> None:
        """距离上一行满 60 秒时写一行心跳，防止 AUTO-MAS 误判卡死。"""
        with self.lock:
            if self._finished:
                return
            ts = self.now()
            if self._last_write is not None and (ts - self._last_write).total_seconds() < 60:
                return
            self._beats += 1
            # 每条心跳正文不同，确保 AUTO-MAS 的 LogMonitor 会刷新最新时间戳
            line = self._format_line(ts, 'INFO', self._step, f'运行中（心跳 #{self._beats}）')
            self._append_unlocked([line], ts)

    def finish(self, outcome: QueueOutcome) -> None:
        """写汇总、@@LOGBOX@@ 回传和唯一结尾标记；重复调用只写一次。"""
        with self.lock:
            if self._finished:
                return
            self._finished = True
            ts = self.now()
            level = 'ERROR' if outcome.status == Status.FAILED else 'INFO'
            summary = _clean(outcome.message)
            mark = MARK.get(outcome.status, '[SP_FAIL]')
            final_text = f'{mark} {summary}'.rstrip()
            push = '@@LOGBOX@@' + json.dumps(
                {'op': 'push', 'type': 'normal', 'text': summary},
                ensure_ascii=False,
                separators=(',', ':'),
            )
            lines = [
                self._format_line(ts, level, '', summary or '结束'),
                push,
                '@@LOGBOX@@{"op":"flush"}',
                self._format_line(ts, level, '', final_text),
            ]
            self._append_unlocked(lines, ts)
