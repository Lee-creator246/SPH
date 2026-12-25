"""一条龙以外的设置：外观、启动器位置、战斗习惯。存在 config/app.json。不能导入 PySide6。"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .store import _atomic_write

THEMES = ('dark', 'light', 'system')
# 换掉旧界面以前的设置文件和里面的叫法，第一次打开时搬过来，免得用户重填
OLD_FILE = 'settings-standard.json'
OLD_KEYS = {'theme': 'theme', 'launcher_path': 'launcher', 'guard': 'guard', 'dodge': 'dodge', 'monthly_prompt': 'monthly'}


@dataclass
class Prefs:
    theme: str = 'dark'
    launcher: str = ''          # 官方启动器的位置，空的就自己找
    monthly: bool = True        # 启动时自动领小月卡
    guard: bool = True          # 战斗里见到「化解」就化解
    dodge: bool = True
    quest_battle: bool = True   # 跟随任务时顺便打
    quest_talk: bool = True     # 跟随任务时顺便推进对话

    def take(self, data) -> None:
        """只收认识的、类型对的。"""
        if not isinstance(data, dict):
            return
        for field in fields(self):
            value = data.get(field.name)
            if type(value) is type(field.default) and (field.name != 'theme' or value in THEMES):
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
