"""多配置方案管理：方案存放在 config/profiles/<名称>.json，同时保持 config/dragon.json 向后兼容。

安全红线：绝不保存任何游戏账号、密码、手机号、UID、令牌等敏感凭据信息。
不能导入 PySide6。
"""
from __future__ import annotations

from dataclasses import asdict
import json
import re
from pathlib import Path
from typing import Any, Mapping

from . import store
from .contracts import QueueConfig

DEFAULT_PROFILE = '默认'
_META_FILE = '_active.json'
_MAX_NAME_LEN = 40
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})
# 凭据与敏感字段关键词（大小写不敏感子串匹配）
_FORBIDDEN_KEY_WORDS = (
    'password', 'passwd', 'pwd',
    'account', 'username', 'user_name', 'login',
    'phone', 'mobile', 'email',
    'token', 'secret', 'cookie', 'auth', 'credential',
    'uid',
    '账号', '密码', '手机', '令牌',
)


def _is_forbidden_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    low = key.lower()
    return any(word in low for word in _FORBIDDEN_KEY_WORDS)


def sanitize_data(obj: Any) -> Any:
    """递归剥离任何账号、密码、UID、令牌等凭据字段。"""
    if isinstance(obj, Mapping):
        return {
            str(k): sanitize_data(v)
            for k, v in obj.items()
            if not _is_forbidden_key(k)
        }
    if isinstance(obj, list):
        return [sanitize_data(item) for item in obj]
    return obj


def validate_name(name: str) -> str:
    """校验并返回清理后的方案名称；不合法时抛出 ValueError。"""
    if not isinstance(name, str):
        raise ValueError('配置方案名称不能为空')
    cleaned = name.strip()
    if not cleaned:
        raise ValueError('配置方案名称不能为空')
    if len(cleaned) > _MAX_NAME_LEN:
        raise ValueError(f'配置方案名称不能超过 {_MAX_NAME_LEN} 个字')
    if cleaned.startswith(('.', '_')) or cleaned.endswith('.'):
        raise ValueError('配置方案名称不能以下划线或点开头/结尾')
    if _INVALID_CHARS_RE.search(cleaned):
        raise ValueError('配置方案名称包含非法字符')
    if cleaned.upper() in _RESERVED_WINDOWS_NAMES:
        raise ValueError('配置方案名称不能使用系统保留名')
    return cleaned


class ProfileManager:
    """管理 config/profiles/<name>.json，并与 config/dragon.json 保持同步。"""

    def __init__(self, config_dir: Path | str):
        self.config_dir = Path(config_dir)
        self.profiles_dir = self.config_dir / 'profiles'
        self._meta_path = self.profiles_dir / _META_FILE

    def _path_for(self, name: str) -> Path:
        return self.profiles_dir / f'{name}.json'

    def _raw_list(self) -> list[str]:
        if not self.profiles_dir.is_dir():
            return []
        names = [
            p.stem for p in self.profiles_dir.glob('*.json')
            if p.is_file() and not p.name.startswith(('_', '.'))
        ]
        names.sort(key=lambda n: (0 if n == DEFAULT_PROFILE else 1, n))
        return names

    def _read_active_meta(self) -> str:
        try:
            raw = json.loads(self._meta_path.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and isinstance(raw.get('active'), str):
                return raw['active'].strip()
        except (OSError, ValueError):
            pass
        return ''

    def _write_active_meta(self, name: str) -> None:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        store._atomic_write(self._meta_path, json.dumps({'active': name}, ensure_ascii=False, indent=2))

    def _write_profile_cfg(self, name: str, cfg: QueueConfig) -> None:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        sanitized = sanitize_data(asdict(cfg))
        clean = store._normalize_config(sanitized)
        text = json.dumps(asdict(clean), ensure_ascii=False, indent=2)
        store._atomic_write(self._path_for(name), text)

    def _read_profile_cfg(self, name: str) -> QueueConfig:
        path = self._path_for(name)
        if not path.is_file():
            raise KeyError(f'配置方案不存在：{name}')
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or not isinstance(raw.get('items'), list):
                raise ValueError('配置结构无效')
        except (OSError, UnicodeDecodeError, ValueError):
            return store._default_config()
        return store._normalize_config(sanitize_data(raw))

    def ensure_initialized(self) -> str:
        """确保至少存在一个配置方案且 active 有效；首次使用时自动从 dragon.json 迁移为默认方案。"""
        names = self._raw_list()
        if not names:
            cfg = store.load_config(self.config_dir)
            self._write_profile_cfg(DEFAULT_PROFILE, cfg)
            self._write_active_meta(DEFAULT_PROFILE)
            return DEFAULT_PROFILE
        active = self._read_active_meta()
        if active not in names:
            active = DEFAULT_PROFILE if DEFAULT_PROFILE in names else names[0]
            self._write_active_meta(active)
        return active

    def list_profiles(self) -> list[str]:
        """返回所有配置方案名称，默认方案排在最前（未落盘时不主动建目录/写文件）。"""
        names = self._raw_list()
        return names if names else [DEFAULT_PROFILE]

    def active_name(self) -> str:
        """返回当前正在使用的配置方案名称（只读，不主动建目录/写文件）。"""
        names = self._raw_list()
        if not names:
            return DEFAULT_PROFILE
        active = self._read_active_meta()
        if active in names:
            return active
        return DEFAULT_PROFILE if DEFAULT_PROFILE in names else names[0]

    def load_profile(self, name: str) -> QueueConfig:
        """读取指定方案的配置（不切换当前方案，未落盘默认方案直接读 dragon.json）。"""
        names = self._raw_list()
        if not names:
            if name == DEFAULT_PROFILE:
                return store.load_config(self.config_dir)
            raise KeyError(f'配置方案不存在：{name}')
        return self._read_profile_cfg(name)

    def save_active(self, cfg: QueueConfig) -> None:
        """同时保存到 config/dragon.json 与当前激活方案文件。"""
        active = self.ensure_initialized()
        sanitized = sanitize_data(asdict(cfg))
        clean = store._normalize_config(sanitized)
        store.save_config(self.config_dir, clean)
        self._write_profile_cfg(active, clean)

    def sync_from_dragon(self) -> None:
        """把当前 config/dragon.json 同步回当前激活方案文件（避免外部改动丢失）。"""
        active = self.ensure_initialized()
        dragon_path = self.config_dir / 'dragon.json'
        if dragon_path.is_file():
            cfg = store.load_config(self.config_dir)
            self._write_profile_cfg(active, cfg)

    def create_profile(self, name: str, *, switch_to: bool = False) -> QueueConfig:
        """新建一个默认配置方案。"""
        self.ensure_initialized()
        clean_name = validate_name(name)
        if self._path_for(clean_name).exists():
            raise ValueError(f'已存在同名配置方案：{clean_name}')
        cfg = store._default_config()
        self._write_profile_cfg(clean_name, cfg)
        if switch_to:
            return self.switch_profile(clean_name)
        return cfg

    def clone_profile(self, source: str, target: str, *, switch_to: bool = False) -> QueueConfig:
        """复制已有配置方案到新名称。"""
        active = self.ensure_initialized()
        clean_target = validate_name(target)
        if not self._path_for(source).is_file():
            raise KeyError(f'来源配置方案不存在：{source}')
        if self._path_for(clean_target).exists():
            raise ValueError(f'已存在同名配置方案：{clean_target}')
        if source == active:
            self.sync_from_dragon()
        cfg = self._read_profile_cfg(source)
        self._write_profile_cfg(clean_target, cfg)
        if switch_to:
            return self.switch_profile(clean_target)
        return cfg

    def switch_profile(self, name: str) -> QueueConfig:
        """切换到指定配置方案：先保存当前方案，再将目标方案写入 dragon.json。"""
        current = self.ensure_initialized()
        if not self._path_for(name).is_file():
            raise KeyError(f'配置方案不存在：{name}')
        if name != current:
            self.sync_from_dragon()
        cfg = self._read_profile_cfg(name)
        store.save_config(self.config_dir, cfg)
        self._write_active_meta(name)
        return cfg

    def rename_profile(self, old_name: str, new_name: str) -> str:
        """重命名配置方案。"""
        active = self.ensure_initialized()
        if not self._path_for(old_name).is_file():
            raise KeyError(f'配置方案不存在：{old_name}')
        clean_new = validate_name(new_name)
        if clean_new == old_name:
            return clean_new
        if self._path_for(clean_new).exists():
            raise ValueError(f'已存在同名配置方案：{clean_new}')
        if old_name == active:
            self.sync_from_dragon()
        cfg = self._read_profile_cfg(old_name)
        self._write_profile_cfg(clean_new, cfg)
        self._path_for(old_name).unlink(missing_ok=True)
        if old_name == active:
            self._write_active_meta(clean_new)
        return clean_new

    def delete_profile(self, name: str) -> None:
        """删除配置方案；不允许删除最后一个方案或当前正在使用的方案。"""
        active = self.ensure_initialized()
        names = self._raw_list()
        if name not in names:
            raise KeyError(f'配置方案不存在：{name}')
        if len(names) <= 1:
            raise ValueError('至少保留一个配置方案，不能删除最后一个')
        if name == active:
            raise ValueError('不能删除当前正在使用的配置方案，请先切换到其他方案')
        self._path_for(name).unlink(missing_ok=True)
