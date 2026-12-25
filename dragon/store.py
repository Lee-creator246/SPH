"""设置与每日进度存储。不能导入 PySide6。

设置放在 config/dragon.json，进度放在 state/progress.json，两者分开，
避免 AUTO-MAS 覆盖配置目录时把“今天已完成”的进度也冲掉。
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Mapping

from .catalog import BY_ID, STEPS, Param, defaults
from .contracts import QueueConfig, QueueItem, RecordStatus, Status, StepResult, normalize_record_status
from .watchdog import VALID_ON_FAIL

_LOG = logging.getLogger('dragon.store')
_BEIJING = timezone(timedelta(hours=8))


def game_day(now: datetime | None = None, reset_hour: int = 5) -> str:
    """按北京时间和刷新点计算游戏日，不受电脑本地时区影响。"""
    current = now if now is not None else datetime.now(timezone.utc)
    beijing_time = current.astimezone(_BEIJING)
    return (beijing_time - timedelta(hours=reset_hour)).date().isoformat()


def _atomic_write(path: Path, text: str) -> None:
    """先写同目录临时文件再原子替换，避免写到一半断电留下坏文件；Windows 并发读时短暂重试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.02 * (attempt + 1))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _backup_bad(path: Path) -> Path:
    bad = path.with_name(path.name + '.bad')
    os.replace(path, bad)
    return bad


def _default_config() -> QueueConfig:
    return QueueConfig([QueueItem(s.id, True if s.locked else s.default_on, defaults(s.id)) for s in STEPS])


def _clean_param(param: Param, value: Any) -> Any:
    if param.kind == 'bool':
        return value if isinstance(value, bool) else param.default
    if param.kind == 'int':
        if isinstance(value, bool) or not isinstance(value, int):
            return param.default
        if value < param.low or value > param.high:
            return param.default
        if param.step > 1 and (value - param.low) % param.step != 0:
            return param.default
        return value
    if param.kind == 'choice':
        value = next((new for old, new in param.renamed if value == old), value)
        # 严格比对类型，防止 False 被当成整数 0
        for choice_val, _ in param.choices:
            if type(value) is type(choice_val) and value == choice_val:
                return value
        return param.default
    return param.default


def _clean_params(step_id: str, raw_params: Any) -> dict[str, Any]:
    spec = BY_ID[step_id]
    src = raw_params if isinstance(raw_params, Mapping) else {}
    return {p.key: _clean_param(p, src.get(p.key, p.default)) for p in spec.params}


def _normalize_items(raw_items: list[Any]) -> list[QueueItem]:
    seen: set[str] = set()
    regular: list[QueueItem] = []
    removed: list[QueueItem] = []
    locked_by_id: dict[str, QueueItem] = {}

    for entry in raw_items:
        if not isinstance(entry, Mapping):
            continue
        step_id = entry.get('id')
        if not isinstance(step_id, str) or step_id not in BY_ID or step_id in seen:
            continue
        seen.add(step_id)
        spec = BY_ID[step_id]
        raw_enabled = entry.get('enabled')
        enabled = True if spec.locked else (raw_enabled if isinstance(raw_enabled, bool) else spec.default_on)
        # 1.0.0 以前的设置没有 listed，当作都在清单里
        listed = spec.locked or entry.get('listed') is not False
        raw_on_fail = entry.get('on_fail')
        on_fail = raw_on_fail if isinstance(raw_on_fail, str) and raw_on_fail in VALID_ON_FAIL else ''
        item = QueueItem(step_id, enabled and listed, _clean_params(step_id, entry.get('params')), listed, on_fail)
        if spec.locked:
            locked_by_id[step_id] = item
        else:
            (regular if listed else removed).append(item)

    # 内置步骤（启动、盘点）永远排在最前面且一定会做
    locked: list[QueueItem] = []
    for spec in STEPS:
        if spec.locked:
            locked.append(locked_by_id.get(spec.id, QueueItem(spec.id, True, defaults(spec.id))))

    # catalog 里新增但设置文件里还没有的步骤：不自动放进清单，在「添加任务」里能找到
    for spec in STEPS:
        if not spec.locked and spec.id not in seen:
            removed.append(QueueItem(spec.id, False, defaults(spec.id), False))

    return locked + regular + removed


def _normalize_config(raw: Mapping[str, Any]) -> QueueConfig:
    items = _normalize_items(raw['items'])
    close_game = raw.get('close_game') if isinstance(raw.get('close_game'), bool) else False
    close_on_fail = raw.get('close_on_fail') is True
    raw_hour = raw.get('reset_hour')
    reset_hour = raw_hour if (not isinstance(raw_hour, bool) and isinstance(raw_hour, int) and 0 <= raw_hour <= 23) else 5
    return QueueConfig(items=items, close_game=close_game, close_on_fail=close_on_fail,
                       reset_hour=reset_hour)


def load_config(folder: Path | str, warn: Callable[[str], None] | None = None) -> QueueConfig:
    """读取设置文件；损坏时改名为 .bad 保留并记录警告，返回默认设置。"""
    path = Path(folder) / 'dragon.json'
    if not path.exists():
        return _default_config()

    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or not isinstance(raw.get('items'), list):
            raise ValueError('顶层结构不是有效的配置对象')
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        try:
            bad = _backup_bad(path)
            msg = f'设置文件已损坏（{type(exc).__name__}），原文件已备份为 {bad.name}，已恢复默认设置'
        except OSError:
            msg = f'设置文件已损坏（{type(exc).__name__}），已恢复默认设置'
        _LOG.warning(msg)
        if warn is not None:
            warn(msg)
        return _default_config()

    return _normalize_config(raw)


def save_config(folder: Path | str, cfg: QueueConfig) -> None:
    """规范化并原子写入设置文件。"""
    clean = _normalize_config(asdict(cfg))
    path = Path(folder) / 'dragon.json'
    text = json.dumps(asdict(clean), ensure_ascii=False, indent=2)
    _atomic_write(path, text)


def _safe_json_dict(data: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        try:
            json.dumps(v, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        out[str(k)] = v
    return out


_RECORD_TO_LEGACY_STATUS = {
    RecordStatus.WAIT: Status.PENDING.value,
    RecordStatus.RUNNING: Status.RUNNING.value,
    RecordStatus.DONE: Status.OK.value,
    RecordStatus.PARTIAL: Status.PARTIAL.value,
    RecordStatus.RETRY: Status.RETRY.value,
    RecordStatus.FAIL: Status.FAILED.value,
}


class Progress:
    """记录当天已完成的步骤（以及细粒度状态 wait/running/done/partial/retry/fail 与未确认消耗）。"""

    def __init__(self, folder: Path | str, reset_hour: int = 5, now: Callable[[], datetime] | None = None):
        self.folder = Path(folder)
        self.path = self.folder / 'progress.json'
        self.reset_hour = reset_hour
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._active: set[str] = set()

    def _today(self) -> str:
        return game_day(self._now(), self.reset_hour)

    def today(self) -> str:
        """现在算哪个游戏日。"""
        return self._today()

    def _normalize_entry(self, step_id: str, rec: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        copied = dict(rec)
        if isinstance(copied.get('data'), dict):
            copied['data'] = dict(copied['data'])
        uncertain = bool(copied.get('uncertain'))
        state = normalize_record_status(copied.get('state') or copied.get('status'), uncertain=uncertain)
        recovered = False
        if state == RecordStatus.RUNNING and step_id not in self._active:
            state = RecordStatus.RETRY
            copied['status'] = Status.RETRY.value
            copied['message'] = '上次运行中断'
            recovered = True
        copied['state'] = state.value
        copied.setdefault('status', _RECORD_TO_LEGACY_STATUS[state])
        return copied, recovered

    def _read(self) -> dict[str, Any]:
        today = self._today()
        if not self.path.exists():
            return {'day': today, 'steps': {}}
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or not isinstance(raw.get('steps'), dict):
                raise ValueError('进度文件结构无效')
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            try:
                bad = _backup_bad(self.path)
                _LOG.warning('进度文件已损坏（%s），原文件已备份为 %s，今天进度按空处理', type(exc).__name__, bad.name)
            except OSError:
                _LOG.warning('进度文件已损坏（%s），今天进度按空处理', type(exc).__name__)
            return {'day': today, 'steps': {}}
        if raw.get('day') != today:
            return {'day': today, 'steps': {}}
        steps: dict[str, Any] = {}
        recovered_any = False
        for sid, entry in raw['steps'].items():
            if not isinstance(entry, Mapping):
                continue
            norm, recovered = self._normalize_entry(sid, entry)
            steps[sid] = norm
            if recovered:
                recovered_any = True
        state: dict[str, Any] = {'day': today, 'steps': steps}
        if isinstance(raw.get('partial'), dict) and raw['partial']:
            state['partial'] = dict(raw['partial'])
        if recovered_any:
            try:
                _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))
            except OSError:
                pass
        return state

    def partial(self) -> dict[str, dict[str, Any]]:
        """今天没做完的步骤已经做掉的部分。"""
        return {k: dict(v) for k, v in self._read().get('partial', {}).items() if isinstance(v, dict)}

    def put_partial(self, step_id: str, data: Mapping[str, Any]) -> None:
        state = self._read()
        state.setdefault('partial', {})[step_id] = _safe_json_dict(data)
        _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))

    def get(self, step_id: str) -> dict[str, Any] | None:
        rec = self._read()['steps'].get(step_id)
        if not isinstance(rec, dict):
            return None
        copied = dict(rec)
        if isinstance(copied.get('data'), dict):
            copied['data'] = dict(copied['data'])
        return copied

    def status(self, step_id: str) -> RecordStatus:
        """返回步骤在当前游戏日的细粒度状态（默认 RecordStatus.WAIT）。"""
        rec = self.get(step_id)
        if rec is None:
            return RecordStatus.WAIT
        return normalize_record_status(rec.get('state') or rec.get('status'), uncertain=bool(rec.get('uncertain')))

    def should_skip(self, step_id: str) -> tuple[bool, str]:
        """判断步骤今天是否应跳过：仅 done 或 uncertain 跳过；partial/retry/wait 允许继续跑。"""
        rec = self.get(step_id)
        if rec is None:
            return False, ''
        if rec.get('uncertain'):
            return True, '上次没确认是否已消耗，请手动检查'
        if normalize_record_status(rec.get('state') or rec.get('status')) == RecordStatus.DONE:
            return True, '今天已完成'
        return False, ''

    def mark(
        self,
        step_id: str,
        rec_status: RecordStatus | str,
        message: str = '',
        *,
        uncertain: bool = False,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        spec = BY_ID.get(step_id)
        if spec is not None and not spec.remember:
            return
        target = normalize_record_status(rec_status, uncertain=uncertain)
        if target == RecordStatus.RUNNING:
            self._active.add(step_id)
        else:
            self._active.discard(step_id)
        state = self._read()
        state['steps'][step_id] = {
            'status': _RECORD_TO_LEGACY_STATUS[target],
            'state': target.value,
            'message': str(message),
            'uncertain': bool(uncertain),
            'data': _safe_json_dict(data),
            'at': self._now().astimezone(_BEIJING).isoformat(timespec='seconds'),
        }
        if target == RecordStatus.DONE:
            state.get('partial', {}).pop(step_id, None)
        _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))

    def mark_running(self, step_id: str, message: str = '') -> None:
        self.mark(step_id, RecordStatus.RUNNING, message)

    def clear_running(self, step_id: str, *, to_retry: bool = False, message: str = '') -> None:
        self._active.discard(step_id)
        if not self.path.exists():
            return
        state = self._read()
        rec = state['steps'].get(step_id)
        if not isinstance(rec, dict) or rec.get('state') != RecordStatus.RUNNING.value:
            return
        if to_retry:
            rec['state'] = RecordStatus.RETRY.value
            rec['status'] = Status.RETRY.value
            if message:
                rec['message'] = str(message)
            rec['at'] = self._now().astimezone(_BEIJING).isoformat(timespec='seconds')
        else:
            state['steps'].pop(step_id, None)
        _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))

    def downgrade(
        self,
        step_id: str,
        target: RecordStatus | str,
        message: str = '',
        *,
        data: Mapping[str, Any] | None = None,
    ) -> bool:
        """只允许把 done 降级为 partial 或 retry，绝不升级未完成状态。"""
        dest = normalize_record_status(target)
        if dest not in (RecordStatus.PARTIAL, RecordStatus.RETRY):
            raise ValueError(f'复核只允许降级为 partial 或 retry，收到：{target!r}')
        if self.status(step_id) != RecordStatus.DONE:
            return False
        state = self._read()
        rec = state['steps'].get(step_id)
        if not isinstance(rec, dict):
            return False
        merged = dict(rec.get('data')) if isinstance(rec.get('data'), Mapping) else {}
        if data:
            merged.update(_safe_json_dict(data))
        rec['state'] = dest.value
        rec['status'] = _RECORD_TO_LEGACY_STATUS[dest]
        if message:
            rec['message'] = str(message)
        rec['data'] = merged
        rec['at'] = self._now().astimezone(_BEIJING).isoformat(timespec='seconds')
        _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))
        return True

    def put(self, step_id: str, result: StepResult) -> None:
        # R8: launch（remember=False）从不记录；OK/PARTIAL/RETRY 或 uncertain=True 记录
        self._active.discard(step_id)
        spec = BY_ID.get(step_id)
        if spec is not None and not spec.remember:
            return
        if result.status == Status.OK:
            rec_state = RecordStatus.DONE
        elif result.status == Status.PARTIAL:
            rec_state = RecordStatus.PARTIAL
        elif result.status == Status.RETRY:
            rec_state = RecordStatus.RETRY
        elif result.uncertain:
            rec_state = RecordStatus.FAIL
        else:
            self.clear_running(step_id, to_retry=(result.status == Status.STOPPED))
            return
        state = self._read()
        state['steps'][step_id] = {
            'status': result.status.value,
            'state': rec_state.value,
            'message': str(result.message),
            'uncertain': bool(result.uncertain),
            'data': _safe_json_dict(result.data),
            'at': self._now().astimezone(_BEIJING).isoformat(timespec='seconds'),
        }
        if result.status == Status.OK:
            state.get('partial', {}).pop(step_id, None)     # 做完了，再单独运行就是从头做一遍
        _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))

    def clear(self, step_id: str | None = None) -> None:
        if step_id is None:
            self._active.clear()
            if self.path.exists():
                self.path.unlink()
            return
        self._active.discard(step_id)
        if not self.path.exists():
            return
        state = self._read()
        if step_id in state['steps'] or step_id in state.get('partial', {}):
            state['steps'].pop(step_id, None)
            state.get('partial', {}).pop(step_id, None)
            _atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2))
