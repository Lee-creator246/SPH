"""非阻塞检查 GitHub Releases 更新。不能导入 PySide6。

只读 GitHub Releases API 并比对版本号，绝不自动下载或执行任何外部程序；
有新版本时由用户手动点击在浏览器中打开发布页。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import threading
from typing import Callable
from urllib import error as url_error, request as url_request

from . import version

REPO = 'Lee-creator246/SPH'
API_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
RELEASES_URL = f'https://github.com/{REPO}/releases'
DEFAULT_TIMEOUT = 5.0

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

    @property
    def has_update(self) -> bool:
        return self.status == 'update_available'


def parse_version(text: str) -> tuple[int, ...]:
    """提取语义化版本号的数字部分（如 'v1.2.3-beta.1' -> (1, 2, 3)）；非法返回空元组。"""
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
    return UpdateResult(
        status=status,
        current_version=current_version,
        latest_version=latest,
        notes=notes,
        html_url=html_url,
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
