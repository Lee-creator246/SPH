"""找官方启动器装在哪里，并打开它。只运行官方启动器，不直接运行游戏程序。

查注册表和常见文件夹的办法参考 YXHXianYu/MaaSP 的 agent/pretask_launch.py（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

import itertools
import os
import string
from pathlib import Path
from typing import Iterable, Iterator

FOLDERS = ('SilverPalaceLauncherCN', 'SilverPalaceLauncherGlobal', 'SilverPalaceLauncher', 'Silver Palace')
PARENTS = ('', 'Games', 'Game', 'Program Files', 'Program Files (x86)')
UNINSTALL = r'SOFTWARE\{}Microsoft\Windows\CurrentVersion\Uninstall'


def launcher_in(folder: Path) -> Path | None:
    """这个文件夹是不是启动器的安装位置。里面要同时有入口程序和某个版本的启动器本体。"""
    entry = folder / 'Launcher.exe'
    try:
        if entry.is_file() and any(folder.glob('*/SilverPalaceLauncher*.exe')):
            return entry
        return next(iter(sorted(folder.glob('SilverPalaceLauncher*.exe'))), None)
    except OSError:                     # 没插的盘、没权限看的文件夹
        return None


def _registered() -> Iterator[Path]:
    """系统「卸载程序」列表里登记的位置。"""
    try:
        import winreg
    except ImportError:
        return
    for root, middle in ((winreg.HKEY_LOCAL_MACHINE, ''), (winreg.HKEY_LOCAL_MACHINE, 'WOW6432Node\\'),
                         (winreg.HKEY_CURRENT_USER, '')):
        try:
            table = winreg.OpenKey(root, UNINSTALL.format(middle))
        except OSError:
            continue
        with table:
            for i in range(winreg.QueryInfoKey(table)[0]):
                values = {}
                try:
                    with winreg.OpenKey(table, winreg.EnumKey(table, i)) as item:
                        for name in ('DisplayName', 'InstallLocation', 'DisplayIcon'):
                            try:
                                values[name] = str(winreg.QueryValueEx(item, name)[0])
                            except OSError:
                                pass
                except OSError:
                    continue
                told = ' '.join(values.values()).replace(' ', '').lower()
                if '白银之城' not in told and 'silverpalace' not in told:
                    continue
                if where := values.get('InstallLocation', '').strip(' "'):
                    yield Path(where)
                if icon := values.get('DisplayIcon', '').rsplit(',', 1)[0].strip(' "'):
                    yield Path(icon).parent


def _usual() -> Iterator[Path]:
    for letter in string.ascii_uppercase[2:]:
        drive = Path(f'{letter}:\\')
        if os.path.exists(drive):
            yield from (drive / parent / folder for parent in PARENTS for folder in FOLDERS)


def find(chosen: str = '', places: Iterable[Path] | None = None) -> Path | None:
    """先用用户选过的；它不在了（启动器更新会换位置）就自己找。"""
    if chosen:
        path = Path(chosen)
        name = path.name.lower()
        try:
            if path.is_file() and name.endswith('.exe') and (name == 'launcher.exe' or name.startswith('silverpalacelauncher')):
                return path
        except OSError:
            pass
    for folder in places if places is not None else itertools.chain(_registered(), _usual()):
        for spot in (folder, folder.parent):
            if found := launcher_in(spot):
                return found
    return None


def start(path: Path) -> None:
    """和双击它一样。启动器已经开着时，会把它的窗口叫出来。"""
    os.startfile(path, cwd=str(path.parent))        # type: ignore[attr-defined]  # 只有 Windows 有
