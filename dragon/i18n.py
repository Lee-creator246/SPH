"""界面多语言（i18n）支持：默认简体中文（zh_CN），支持英文（en_US）。不能导入 PySide6。"""
from __future__ import annotations

import json
import locale
import os
from pathlib import Path
import threading
from typing import Callable

SUPPORTED_LANGS: tuple[str, ...] = ('zh_CN', 'en_US')
LANG_LABELS: dict[str, str] = {
    'zh_CN': '简体中文',
    'en_US': 'English',
}
DEFAULT_LANG: str = 'zh_CN'

_LOCALES_DIR = Path(__file__).resolve().parent / 'locales'
_LOCK = threading.RLock()
_CURRENT_LANG: str = DEFAULT_LANG
_CATALOGS: dict[str, dict[str, str]] = {}
_REVERSE_ZH_TO_EN: dict[str, str] = {}
_LISTENERS: list[Callable[[str], None]] = []

_LANG_ALIASES: dict[str, str] = {
    'zh': 'zh_CN',
    'zh_cn': 'zh_CN',
    'zh-cn': 'zh_CN',
    'zh_hans': 'zh_CN',
    'zh-hans': 'zh_CN',
    'zh_sg': 'zh_CN',
    'zh-sg': 'zh_CN',
    'chinese': 'zh_CN',
    'en': 'en_US',
    'en_us': 'en_US',
    'en-us': 'en_US',
    'en_gb': 'en_US',
    'en-gb': 'en_US',
    'english': 'en_US',
}


def normalize_lang(lang: str | None) -> str | None:
    """将常见语言代码规范化为 SUPPORTED_LANGS 之一；无法识别时返回 None。"""
    if not isinstance(lang, str):
        return None
    cleaned = lang.strip()
    if not cleaned:
        return None
    if cleaned in SUPPORTED_LANGS:
        return cleaned
    low = cleaned.lower().replace('-', '_')
    if low in _LANG_ALIASES:
        return _LANG_ALIASES[low]
    prefix = low.split('_')[0]
    return _LANG_ALIASES.get(prefix)


def load_locale(lang: str) -> dict[str, str]:
    """加载指定语言的 JSON 字典（带内存缓存）。"""
    norm = normalize_lang(lang)
    if norm is None:
        raise ValueError(f'Unsupported language: {lang!r}')
    with _LOCK:
        if norm in _CATALOGS:
            return _CATALOGS[norm]
        path = _LOCALES_DIR / f'{norm}.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError(f'Invalid locale file format: {path}')
        catalog = {str(k): str(v) for k, v in data.items()}
        _CATALOGS[norm] = catalog
        return catalog


def _ensure_reverse_map() -> dict[str, str]:
    with _LOCK:
        if _REVERSE_ZH_TO_EN:
            return _REVERSE_ZH_TO_EN
        zh = load_locale('zh_CN')
        en = load_locale('en_US')
        # 只收录不含格式化占位符的精确短语，避免误匹配模板
        reverse: dict[str, str] = {}
        for key, zh_val in zh.items():
            en_val = en.get(key)
            if en_val and zh_val and '{' not in zh_val and zh_val not in reverse:
                reverse[zh_val] = en_val
        _REVERSE_ZH_TO_EN.update(reverse)
        return _REVERSE_ZH_TO_EN


def reload_locales() -> None:
    """清空缓存并重新加载语言包（供测试或热更新使用）。"""
    with _LOCK:
        _CATALOGS.clear()
        _REVERSE_ZH_TO_EN.clear()
        for lang in SUPPORTED_LANGS:
            load_locale(lang)
        _ensure_reverse_map()


def locale_keys(lang: str) -> set[str]:
    """返回指定语言包的全部键集合。"""
    return set(load_locale(lang).keys())


def get_lang() -> str:
    """返回当前生效的界面语言代码。"""
    with _LOCK:
        return _CURRENT_LANG


def set_lang(lang: str) -> str:
    """切换界面语言并通知所有监听器；不合法语言抛出 ValueError。"""
    global _CURRENT_LANG
    norm = normalize_lang(lang)
    if norm is None:
        raise ValueError(f'Unsupported language: {lang!r} (supported: {SUPPORTED_LANGS})')
    load_locale(norm)
    with _LOCK:
        if _CURRENT_LANG == norm:
            return _CURRENT_LANG
        _CURRENT_LANG = norm
        listeners = list(_LISTENERS)
    for callback in listeners:
        try:
            callback(norm)
        except Exception:
            pass
    return norm


def on_lang_change(callback: Callable[[str], None]) -> Callable[[], None]:
    """注册语言切换回调；返回取消注册的函数。"""
    if not callable(callback):
        raise TypeError('callback must be callable')
    with _LOCK:
        if callback not in _LISTENERS:
            _LISTENERS.append(callback)

    def unsubscribe() -> None:
        off_lang_change(callback)

    return unsubscribe


def off_lang_change(callback: Callable[[str], None]) -> None:
    """取消已注册的语言切换回调。"""
    with _LOCK:
        if callback in _LISTENERS:
            _LISTENERS.remove(callback)


def t(key: str, default: str | None = None, **kwargs) -> str:
    """按当前语言查找文案并格式化；缺失时回退 zh_CN -> default -> key。"""
    lang = get_lang()
    text = load_locale(lang).get(key)
    if text is None and lang != DEFAULT_LANG:
        text = load_locale(DEFAULT_LANG).get(key)
    if text is None:
        text = key if default is None else default
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return text
    return text


def tr_text(zh_text: str) -> str:
    """短语级中文反向翻译：当前为 zh_CN 时原样返回，en_US 时按词表映射为英文。"""
    if not isinstance(zh_text, str) or not zh_text:
        return zh_text
    if get_lang() == DEFAULT_LANG:
        return zh_text
    return _ensure_reverse_map().get(zh_text, zh_text)


def detect_system_lang() -> str:
    """根据系统语言环境推断默认界面语言，无法判断时回退 zh_CN。"""
    candidates: list[str] = []
    for env_key in ('SPH_LANG', 'LC_ALL', 'LANG'):
        val = os.environ.get(env_key)
        if val:
            candidates.append(val.split('.')[0])
    try:
        loc, _ = locale.getlocale()
        if loc:
            candidates.append(loc)
    except Exception:
        pass
    for cand in candidates:
        norm = normalize_lang(cand)
        if norm is not None:
            return norm
    return DEFAULT_LANG
