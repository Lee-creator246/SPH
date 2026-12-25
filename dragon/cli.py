"""命令行参数解析。不能导入 PySide6。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

KNOWN_TASKS = ('一条龙', 'dragon', '1')
# controller 占位版还不认识 Options.error；塞进 only 后，engine 会立刻判失败并写出具体原因，不会跑完整条队列
UNKNOWN_TASK_PREFIX = '__unknown_task__:'
_KNOWN_FLAGS = frozenset({'-t', '--task', '-e', '--exit', '--close-game', '--no-close-game', '--force', '--only'})


@dataclass(frozen=True)
class Options:
    run: bool = False
    exit_after: bool = False
    close_game: bool | None = None
    force: bool = False
    only: tuple[str, ...] = ()
    error: str = ''


def _is_flag(token: str) -> bool:
    if token in _KNOWN_FLAGS:
        return True
    return token.startswith(('-t=', '--task=', '--only='))


def _split_only(raw: str) -> tuple[str, ...]:
    items = [part.strip() for part in raw.split(',') if part.strip()]
    return tuple(dict.fromkeys(items))


def parse(argv: Iterable[str]) -> Options:
    tokens = [str(x) for x in argv]
    task: str | None = None
    exit_after = False
    close_game: bool | None = None
    force = False
    only_raw = ''

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ('-t', '--task'):
            if i + 1 < len(tokens) and not _is_flag(tokens[i + 1]):
                task = tokens[i + 1]
                i += 2
            else:
                task = ''
                i += 1
        elif tok.startswith('-t='):
            task = tok[3:]
            i += 1
        elif tok.startswith('--task='):
            task = tok[7:]
            i += 1
        elif tok in ('-e', '--exit'):
            exit_after = True
            i += 1
        elif tok == '--close-game':
            close_game = True
            i += 1
        elif tok == '--no-close-game':
            close_game = False
            i += 1
        elif tok == '--force':
            force = True
            i += 1
        elif tok == '--only':
            if i + 1 < len(tokens) and not _is_flag(tokens[i + 1]):
                only_raw = tokens[i + 1]
                i += 2
            else:
                only_raw = ''
                i += 1
        elif tok.startswith('--only='):
            only_raw = tok[7:]
            i += 1
        else:
            # 不认识的参数直接忽略，避免 AUTO-MAS 多传的参数让程序起不来
            i += 1

    only = _split_only(only_raw)
    if task is None:
        return Options(False, exit_after, close_game, force, only, '')

    cleaned = task.strip()
    if cleaned.lower() in KNOWN_TASKS:
        return Options(True, exit_after, close_game, force, only, '')

    # -t 后面是不认识或空的名字时，仍按无人值守处理并失败退出，防止 AUTO-MAS 一直等
    error = f'不认识的任务：{cleaned}' if cleaned else '缺少任务名'
    return Options(True, exit_after, close_game, force, (UNKNOWN_TASK_PREFIX + error,), error)
