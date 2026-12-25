"""出错留证、30 天自动清理与一键诊断包导出。UID、手机号与昵称严格脱敏。"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import platform
import shutil
import threading
import time
from typing import Any, Iterable
import zipfile

import cv2
import numpy as np

from sph import pages

from . import paths, unknown_archive, version
from .unknown_archive import mask_uid, redact_text, write_jpg

FAIL = paths.FAIL
KEEP = 60                       # 目录内最多留几张
MAX_PER_RUN = 3                 # 单次运行最多留几张失败截图
KEEP_DAYS = 30                  # 超过 30 天的留证自动清理
UID = (0, 674, 278, 720)
NAME = (0, 125, 560, 195)       # 主菜单左上角的昵称和称号

_run_lock = threading.Lock()
_active_run_id = 'default'
_run_counts: dict[tuple[str, str], int] = {}
_cleaned_roots: set[str] = set()

_SENSITIVE_KEYS = {'uid', 'phone', 'mobile', 'account', 'nickname', 'email', 'password', 'token', 'cookie', 'secret'}
_SAFE_PREF_KEYS = ('theme', 'monthly', 'guard', 'dodge', 'quest_battle', 'quest_talk')


def begin_run(run_id: str | None = None) -> str:
    """开始一次新的运行计数，重置本次运行的 3 张失败截图额度。"""
    global _active_run_id
    with _run_lock:
        _active_run_id = run_id or f'run-{time.monotonic_ns()}'
        _run_counts.pop((str(Path(FAIL)), _active_run_id), None)
        return _active_run_id


def reset_run(run_id: str | None = None) -> None:
    """重置指定或当前运行的失败截图计数。"""
    with _run_lock:
        target = run_id if run_id is not None else _active_run_id
        _run_counts.pop((str(Path(FAIL)), target), None)


def cleanup_old(
    days: int = KEEP_DAYS,
    roots: Iterable[Path | str] | None = None,
    *,
    now: float | None = None,
) -> int:
    """清理早于 days 天的过期留证文件及 YYYYMMDD 日期目录，返回删除条目数。"""
    now_ts = time.time() if now is None else float(now)
    cutoff_ts = now_ts - days * 86400
    cutoff_day = (datetime.fromtimestamp(now_ts) - timedelta(days=days)).strftime('%Y%m%d')
    targets = tuple(Path(r) for r in (roots if roots is not None else (FAIL, unknown_archive.UNKNOWN)))
    removed = 0
    for root in targets:
        if not root.is_dir():
            continue
        for entry in list(root.iterdir()):
            try:
                if entry.is_dir():
                    if len(entry.name) == 8 and entry.name.isdigit() and entry.name < cutoff_day:
                        shutil.rmtree(entry, ignore_errors=True)
                        removed += 1
                        continue
                    for child in list(entry.rglob('*')):
                        if child.is_file() and child.stat().st_mtime < cutoff_ts:
                            child.unlink(missing_ok=True)
                            removed += 1
                    try:
                        if not any(entry.iterdir()):
                            entry.rmdir()
                    except OSError:
                        pass
                elif entry.is_file() and entry.stat().st_mtime < cutoff_ts:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return removed


def _maybe_cleanup(fail_dir: Path) -> None:
    key = str(fail_dir)
    if key in _cleaned_roots:
        return
    _cleaned_roots.add(key)
    try:
        cleanup_old(KEEP_DAYS, roots=(fail_dir,))
    except Exception:
        pass


def keep(page, tag: str, *, run_id: str | None = None) -> Path | None:
    """page 是最后看到的画面。留图失败不能影响任务，所以这里不抛异常。"""
    try:
        fail_dir = Path(FAIL)
        with _run_lock:
            rid = run_id if run_id is not None else _active_run_id
            run_key = (str(fail_dir), rid)
            if _run_counts.get(run_key, 0) >= MAX_PER_RUN:
                return None

        kind = pages.recognize(page)
        if kind == 'login':             # 登录页带手机号/账号，不留截图
            return None

        extra: list[tuple[int, int, int, int]] = [UID]
        if kind in ('menu', ''):
            extra.append(NAME)
        # 别人发来的邀请里有昵称，整张中间都涂掉
        if pages.matches(pages.BY_ID['invite'], page):
            extra.append(pages.CENTER)

        image = mask_uid(page.image, extra_rects=extra)
        fail_dir.mkdir(parents=True, exist_ok=True)
        _maybe_cleanup(fail_dir)

        keep_limit = max(1, int(KEEP))
        existing = sorted(fail_dir.glob('*.jpg'), key=lambda p: (p.stat().st_mtime, p.name))
        if len(existing) >= keep_limit:
            for old in existing[:len(existing) - keep_limit + 1]:
                old.unlink(missing_ok=True)

        stamp = time.strftime('%Y%m%d-%H%M%S')
        safe_tag = ''.join(c if c.isalnum() or c in '-_' else '_' for c in str(tag)) or 'fail'
        path = fail_dir / f'{stamp}-{safe_tag}.jpg'
        seq = 1
        while path.exists():
            path = fail_dir / f'{stamp}-{seq}-{safe_tag}.jpg'
            seq += 1

        if write_jpg(path, image, quality=90):
            with _run_lock:
                _run_counts[run_key] = _run_counts.get(run_key, 0) + 1
            return path
    except Exception:
        pass
    return None


def _sanitize_mapping(data: Any) -> Any:
    if isinstance(data, dict):
        clean: dict[str, Any] = {}
        for k, v in data.items():
            key = str(k)
            if key.lower() in _SENSITIVE_KEYS:
                continue
            clean[key] = _sanitize_mapping(v)
        return clean
    if isinstance(data, list):
        return [_sanitize_mapping(x) for x in data]
    if isinstance(data, str):
        return redact_text(data)
    return data


def _sanitized_settings(config_dir: Path) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    app_path = config_dir / 'app.json'
    if app_path.is_file():
        try:
            from . import prefs
            loaded = prefs.load(config_dir)
            snapshot['app'] = {k: getattr(loaded, k) for k in _SAFE_PREF_KEYS}
            snapshot['app']['launcher_configured'] = bool(loaded.launcher)
        except Exception:
            snapshot['app'] = {}

    dragon_path = config_dir / 'dragon.json'
    if dragon_path.is_file():
        try:
            raw = json.loads(dragon_path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                snapshot['dragon'] = _sanitize_mapping(raw)
        except Exception:
            snapshot['dragon'] = {}
    return snapshot


def _mask_image_bytes(src: Path) -> bytes | None:
    try:
        arr = np.fromfile(str(src), dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            return None
        masked = mask_uid(img)
        ok, buf = cv2.imencode('.jpg', masked, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return buf.tobytes() if ok else None
    except Exception:
        return None


def export_diagnostic_zip(
    out_path: Path | str | None = None,
    *,
    days: int = 3,
    max_fail_shots: int = 3,
    max_unknown: int = 20,
    logs_dir: Path | None = None,
    fail_dir: Path | None = None,
    unknown_dir: Path | None = None,
    config_dir: Path | None = None,
) -> Path:
    """一键打包脱敏诊断 zip（近期日志、最近 3 张打码失败图、未知页面记录、脱敏设置快照）。"""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    if out_path is None:
        target = paths.HOME / 'runtime' / 'diagnostics' / f'sph-diag-{stamp}.zip'
    else:
        p = Path(out_path)
        target = (p / f'sph-diag-{stamp}.zip') if p.is_dir() else p
    target.parent.mkdir(parents=True, exist_ok=True)

    src_logs = Path(logs_dir) if logs_dir is not None else paths.LOGS
    src_fail = Path(fail_dir) if fail_dir is not None else Path(FAIL)
    src_unknown = Path(unknown_dir) if unknown_dir is not None else Path(unknown_archive.UNKNOWN)
    src_config = Path(config_dir) if config_dir is not None else paths.CONFIG

    cutoff_ts = time.time() - max(1, int(days)) * 86400

    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as zf:
        # 1. 近期日志（UID / 手机号 / 用户名脱敏）
        if src_logs.is_dir():
            candidates = sorted(
                (p for p in src_logs.iterdir() if p.is_file() and p.suffix.lower() in ('.log', '.txt')),
                key=lambda p: (p.stat().st_mtime, p.name),
            )
            recent_logs = [p for p in candidates if p.stat().st_mtime >= cutoff_ts] or candidates[-3:]
            for log_file in recent_logs:
                try:
                    raw = log_file.read_text(encoding='utf-8', errors='replace')
                    zf.writestr(f'logs/{log_file.name}', redact_text(raw))
                except OSError:
                    continue

        # 2. 最近 max_fail_shots 张失败截图（二次确认 UID 打码）
        if src_fail.is_dir() and max_fail_shots > 0:
            shots = sorted(
                (p for p in src_fail.iterdir() if p.is_file() and p.suffix.lower() in ('.jpg', '.jpeg', '.png')),
                key=lambda p: (p.stat().st_mtime, p.name),
            )[-max_fail_shots:]
            for shot in shots:
                data = _mask_image_bytes(shot)
                if data is not None:
                    arc_name = shot.with_suffix('.jpg').name
                    zf.writestr(f'failures/{arc_name}', data)

        # 3. 近期未知页面 JSON 与打码 JPG
        if src_unknown.is_dir() and max_unknown > 0:
            metas = sorted(
                src_unknown.rglob('*.json'),
                key=lambda p: (p.stat().st_mtime, p.name),
            )[-max_unknown:]
            for meta_path in metas:
                rel_json = meta_path.relative_to(src_unknown).as_posix()
                try:
                    meta = json.loads(meta_path.read_text(encoding='utf-8'))
                    clean_meta = _sanitize_mapping(meta)
                    zf.writestr(f'unknown/{rel_json}', json.dumps(clean_meta, ensure_ascii=False, indent=2))
                except Exception:
                    continue
                jpg_name = meta.get('image') if isinstance(meta, dict) else None
                jpg_path = (meta_path.parent / jpg_name) if isinstance(jpg_name, str) and jpg_name else meta_path.with_suffix('.jpg')
                if jpg_path.is_file():
                    data = _mask_image_bytes(jpg_path)
                    if data is not None:
                        rel_jpg = jpg_path.relative_to(src_unknown).as_posix()
                        zf.writestr(f'unknown/{rel_jpg}', data)

        # 4. 脱敏设置快照
        zf.writestr('settings.json', json.dumps(_sanitized_settings(src_config), ensure_ascii=False, indent=2))

        # 5. 基础环境信息（不含主机名与本机用户名）
        zf.writestr('env.json', json.dumps({
            'created': datetime.now().isoformat(timespec='seconds'),
            'sph_version': version.VERSION,
            'python': platform.python_version(),
            'os': f'{platform.system()} {platform.release()}'.strip(),
            'days': days,
        }, ensure_ascii=False, indent=2))

    return target
