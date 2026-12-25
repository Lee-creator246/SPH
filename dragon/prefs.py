"""一条龙以外的设置：外观、启动器位置、战斗习惯。存在 config/app.json。不能导入 PySide6。"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .i18n import DEFAULT_LANG, SUPPORTED_LANGS
from .store import _atomic_write

THEMES = ('dark', 'light', 'system')
LANGUAGES = SUPPORTED_LANGS
AFTER_RUN = ('none', 'close_game', 'exit', 'shutdown', 'sleep', 'hibernate')
ON_FAIL = ('stop', 'skip', 'continue')
# 换掉旧界面以前的设置文件和里面的叫法，第一次打开时搬过来，免得用户重填
OLD_FILE = 'settings-standard.json'
OLD_KEYS = {'theme': 'theme', 'launcher_path': 'launcher', 'guard': 'guard', 'dodge': 'dodge', 'monthly_prompt': 'monthly'}

_VALID_CHOICES = {'theme': THEMES, 'language': LANGUAGES, 'after_run': AFTER_RUN, 'on_fail': ON_FAIL}


@dataclass
class Prefs:
    theme: str = 'dark'
    language: str = DEFAULT_LANG  # 界面语言：zh_CN / en_US
    launcher: str = ''          # 官方启动器的位置，空的就自己找
    monthly: bool = True        # 启动时自动领小月卡
    guard: bool = True          # 战斗里见到「化解」就化解
    dodge: bool = True
    quest_battle: bool = True   # 跟随任务时顺便打
    quest_talk: bool = True     # 跟随任务时顺便推进对话
    active_profile: str = '默认'  # 当前选中的配置方案名
    after_run: str = 'none'     # 做完后动作：无/关游戏/退出脚本/倒计时关机/休眠/睡眠
    on_fail: str = 'continue'   # 单步失败策略：停整条/跳过/继续
    debug_overlay: bool = False  # 调试识别框悬浮层开关（F12 也可切换）

    def take(self, data) -> None:
        """只收认识的、类型对的。"""
        if not isinstance(data, dict):
            return
        for field in fields(self):
            value = data.get(field.name)
            allowed = _VALID_CHOICES.get(field.name)
            if type(value) is type(field.default) and (allowed is None or value in allowed):
                setattr(self, field.name, value)


def load(folder: Path) -> Prefs:
    prefs = Prefs()
    for path, names in ((Path(folder) / 'app.json', None), (Path(folder).parent / OLD_FILE, OLD_KEYS)):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if names and isinstance(data, dict):
            data = {new: data[old] for old, new in names.items() if old in data}
        prefs.take(data)
        break
    return prefs


def save(folder: Path, prefs: Prefs) -> None:
    try:
        _atomic_write(Path(folder) / 'app.json', json.dumps(asdict(prefs), ensure_ascii=False, indent=2))
    except OSError as error:
        logging.getLogger('dragon.prefs').warning('设置没有存成：%s', error)
