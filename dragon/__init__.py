"""一条龙：按顺序运行多个步骤。"""


def unattended(argv):
    from .cli import parse
    return parse(argv[1:]).run


def boot(panel, argv):
    """带 -t 启动时自动开始一条龙（AUTO-MAS 用）。返回是不是无人值守。"""
    from .cli import parse
    options = parse(argv[1:])
    if options.run:
        panel.dragon.autostart(options)
    return options.run


def refuse(reason):
    from .contracts import QueueOutcome, Status
    from .runlog import RunLog
    from .paths import LOGS
    outcome = QueueOutcome(Status.FAILED, reason)
    RunLog(LOGS).finish(outcome)
    return outcome.exit_code
