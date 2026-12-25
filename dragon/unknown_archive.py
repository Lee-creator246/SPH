"""不认识页面自动存档与隐私打码：256 位 dHash + 去数字文字签名去重，存图前涂黑 UID。

不能导入 PySide6。写图使用 cv2.imencode + tofile，避免 Windows 中文路径静默失败。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Iterable, Sequence

import cv2
import numpy as np

from . import paths

UNKNOWN = paths.ROOT / 'runtime' / 'unknown'
DEFAULT_HASH_DISTANCE = 10      # 256 位 dHash，汉明距离 <= 10 视为同一页面
DEFAULT_MAX_ENTRIES = 200       # 最多保留的未知页面条数，防止磁盘无限增长

# 相对比例遮挡区域：(left, top, right, bottom)
UID_LEFT_RATIO = (0.0, 0.93, 0.25, 1.0)
UID_RIGHT_RATIO = (0.75, 0.93, 1.0, 1.0)
NICKNAME_RATIO = (0.0, 125 / 720, 560 / 1280, 195 / 720)

Rect = tuple[int | float, int | float, int | float, int | float]

# 隐私脱敏正则：覆盖 UID、手机号、9 位以上数字串、邮箱、带标签敏感字段、Windows 用户名路径
_UID_LABEL_RE = re.compile(r'(?i)\bUID\s*[:：=#]?\s*\d{5,}')
_FIELD_LABEL_RE = re.compile(r'(手机号?|账号|帐号|昵称|邮箱)\s*[:：=]\s*\S+')
_EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')
_PHONE_RE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_LONG_ID_RE = re.compile(r'(?<!\d)\d{9,}(?!\d)')
_USER_PATH_RE = re.compile(r'[A-Za-z]:[\\/][Uu]sers[\\/][^\\/\s"\'<>|]+')

# 疑似登录/账号敏感页，存档时直接跳过
_PRIVACY_PAGE_RE = re.compile(r'手机号登录|短信验证码|获取验证码|扫码登录|一键登录|账号登录|密码登录')
_DIGIT_NOISE_RE = re.compile(r'[\d\s:/\-.%]+')


def redact_text(text: str) -> str:
    """对日志或 OCR 文本做隐私脱敏，绝不泄露 UID、手机号、账号、邮箱或本机用户名。"""
    if not text:
        return ''
    out = _UID_LABEL_RE.sub('[UID_REDACTED]', text)
    out = _FIELD_LABEL_RE.sub(r'\1:[REDACTED]', out)
    out = _EMAIL_RE.sub('[EMAIL_REDACTED]', out)
    out = _PHONE_RE.sub('[PHONE_REDACTED]', out)
    out = _LONG_ID_RE.sub('[ID_REDACTED]', out)
    out = _USER_PATH_RE.sub('[USER_DIR]', out)
    return out


def _resolve_rect(rect: Rect, width: int, height: int) -> tuple[int, int, int, int]:
    l, t, r, b = rect
    is_ratio = (
        any(isinstance(v, float) for v in rect)
        and all(0.0 <= float(v) <= 1.0 for v in rect)
    )
    if is_ratio:
        x0, y0 = int(round(float(l) * width)), int(round(float(t) * height))
        x1, y1 = int(round(float(r) * width)), int(round(float(b) * height))
    else:
        x0, y0, x1, y1 = int(l), int(t), int(r), int(b)
    x0 = max(0, min(width, x0))
    x1 = max(0, min(width, x1))
    y0 = max(0, min(height, y0))
    y1 = max(0, min(height, y1))
    return x0, y0, x1, y1


def mask_uid(img: np.ndarray, extra_rects: Sequence[Rect] = ()) -> np.ndarray:
    """在 BGR 图像副本上涂黑左下/右下 UID 条及可选附加区域，绝不修改原图。"""
    if img is None or not isinstance(img, np.ndarray) or img.size == 0 or img.ndim < 2:
        raise ValueError('无效图像')
    out = img.copy()
    h, w = out.shape[:2]
    rects: list[Rect] = [UID_LEFT_RATIO, UID_RIGHT_RATIO, *extra_rects]
    for rect in rects:
        x0, y0, x1, y1 = _resolve_rect(rect, w, h)
        if x1 > x0 and y1 > y0:
            out[y0:y1, x0:x1] = 0
    return out


def write_jpg(path: Path | str, img: np.ndarray, quality: int = 88) -> bool:
    """中文路径安全写 JPG（经由 cv2.imencode().tofile()）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        return False
    buf.tofile(str(target))
    return True


def dhash(img: np.ndarray, size: int = 16) -> int:
    """256 位差值哈希（size=16 -> 16×16=256 bit），抗轻微动画与数字变化。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(gray, (size + 1, size), interpolation=cv2.INTER_AREA)
    diff = small[:, 1:] > small[:, :-1]
    bits = 0
    for val in diff.flat:
        bits = (bits << 1) | int(bool(val))
    return bits


def hamming(a: int, b: int) -> int:
    """两个整数指纹之间的汉明距离。"""
    return bin(a ^ b).count('1')


def text_signature(texts: Iterable[str]) -> str:
    """去掉数字与时间/比例符号后的去重排序签名，用于 OCR 文本去重。"""
    kept: set[str] = set()
    for raw in texts:
        if not raw:
            continue
        cleaned = _DIGIT_NOISE_RE.sub('', str(raw)).strip()
        if cleaned:
            kept.add(cleaned)
    return '|'.join(sorted(kept))


def _extract_texts(ocr_texts: Iterable[object] | None) -> list[str]:
    if ocr_texts is None:
        return []
    out: list[str] = []
    for item in ocr_texts:
        if isinstance(item, str):
            text = item
        elif hasattr(item, 'text'):
            text = str(item.text)
        elif hasattr(item, 'name'):
            text = str(item.name)
        else:
            text = str(item)
        if text:
            out.append(text)
    return out


@dataclass
class UnknownPageArchive:
    """不认识页面存档器：按 256 位 dHash（距离<=10）或去数字文本签名去重。"""
    root: Path = field(default_factory=lambda: UNKNOWN)
    hash_distance: int = DEFAULT_HASH_DISTANCE
    max_entries: int = DEFAULT_MAX_ENTRIES
    _seen: list[tuple[int, str, Path]] = field(default_factory=list, init=False, repr=False)
    _loaded: bool = field(default=False, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root)

    def _load_index(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.root.is_dir():
            return
        for meta_path in sorted(self.root.rglob('*.json')):
            try:
                data = json.loads(meta_path.read_text(encoding='utf-8'))
                h = int(data['dhash'], 16)
                sig = str(data.get('text_sig', ''))
                self._seen.append((h, sig, meta_path))
            except Exception:
                continue

    def find_duplicate(self, h: int, sig: str) -> Path | None:
        for sh, ssig, meta_path in self._seen:
            if not meta_path.exists():
                continue
            if hamming(h, sh) <= self.hash_distance or (sig and sig == ssig):
                return meta_path
        return None

    def _enforce_cap(self) -> None:
        if self.max_entries <= 0 or not self.root.is_dir():
            return
        metas = sorted(self.root.rglob('*.json'), key=lambda p: (p.stat().st_mtime, p.name))
        excess = len(metas) - self.max_entries + 1
        if excess <= 0:
            return
        removed: set[Path] = set()
        for meta_path in metas[:excess]:
            jpg_path = meta_path.with_suffix('.jpg')
            try:
                meta_path.unlink(missing_ok=True)
                jpg_path.unlink(missing_ok=True)
                removed.add(meta_path)
            except OSError:
                continue
            # 清理空日期目录
            try:
                if meta_path.parent != self.root and not any(meta_path.parent.iterdir()):
                    meta_path.parent.rmdir()
            except OSError:
                pass
        if removed:
            self._seen = [entry for entry in self._seen if entry[2] not in removed]

    def _unique_stem(self, day_dir: Path, base: str) -> str:
        candidate = base
        seq = 1
        while (day_dir / f'{candidate}.json').exists() or (day_dir / f'{candidate}.jpg').exists():
            candidate = f'{base}_{seq}'
            seq += 1
        return candidate

    def save(
        self,
        image_or_page,
        ocr_texts: Iterable[object] | None = None,
        *,
        step: str = '',
        context: str = '',
        extra_rects: Sequence[Rect] = (),
        now: datetime | None = None,
    ) -> tuple[Path | None, bool]:
        """存档未知页面，返回 (json_path, 是否新建)。重复页只递增 count 并刷新 last_seen。"""
        if image_or_page is None:
            return None, False
        if hasattr(image_or_page, 'image'):
            img = image_or_page.image
            if ocr_texts is None and hasattr(image_or_page, 'words'):
                ocr_texts = image_or_page.words
        else:
            img = image_or_page

        if not isinstance(img, np.ndarray) or img.size == 0 or img.ndim < 2:
            return None, False

        raw_texts = _extract_texts(ocr_texts)
        joined = ''.join(raw_texts)
        if _PRIVACY_PAGE_RE.search(joined):
            return None, False

        masked = mask_uid(img, extra_rects=(NICKNAME_RATIO, *extra_rects))
        h = dhash(masked)
        sig = text_signature(raw_texts)
        ts = now or datetime.now()
        iso = ts.isoformat(timespec='seconds')
        active_step = step or context

        with self._lock:
            self._load_index()
            dup = self.find_duplicate(h, sig)
            if dup is not None:
                try:
                    meta = json.loads(dup.read_text(encoding='utf-8'))
                    meta['count'] = int(meta.get('count', 1)) + 1
                    meta['last_seen'] = iso
                    if active_step:
                        steps = list(meta.get('steps', []))
                        if active_step not in steps:
                            steps.append(active_step)
                        meta['steps'] = steps
                    dup.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
                except Exception:
                    pass
                return dup, False

            self._enforce_cap()
            day_dir = self.root / ts.strftime('%Y%m%d')
            day_dir.mkdir(parents=True, exist_ok=True)
            stem = self._unique_stem(day_dir, f'{ts.strftime("%H%M%S")}_{h & 0xFFFFFF:06x}')
            jpg_path = day_dir / f'{stem}.jpg'
            json_path = day_dir / f'{stem}.json'

            if not write_jpg(jpg_path, masked):
                return None, False

            safe_lines = [redact_text(t) for t in raw_texts if t]
            meta = {
                'timestamp': iso,
                'last_seen': iso,
                'count': 1,
                'step': active_step,
                'steps': [active_step] if active_step else [],
                'context': context or active_step,
                'dhash': f'{h:064x}',
                'text_sig': redact_text(sig),
                'ocr_lines': safe_lines,
                'image': jpg_path.name,
                'resolution': [int(masked.shape[1]), int(masked.shape[0])],
            }
            json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
            self._seen.append((h, sig, json_path))
            return json_path, True


_default_lock = threading.Lock()
_default_instance: UnknownPageArchive | None = None


def default_archive() -> UnknownPageArchive:
    """获取默认全局存档器；若模块级 UNKNOWN 路径被替换（如单测），自动重建。"""
    global _default_instance
    with _default_lock:
        if _default_instance is None or _default_instance.root != Path(UNKNOWN):
            _default_instance = UnknownPageArchive(root=Path(UNKNOWN))
        return _default_instance


def record(
    image_or_page,
    ocr_texts: Iterable[object] | None = None,
    *,
    step: str = '',
    context: str = '',
) -> tuple[Path | None, bool]:
    """只读存档入口，任何异常都会被吞掉，绝不影响主流程。"""
    try:
        return default_archive().save(image_or_page, ocr_texts, step=step, context=context)
    except Exception:
        return None, False
