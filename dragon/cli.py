"""命令行参数解析与无界面运行入口。不能导入 PySide6。"""
from __future__ import annotations

import inspect
import sys
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable

from .unattended import (
    AFTER_RUN_ACTIONS,
    AlreadyRunning,
    EXIT_ALREADY_RUNNING,
    EXIT_BAD_ARGS,
    EXIT_OK,
    KeepAwake,
    SingleInstance,
    cancel_shutdown as _cancel_shutdown,
    classify_exit_code,
    normalize_after_run,
    plan_from,
    run_finish_action,
)

KNOWN_TASKS = ('一条龙', 'dragon', '1')
# controller 占位版还不认识 Options.error；塞进 only 后，engine 会立刻判失败并写出具体原因，不会跑完整条队列
UNKNOWN_TASK_PREFIX = '__unknown_task__:'
_KNOWN_FLAGS = frozenset({
    '-t', '--task',
    '-e', '--exit',
    '--close-game', '--no-close-game',
    '--force',
    '--only',
    '--from',
    '--after-run',
    '--cancel-shutdown',
    '--shutdown-seconds',
})


@dataclass(frozen=True)
class Options:
    run: bool = False
    exit_after: bool = False
    close_game: bool | None = None
    force: bool = False
    only: tuple[str, ...] = ()
    error: str = ''
    start_from: str = ''
    after_run: str = ''
    cancel_shutdown: bool = False
    shutdown_seconds: int = 60


def _is_flag(token: str) -> bool:
    if token in _KNOWN_FLAGS:
        return True
    return token.startswith((
        '-t=', '--task=', '--only=', '--from=', '--after-run=', '--shutdown-seconds=',
    ))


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
    start_from = ''
    after_run = ''
    cancel_shutdown = False
    shutdown_seconds = 60
    errors: list[str] = []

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
        elif tok == '--from':
            if i + 1 < len(tokens) and not _is_flag(tokens[i + 1]):
                start_from = tokens[i + 1].strip()
                i += 2
            else:
                errors.append('缺少 --from 起始步骤名')
                i += 1
        elif tok.startswith('--from='):
            start_from = tok[7:].strip()
            if not start_from:
                errors.append('缺少 --from 起始步骤名')
            i += 1
        elif tok == '--after-run':
            if i + 1 < len(tokens) and not _is_flag(tokens[i + 1]):
                raw_after = tokens[i + 1].strip()
                i += 2
            else:
                raw_after = ''
                i += 1
            if not raw_after:
                errors.append(f'缺少 --after-run 动作（可选：{", ".join(AFTER_RUN_ACTIONS)}）')
            else:
                try:
                    after_run = normalize_after_run(raw_after)
                except ValueError as exc:
                    errors.append(str(exc))
        elif tok.startswith('--after-run='):
            raw_after = tok[12:].strip()
            if not raw_after:
                errors.append(f'缺少 --after-run 动作（可选：{", ".join(AFTER_RUN_ACTIONS)}）')
            else:
                try:
                    after_run = normalize_after_run(raw_after)
                except ValueError as exc:
                    errors.append(str(exc))
            i += 1
        elif tok == '--cancel-shutdown':
            cancel_shutdown = True
            i += 1
        elif tok == '--shutdown-seconds':
            if i + 1 < len(tokens) and not _is_flag(tokens[i + 1]):
                raw_sec = tokens[i + 1].strip()
                i += 2
            else:
                raw_sec = ''
                i += 1
            try:
                val = int(raw_sec)
                if val < 0:
                    raise ValueError
                shutdown_seconds = val
            except ValueError:
                errors.append(f'无效的 --shutdown-seconds：{raw_sec!r}')
        elif tok.startswith('--shutdown-seconds='):
            raw_sec = tok[19:].strip()
            try:
                val = int(raw_sec)
                if val < 0:
                    raise ValueError
                shutdown_seconds = val
            except ValueError:
                errors.append(f'无效的 --shutdown-seconds：{raw_sec!r}')
            i += 1
        else:
            # 不认识的参数直接忽略，避免 AUTO-MAS 多传的参数让程序起不来
            i += 1

    only = _split_only(only_raw)

    if task is not None:
        cleaned = task.strip()
        if cleaned.lower() not in KNOWN_TASKS:
            errors.insert(0, f'不认识的任务：{cleaned}' if cleaned else '缺少任务名')

    error = '；'.join(errors)

    if task is None:
        return Options(
            False,
            exit_after,
            close_game,
            force,
            only,
            error,
            start_from=start_from,
            after_run=after_run,
            cancel_shutdown=cancel_shutdown,
            shutdown_seconds=shutdown_seconds,
        )

    if error:
        return Options(
            True,
            exit_after,
            close_game,
            force,
            (UNKNOWN_TASK_PREFIX + error,),
            error,
            start_from=start_from,
            after_run=after_run,
            cancel_shutdown=cancel_shutdown,
            shutdown_seconds=shutdown_seconds,
        )

    return Options(
        True,
        exit_after,
        close_game,
        force,
        only,
        '',
        start_from=start_from,
        after_run=after_run,
        cancel_shutdown=cancel_shutdown,
        shutdown_seconds=shutdown_seconds,
    )


def engine_run_kwargs(options: Options, run_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    """构造传给 Engine.run(...) 的关键字参数，兼容是否支持 start_from 的引擎签名。"""
    kwargs: dict[str, Any] = {
        'only': options.only,
        'force': options.force,
    }
    if options.start_from:
        if run_fn is None:
            kwargs['start_from'] = options.start_from
        else:
            try:
                params = inspect.signature(run_fn).parameters
            except (TypeError, ValueError):
                params = {}
            if 'start_from' in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs['start_from'] = options.start_from
    return kwargs


def _prepare_cfg_for_run(cfg: Any, options: Options, engine_run_fn: Callable[..., Any] | None) -> tuple[Any, dict[str, Any]]:
    """按 CLI 参数准备 QueueConfig 与 Engine.run 参数；若引擎未实现 start_from，则用 plan_from 切片。"""
    run_cfg = cfg
    if options.close_game is not None:
        run_cfg = replace(run_cfg, close_game=options.close_game)
    elif options.after_run in ('close_game', 'exit', 'shutdown', 'sleep', 'hibernate'):
        # 交由 CLI 收尾动作统一处理关游戏，避免重复关两次
        run_cfg = replace(run_cfg, close_game=False)

    kwargs = engine_run_kwargs(options, engine_run_fn)
    if options.start_from and 'start_from' not in kwargs:
        sliced = plan_from(run_cfg.items, options.start_from)
        run_cfg = replace(run_cfg, items=sliced)
    return run_cfg, kwargs


def _default_run_engine(options: Options) -> Any:
    from . import engine as engine_mod
    from . import paths, prefs, runlog, store, toolbox
    from .contracts import Env

    cfg = store.load_config(paths.CONFIG)
    p = prefs.load(paths.CONFIG)
    env = Env(
        launcher_path=p.launcher,
        guard=p.guard,
        dodge=p.dodge,
        monthly_prompt=p.monthly,
    )
    box = toolbox.build(env)
    progress = store.Progress(paths.STATE, cfg.reset_hour)
    log = runlog.RunLog(paths.LOGS)
    eng = engine_mod.Engine(box, progress, log)
    run_cfg, kwargs = _prepare_cfg_for_run(cfg, options, eng.run)
    outcome = eng.run(run_cfg, **kwargs)
    try:
        log.finish(outcome)
    except Exception:
        pass
    return outcome


def run_cli(
    argv: Iterable[str] | None = None,
    *,
    single_instance: SingleInstance | None = None,
    keep_awake: KeepAwake | None = None,
    execute: Callable[[Options], Any] | None = None,
    cancel_fn: Callable[[], bool] | None = None,
    finish_fn: Callable[..., Any] | None = None,
) -> int:
    """无界面命令行执行入口，返回统一退出码（EXIT_*）。"""
    args = list(sys.argv[1:] if argv is None else argv)
    options = parse(args)

    if options.cancel_shutdown:
        ok = (cancel_fn or _cancel_shutdown)()
        print('已取消倒计时关机' if ok else '当前没有待取消的关机计划')
        return EXIT_OK

    if options.error:
        print(f'参数错误：{options.error}', file=sys.stderr)
        return EXIT_BAD_ARGS

    if not options.run:
        print('请指定 -t 一条龙 开始运行，或使用 --cancel-shutdown 取消关机', file=sys.stderr)
        return EXIT_BAD_ARGS

    lock = single_instance if single_instance is not None else SingleInstance()
    awake = keep_awake if keep_awake is not None else KeepAwake()

    try:
        with lock:
            with awake:
                try:
                    outcome = (execute or _default_run_engine)(options)
                except ValueError as exc:
                    print(f'参数错误：{exc}', file=sys.stderr)
                    return EXIT_BAD_ARGS
    except AlreadyRunning:
        print('已有一条龙实例正在运行，退出', file=sys.stderr)
        return EXIT_ALREADY_RUNNING

    code = classify_exit_code(outcome)

    if options.after_run:
        do_finish = finish_fn or run_finish_action
        do_finish(
            options.after_run,
            code,
            shutdown_seconds=options.shutdown_seconds,
        )
    return int(code)


def main(argv: Iterable[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == '__main__':
    sys.exit(main())
