"""非阻塞检查、下载并应用 GitHub Releases 更新。不能导入 PySide6。

只信任官方仓库 `Lee-creator246/SPH` 的 Release 地址与资源下载链接，
应用更新时严格保留用户数据目录（config / state / logs / runtime / cache）。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Callable
from urllib import error as url_error, request as url_request
import zipfile

from . import paths, version

REPO = 'Lee-creator246/SPH'
API_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
RELEASES_URL = f'https://github.com/{REPO}/releases'
ALLOWED_DOWNLOAD_PREFIXES = (
    f'https://github.com/{REPO}/releases/download/',
    'https://objects.githubusercontent.com/',
)
KEEP_DIRS = ('config', 'state', 'logs', 'runtime', 'cache')
DEFAULT_TIMEOUT = 5.0
DOWNLOAD_TIMEOUT = 30.0
CHUNK_SIZE = 65536

_SEMVER_RE = re.compile(r'^\s*[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$')


@dataclass(frozen=True)
class UpdateResult:
    """一次更新检查的结构化结果。"""

    status: str                  # 'up_to_date' | 'update_available' | 'error'
    current_version: str
    latest_version: str = ''
    notes: str = ''
    html_url: str = RELEASES_URL
    error: str = ''
    asset_name: str = ''
    asset_url: str = ''
    asset_size: int = 0
    patch_name: str = ''
    patch_url: str = ''
    patch_size: int = 0

    @property
    def has_update(self) -> bool:
        return self.status == 'update_available'

    def best_download(self) -> tuple[str, str, int]:
        """优先返回增量 patch 包，其次返回完整安装包；无可用资源时返回 ('', '', 0)。"""
        if self.patch_url:
            return self.patch_name, self.patch_url, self.patch_size
        return self.asset_name, self.asset_url, self.asset_size


def parse_version(text: str) -> tuple[int, ...]:
    """提取版本号的数字部分（如 'v1.2.3-beta.1' -> (1, 2, 3)）；非法返回空元组。"""
    if not isinstance(text, str):
        return ()
    m = _SEMVER_RE.match(text)
    if not m:
        return ()
    return tuple(int(part) for part in m.group(1).split('.'))


def _split_version(text: str) -> tuple[tuple[int, ...], tuple[str, ...]]:
    if not isinstance(text, str):
        return (), ()
    m = _SEMVER_RE.match(text)
    if not m:
        return (), ()
    nums = tuple(int(part) for part in m.group(1).split('.'))
    pre = tuple(m.group(2).split('.')) if m.group(2) else ()
    return nums, pre


def _compare_pre(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    # 正式版（无预发布后缀）高于同主版本号的预发布版
    if not a and not b:
        return 0
    if not a:
        return 1
    if not b:
        return -1
    for left, right in zip(a, b):
        if left == right:
            continue
        if left.isdigit() and right.isdigit():
            return -1 if int(left) < int(right) else 1
        return -1 if left < right else 1
    return 0 if len(a) == len(b) else (-1 if len(a) < len(b) else 1)


def compare_versions(left: str, right: str) -> int:
    """比较两个版本号：left > right 返回 1，相等返回 0，left < right 返回 -1。"""
    l_nums, l_pre = _split_version(left)
    r_nums, r_pre = _split_version(right)
    if not l_nums or not r_nums:
        return 0
    width = max(len(l_nums), len(r_nums))
    l_pad = l_nums + (0,) * (width - len(l_nums))
    r_pad = r_nums + (0,) * (width - len(r_nums))
    if l_pad != r_pad:
        return 1 if l_pad > r_pad else -1
    return _compare_pre(l_pre, r_pre)


def is_newer(latest: str, current: str) -> bool:
    """latest 是否严格新于 current。"""
    return compare_versions(latest, current) > 0


def _safe_release_url(raw_url: object) -> str:
    if isinstance(raw_url, str) and raw_url.startswith(f'https://github.com/{REPO}'):
        return raw_url
    return RELEASES_URL


def _safe_download_url(raw_url: object) -> str:
    if isinstance(raw_url, str) and any(raw_url.startswith(prefix) for prefix in ALLOWED_DOWNLOAD_PREFIXES):
        return raw_url
    return ''


def _select_assets(assets: object) -> dict[str, object]:
    """从 GitHub Release assets 中筛选官方 patch.zip 与完整包。"""
    patch_pick: tuple[str, str, int] | None = None
    full_zip_v: tuple[str, str, int] | None = None
    full_zip: tuple[str, str, int] | None = None
    full_exe: tuple[str, str, int] | None = None

    if isinstance(assets, list):
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            url = _safe_download_url(item.get('browser_download_url'))
            if not name or not url:
                continue
            raw_size = item.get('size', 0)
            size = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0 else 0
            low = name.lower()
            if low.startswith('sph-') and low.endswith('-patch.zip'):
                if patch_pick is None:
                    patch_pick = (name, url, size)
            elif low.startswith('sph-v') and low.endswith('.zip'):
                if full_zip_v is None:
                    full_zip_v = (name, url, size)
            elif low.startswith('sph-') and low.endswith('.zip'):
                if full_zip is None:
                    full_zip = (name, url, size)
            elif low.startswith('sph-') and low.endswith('.exe'):
                if full_exe is None:
                    full_exe = (name, url, size)

    asset_pick = full_zip_v or full_zip or full_exe or ('', '', 0)
    patch = patch_pick or ('', '', 0)
    return {
        'asset_name': asset_pick[0],
        'asset_url': asset_pick[1],
        'asset_size': asset_pick[2],
        'patch_name': patch[0],
        'patch_url': patch[1],
        'patch_size': patch[2],
    }


def check_updates(
    current_version: str = version.VERSION,
    *,
    url: str = API_URL,
    timeout: float = DEFAULT_TIMEOUT,
    opener=None,
) -> UpdateResult:
    """同步请求 GitHub Releases 最新版本；所有网络/限流/格式异常均转为 error 结果。"""
    req = url_request.Request(
        url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': f'SPH/{current_version}',
        },
    )
    open_fn = opener if opener is not None else url_request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
    except url_error.HTTPError as exc:
        if exc.code in (403, 429):
            msg = '检查更新受限（GitHub 请求次数达到上限，请稍后再试）'
        elif exc.code == 404:
            msg = '暂未找到已发布的版本'
        else:
            msg = f'检查更新失败（服务器返回 {exc.code}）'
        return UpdateResult('error', current_version, error=msg)
    except (url_error.URLError, TimeoutError, OSError):
        return UpdateResult('error', current_version, error='无法连接更新服务器，请检查网络后重试')
    except Exception:
        return UpdateResult('error', current_version, error='检查更新失败，请稍后再试')

    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('not a dict')
        tag = str(data.get('tag_name') or '').strip()
        if not parse_version(tag):
            raise ValueError('invalid tag_name')
    except (ValueError, TypeError):
        return UpdateResult('error', current_version, error='更新信息格式异常，请稍后再试')

    latest = tag.lstrip('vV')
    notes = str(data.get('body') or '').strip()
    html_url = _safe_release_url(data.get('html_url'))
    status = 'update_available' if is_newer(latest, current_version) else 'up_to_date'
    picked = _select_assets(data.get('assets'))
    return UpdateResult(
        status=status,
        current_version=current_version,
        latest_version=latest,
        notes=notes,
        html_url=html_url,
        asset_name=str(picked['asset_name']),
        asset_url=str(picked['asset_url']),
        asset_size=int(picked['asset_size']),
        patch_name=str(picked['patch_name']),
        patch_url=str(picked['patch_url']),
        patch_size=int(picked['patch_size']),
    )


def check_updates_async(
    on_done: Callable[[UpdateResult], None],
    *,
    current_version: str = version.VERSION,
    url: str = API_URL,
    timeout: float = DEFAULT_TIMEOUT,
    opener=None,
) -> threading.Thread:
    """在后台守护线程检查更新，完成后调用 on_done(UpdateResult)。"""
    def _worker():
        result = check_updates(current_version, url=url, timeout=timeout, opener=opener)
        try:
            on_done(result)
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name='sph-updater', daemon=True)
    thread.start()
    return thread


def download_update(
    url: str,
    dest_path: Path | str,
    *,
    expected_size: int = 0,
    on_progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = DOWNLOAD_TIMEOUT,
    opener=None,
) -> Path:
    """流式下载官方 Release 资源到临时 .part 文件，校验后再原子重命名为 dest_path。"""
    if not _safe_download_url(url):
        raise ValueError('不允许的更新下载地址')

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + '.part')

    req = url_request.Request(url, headers={'User-Agent': f'SPH/{version.VERSION}'})
    open_fn = opener if opener is not None else url_request.urlopen

    try:
        with open_fn(req, timeout=timeout) as resp:
            total = int(expected_size) if expected_size and expected_size > 0 else 0
            if total <= 0:
                headers = getattr(resp, 'headers', None)
                if headers is not None and hasattr(headers, 'get'):
                    try:
                        cl = int(headers.get('Content-Length') or 0)
                        if cl > 0:
                            total = cl
                    except (TypeError, ValueError):
                        pass

            downloaded = 0
            with part.open('wb') as out:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError('下载已取消')
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if callable(on_progress):
                        on_progress(downloaded, total)

        if dest.suffix.lower() == '.zip' and not zipfile.is_zipfile(part):
            raise ValueError('下载的更新包已损坏，不是有效的压缩包')

        os.replace(part, dest)
        return dest
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _is_app_root(folder: Path) -> bool:
    return (folder / 'dragon').is_dir() and (folder / 'sph').is_dir()


def _is_install_root(folder: Path) -> bool:
    return (folder / 'app').is_dir() and _is_app_root(folder / 'app')


def extract_update(zip_path: Path | str, stage_dir: Path | str) -> Path:
    """安全解压更新 zip（防 Zip-Slip 路径穿越），并自动定位有效根目录。"""
    stage = Path(stage_dir)
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    stage_resolved = stage.resolve()

    with zipfile.ZipFile(zip_path, 'r') as zf:
        for info in zf.infolist():
            member = info.filename
            if not member or member.startswith(('/', '\\')) or ':' in Path(member).parts[0]:
                raise ValueError(f'更新包包含非法路径：{member}')
            target = (stage / member).resolve()
            if target != stage_resolved and stage_resolved not in target.parents:
                raise ValueError(f'更新包包含越界路径：{member}')
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, 'r') as src, target.open('wb') as dst:
                    shutil.copyfileobj(src, dst, CHUNK_SIZE)

    if _is_install_root(stage) or _is_app_root(stage):
        return stage

    subdirs = [p for p in stage.iterdir() if p.is_dir()]
    if len(subdirs) == 1:
        sub = subdirs[0]
        if _is_install_root(sub) or _is_app_root(sub):
            return sub
        if (sub / 'app').is_dir():
            return sub

    if (stage / 'app').is_dir():
        return stage
    return stage


def detect_install_dir(root: Path | None = None) -> tuple[Path, Path | None]:
    """检测当前是否为打包版（含 SPH.exe）；返回 (安装目录, SPH.exe 路径或 None)。"""
    base = Path(root) if root is not None else Path(paths.ROOT)
    if (base / 'SPH.exe').is_file():
        return base, base / 'SPH.exe'
    if (base.parent / 'SPH.exe').is_file():
        return base.parent, base.parent / 'SPH.exe'
    return base, None


def build_updater_script(
    stage_root: Path | str,
    install_dir: Path | str,
    pid: int,
    relaunch_exe: Path | str | None = None,
) -> str:
    """生成 Windows .bat 更新脚本：等待旧进程退出，覆盖代码但保留用户数据，清理后重启。"""
    stage = Path(stage_root)
    inst = Path(install_dir)
    src_app = (stage / 'app') if (stage / 'app').is_dir() else stage
    dst_app = (inst / 'app') if ((inst / 'app').is_dir() or relaunch_exe is not None) else inst
    exclude_dirs = ' '.join(KEEP_DIRS)
    stage_exe = stage / 'SPH.exe'

    lines = [
        '@echo off',
        'chcp 65001 >nul',
        'setlocal',
        f'set "TARGET_PID={int(pid)}"',
        'set /a RETRIES=30',
        ':wait_loop',
        'tasklist /FI "PID eq %TARGET_PID%" 2>nul | find /I "%TARGET_PID%" >nul',
        'if %ERRORLEVEL%==0 (',
        '    if %RETRIES% LEQ 0 goto apply_update',
        '    set /a RETRIES-=1',
        '    timeout /t 1 /nobreak >nul',
        '    goto wait_loop',
        ')',
        ':apply_update',
        f'robocopy "{src_app}" "{dst_app}" /E /R:3 /W:1 /XD {exclude_dirs} >nul',
    ]
    if stage_exe.is_file():
        lines.append(f'copy /Y "{stage_exe}" "{inst / "SPH.exe"}" >nul')
    lines.append(f'rmdir /S /Q "{stage}" 2>nul')
    if relaunch_exe is not None:
        lines.append(f'start "" "{Path(relaunch_exe)}"')
    lines.append('exit /b 0')
    return '\r\n'.join(lines) + '\r\n'


def launch_updater(
    zip_path: Path | str,
    *,
    install_dir: Path | str | None = None,
    pid: int | None = None,
    relaunch: bool = True,
    dry_run: bool = False,
) -> Path:
    """解压更新包并写出 runtime/apply_update.bat；dry_run=False 时脱离控制台异步启动。"""
    if install_dir is None:
        inst, detected_exe = detect_install_dir()
    else:
        inst = Path(install_dir)
        detected_exe = (inst / 'SPH.exe') if (inst / 'SPH.exe').is_file() else None

    runtime_dir = inst / 'runtime'
    stage_base = runtime_dir / 'update_stage'
    stage_root = extract_update(zip_path, stage_base)

    relaunch_exe = detected_exe if (relaunch and detected_exe is not None) else None
    script_text = build_updater_script(
        stage_root,
        inst,
        os.getpid() if pid is None else int(pid),
        relaunch_exe=relaunch_exe,
    )
    runtime_dir.mkdir(parents=True, exist_ok=True)
    script_path = runtime_dir / 'apply_update.bat'
    script_path.write_text(script_text, encoding='utf-8', newline='')

    if not dry_run:
        flags = 0
        if sys.platform == 'win32':
            flags = (
                getattr(subprocess, 'DETACHED_PROCESS', 0x00000008)
                | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200)
                | getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
            )
        subprocess.Popen(
            ['cmd', '/c', str(script_path)],
            creationflags=flags,
            close_fds=True,
        )
    return script_path
