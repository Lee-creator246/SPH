import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = bool(os.environ.get('DRAGON_FAKE'))
# 演示的数据单独放，否则假任务会被记成“今天已完成”，真实运行时就跳过了
HOME = ROOT / 'runtime' / 'demo' if FAKE else ROOT
CONFIG = HOME / 'config'            # 用户设置，AUTO-MAS 可能整目录覆盖，别放进度
PROFILES = CONFIG / 'profiles'      # 多配置方案目录
STATE = HOME / 'state'              # 今天做到哪了
LOGS = HOME / 'logs'                # 给 AUTO-MAS 看的日志
FAIL = ROOT / 'runtime' / 'fail'    # 出错截图
SAMPLES = ROOT.parent / 'samples'   # 游戏截图样本，不进 git


def profiles_dir() -> Path:
    """返回当前生效的 profiles 目录（测试中替换 paths.CONFIG 时自动跟随）。"""
    return Path(CONFIG) / 'profiles'
