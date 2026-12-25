"""咖啡小游戏自动化核心。

来自 Qian0318/sp-auto-coffee 791d6ee（MIT，许可证见同目录 LICENSE）。SPH 的改动：去掉找窗口、截屏、键鼠
和单独运行的部分，由 sph/steps/coffee.py 提供；其余原样保留。

脚本只依赖画面特征做决策：先识别当前步骤，再把左侧目标图标与右侧
候选卡片做 SIFT 特征匹配，最后通过键鼠输入推进流程。

术语对应（与 CONTEXT.md 保持一致）：

- 步骤 (Step)：一次选择阶段，例如 Step1、Step2。
- 目标 (Target)：左侧订单区要求满足的图标。
- 候选 (Candidate)：右侧可以被点击的具体配方选项。
- 杯型 (Cup Size)：Step1 的杯子容量选择，属于一种候选。
- 推进 (Advance)：按 Space 从当前步骤进入下一步骤。
- 循环 (Loop)：Step1 与 Step2 完成后自动开始下一轮，直到 Esc 或结束特征。
- 结束特征 (End marker)：结束/结算界面中用于停止脚本的视觉标志。
- 结算界面 (Settlement screen)：显示营业完成、评分和奖励的界面。
- 游戏窗口 (Game window)：承载画面的 SilverPalace 顶层窗口。
- 自动切换 (Auto-focus)：只在脚本启动时把游戏窗口切到前台一次。
- 过渡动画 (Transition animation)：步骤切换时界面元素延迟出现的动画过程。
- 行移除过渡 (Row removal transition)：完成行缓慢移除、下一行上移时，Step1 已可操作的过渡状态。
- 识别队列 (Recognition queue)：Step1 识别当前订单行时记录整行全部图标特征，后续步骤直接取目标。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional, Sequence

import cv2
import numpy as np

log = logging.getLogger("coffee_bot")


class BotError(RuntimeError):
    """脚本无法继续执行时抛出。"""


class ConfigError(BotError):
    """配置文件或模板文件不合法。"""


class AbortRequested(BotError):
    """用户按 Esc 请求中止。"""


# ---------------------------------------------------------------------------
# Windows 输入与屏幕工具
# ---------------------------------------------------------------------------


def esc_pressed() -> bool:
    """SPH 改动：停止由外面的截图和按键负责，这里不再看 Esc 键。"""

    return False


def sleep_interruptible(seconds: float, poll_interval: float = 0.05) -> None:
    """可被 Esc 中断的 sleep。"""

    if seconds <= 0:
        if esc_pressed():
            raise AbortRequested("检测到 Esc，已中止。")
        return

    deadline = time.monotonic() + seconds
    while True:
        if esc_pressed():
            raise AbortRequested("检测到 Esc，已中止。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(poll_interval, remaining))


# ---------------------------------------------------------------------------
# 图像读写、归一化
# ---------------------------------------------------------------------------


def imread_color(path: Path) -> np.ndarray:
    """支持中文路径的 BGR 读取。"""

    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ConfigError(f"无法读取图片：{path}")
    return image


def imread_gray(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ConfigError(f"无法读取图片：{path}")
    return image


def normalize_frame(
    frame: np.ndarray,
    baseline: tuple[int, int],
    aspect_tolerance: float,
) -> np.ndarray:
    """校验 16:9 比例并缩放到基准尺寸。"""

    if frame is None or frame.size == 0:
        raise BotError("截图内容为空。")
    height, width = frame.shape[:2]
    base_width, base_height = baseline
    expected = base_width / base_height
    actual = width / height
    if abs(actual - expected) / expected > aspect_tolerance:
        raise BotError(
            f"画面比例不符合要求：当前为 {width}x{height}，"
            f"需要接近 {base_width}x{base_height} 的 16:9 全屏画面。"
        )
    if (width, height) != baseline:
        interpolation = cv2.INTER_AREA if width > base_width else cv2.INTER_CUBIC
        frame = cv2.resize(frame, baseline, interpolation=interpolation)
    return frame


# ---------------------------------------------------------------------------
# 配置模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @classmethod
    def from_value(cls, value: Sequence[int], label: str = "矩形") -> "Rect":
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            raise ConfigError(f"{label} 必须是 [x, y, width, height] 四个整数。")
        try:
            x, y, w, h = (int(v) for v in value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{label} 含有非整数值。") from exc
        if w <= 0 or h <= 0:
            raise ConfigError(f"{label} 的宽高必须大于 0。")
        return cls(x, y, w, h)

    def crop(self, image: np.ndarray) -> np.ndarray:
        height, width = image.shape[:2]
        if self.x < 0 or self.y < 0 or self.x + self.w > width or self.y + self.h > height:
            raise BotError(
                f"识别区域超出画面：{self.x},{self.y},{self.w},{self.h}；"
                f"画面为 {width}x{height}。"
            )
        return image[self.y : self.y + self.h, self.x : self.x + self.w]


@dataclass(frozen=True)
class SiftSettings:
    nfeatures: int = 1000
    contrast_threshold: float = 0.02
    edge_threshold: float = 10.0
    ratio_test: float = 0.75


@dataclass(frozen=True)
class WindowSettings:
    process_name_prefix: str
    find_timeout_seconds: float
    settle_seconds: float


@dataclass(frozen=True)
class Signature:
    name: str
    template_path: Path
    roi: Rect
    min_good_matches: int
    upscale: float = 1.0


@dataclass(frozen=True)
class Candidate:
    name: str
    category: str
    rect: Rect
    click: tuple[int, int]


@dataclass(frozen=True)
class FireControlDef:
    bar: Rect
    target_line_threshold: int
    fill_threshold: int
    release_lead_pixels: int
    max_hold_seconds: float


@dataclass(frozen=True)
class TimingControlDef:
    arrow_template_path: Path
    arrow_roi: Rect
    arrow_match_threshold: float
    arrow_mask_value_min: int
    arrow_mask_saturation_max: int
    bar: Rect
    target_brightness_threshold: int
    arrow_hit_margin_pixels: int
    min_press_interval_seconds: float
    target_change_pixels: int
    max_step_seconds: float
    signature_miss_frames: int


@dataclass(frozen=True)
class StepDef:
    name: str
    title: str
    signature: Signature
    action: str
    candidates: tuple[Candidate, ...]
    target_slots: Optional[tuple[Rect, ...]]
    required_categories: tuple[str, ...]
    advance_key: str
    wait_for: str
    transition_timeout_seconds: float
    fire_control: Optional[FireControlDef]
    timing_control: Optional[TimingControlDef]
    next_row_target_slots: Optional[tuple[Rect, ...]] = None


@dataclass(frozen=True)
class EndDef:
    signature: Optional[Signature]


@dataclass(frozen=True)
class EntryDef:
    title_signature: Signature
    start_button_signature: Signature
    click: tuple[int, int]
    start_button_alternatives: tuple[Signature, ...] = ()


@dataclass(frozen=True)
class MarkerSettings:
    right_inset: int
    top_offset: int
    width: int
    height: int
    min_p90: int
    click_confirm_timeout_seconds: float


@dataclass(frozen=True)
class AppConfig:
    root: Path
    baseline: tuple[int, int]
    countdown_seconds: float
    wait_for_first_step_seconds: float
    monitor_index: int
    aspect_tolerance: float
    poll_interval_seconds: float
    window: WindowSettings
    entry: EntryDef
    sift: SiftSettings
    target_slots: tuple[Rect, ...]
    target_min_good_matches: int
    target_min_margin: int
    target_upscale: float
    marker_settings: MarkerSettings
    steps: tuple[StepDef, ...]
    end: EndDef


def _as_float(mapping: dict[str, Any], key: str, default: float) -> float:
    value = mapping.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"配置项 {key} 必须是数字。") from exc


def _as_int(mapping: dict[str, Any], key: str, default: int) -> int:
    value = mapping.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"配置项 {key} 必须是整数。") from exc


def _ensure_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{label} 必须是对象。")
    return value


def _parse_signature(
    raw: dict[str, Any],
    name: str,
    root: Path,
    *,
    default_upscale: float = 1.0,
) -> Signature:
    template_value = raw.get("template")
    if not isinstance(template_value, str) or not template_value.strip():
        raise ConfigError(f"{name} 的 signature.template 不能为空。")
    template_path = (root / template_value).resolve()
    if not template_path.is_file():
        raise ConfigError(f"{name} 的特征模板不存在：{template_path}")
    roi_value = raw.get("roi", [0, 0, 2730, 1536])
    roi = Rect.from_value(roi_value, f"{name}.signature.roi")
    min_good = _as_int(raw, "min_good_matches", 30)
    if min_good <= 0:
        raise ConfigError(f"{name} 的 min_good_matches 必须大于 0。")
    upscale = _as_float(raw, "upscale", default_upscale)
    if upscale <= 0:
        raise ConfigError(f"{name} 的 upscale 必须大于 0。")
    return Signature(name, template_path, roi, min_good, upscale)


def load_config(config_path: str | Path) -> AppConfig:
    path = Path(config_path).resolve()
    if not path.is_file():
        raise ConfigError(f"配置文件不存在：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"无法读取配置文件 {path}：{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("配置文件根节点必须是对象。")

    root = path.parent
    baseline_value = raw.get("baseline_size", [2730, 1536])
    if not isinstance(baseline_value, (list, tuple)) or len(baseline_value) != 2:
        raise ConfigError("baseline_size 必须是 [width, height]。")
    baseline = (int(baseline_value[0]), int(baseline_value[1]))
    if baseline[0] <= 0 or baseline[1] <= 0:
        raise ConfigError("baseline_size 的宽高必须大于 0。")

    startup = _ensure_mapping(raw.get("startup", {}), "startup")
    capture = _ensure_mapping(raw.get("capture", {}), "capture")
    window_raw = _ensure_mapping(raw.get("window", {}), "window")
    sift_raw = _ensure_mapping(raw.get("sift", {}), "sift")

    countdown = _as_float(startup, "countdown_seconds", 3.0)
    first_step_timeout = _as_float(startup, "wait_for_first_step_seconds", 60.0)
    monitor_index = _as_int(capture, "monitor_index", 1)
    aspect_tolerance = _as_float(capture, "aspect_tolerance", 0.01)
    poll_interval = _as_float(capture, "poll_interval_seconds", 0.25)
    if countdown < 0:
        raise ConfigError("countdown_seconds 不能为负数。")
    if first_step_timeout <= 0:
        raise ConfigError("wait_for_first_step_seconds 必须大于 0。")
    if monitor_index < 1:
        raise ConfigError("monitor_index 从 1 开始（1 表示主显示器）。")
    if aspect_tolerance <= 0:
        raise ConfigError("aspect_tolerance 必须大于 0。")
    if poll_interval <= 0:
        raise ConfigError("poll_interval_seconds 必须大于 0。")

    process_name_prefix = str(
        window_raw.get("process_name_prefix", "SilverPalaceClient")
    ).strip()
    if not process_name_prefix:
        raise ConfigError("window.process_name_prefix 不能为空。")
    window_find_timeout = _as_float(window_raw, "find_timeout_seconds", 15.0)
    window_settle = _as_float(window_raw, "settle_seconds", 0.4)
    if window_find_timeout < 0 or window_settle < 0:
        raise ConfigError("window 下的时间参数不能为负数。")
    window = WindowSettings(
        process_name_prefix=process_name_prefix,
        find_timeout_seconds=window_find_timeout,
        settle_seconds=window_settle,
    )

    entry_raw = _ensure_mapping(raw.get("entry"), "entry")
    entry_title_raw = _ensure_mapping(entry_raw.get("title"), "entry.title")
    entry_button_raw = _ensure_mapping(
        entry_raw.get("start_button"), "entry.start_button"
    )
    entry_title = _parse_signature(entry_title_raw, "entry.title", root)
    entry_start_button = _parse_signature(
        entry_button_raw, "entry.start_button", root
    )
    button_alternatives_raw = entry_raw.get("start_button_alternatives", [])
    if not isinstance(button_alternatives_raw, list):
        raise ConfigError("entry.start_button_alternatives 必须是数组。")
    entry_start_button_alternatives = tuple(
        _parse_signature(
            _ensure_mapping(
                value,
                f"entry.start_button_alternatives[{index}]",
            ),
            f"entry.start_button_alternatives[{index}]",
            root,
        )
        for index, value in enumerate(button_alternatives_raw)
    )
    entry_click_raw = entry_raw.get("click")
    if not isinstance(entry_click_raw, (list, tuple)) or len(entry_click_raw) != 2:
        raise ConfigError("entry.click 必须是 [x, y]。")
    entry_click = (int(entry_click_raw[0]), int(entry_click_raw[1]))
    entry = EntryDef(
        entry_title,
        entry_start_button,
        entry_click,
        entry_start_button_alternatives,
    )

    sift = SiftSettings(
        nfeatures=_as_int(sift_raw, "nfeatures", 1000),
        contrast_threshold=_as_float(sift_raw, "contrast_threshold", 0.02),
        edge_threshold=_as_float(sift_raw, "edge_threshold", 10.0),
        ratio_test=_as_float(sift_raw, "ratio_test", 0.75),
    )
    if sift.nfeatures <= 0 or not (0 < sift.ratio_test < 1):
        raise ConfigError("sift 配置不合法。")

    slots_raw = raw.get("target_slots")
    if not isinstance(slots_raw, list) or not slots_raw:
        raise ConfigError("target_slots 必须是非空数组。")
    target_slots = tuple(
        Rect.from_value(value, f"target_slots[{index}]")
        for index, value in enumerate(slots_raw)
    )

    target_matching = _ensure_mapping(raw.get("target_matching", {}), "target_matching")
    target_min_good = _as_int(target_matching, "min_good_matches", 25)
    target_min_margin = _as_int(target_matching, "min_margin", 8)
    target_upscale = _as_float(target_matching, "upscale", 2.0)
    if target_min_good <= 0:
        raise ConfigError("target_matching.min_good_matches 必须大于 0。")
    if target_min_margin < 0:
        raise ConfigError("target_matching.min_margin 不能为负数。")
    if target_upscale <= 0:
        raise ConfigError("target_matching.upscale 必须大于 0。")

    marker_raw = _ensure_mapping(
        raw.get("selection_marker", {}), "selection_marker"
    )
    marker_settings = MarkerSettings(
        right_inset=_as_int(marker_raw, "right_inset", 52),
        top_offset=_as_int(marker_raw, "top_offset", 3),
        width=_as_int(marker_raw, "width", 48),
        height=_as_int(marker_raw, "height", 48),
        min_p90=_as_int(marker_raw, "min_p90", 190),
        click_confirm_timeout_seconds=_as_float(
            marker_raw, "click_confirm_timeout_seconds", 1.0
        ),
    )
    if (
        marker_settings.right_inset <= 0
        or marker_settings.top_offset < 0
        or marker_settings.width <= 0
        or marker_settings.height <= 0
    ):
        raise ConfigError("selection_marker 的区域参数必须是正数（top_offset 可为 0）。")
    if not (0 <= marker_settings.min_p90 <= 255):
        raise ConfigError("selection_marker.min_p90 必须在 0–255 之间。")
    if marker_settings.click_confirm_timeout_seconds <= 0:
        raise ConfigError(
            "selection_marker.click_confirm_timeout_seconds 必须大于 0。"
        )

    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ConfigError("steps 必须是非空数组。")
    steps: list[StepDef] = []
    seen_step_names: set[str] = set()
    for index, step_value in enumerate(steps_raw):
        step_raw = _ensure_mapping(step_value, f"steps[{index}]")
        name_value = step_raw.get("name")
        if not isinstance(name_value, str) or not name_value.strip():
            raise ConfigError(f"steps[{index}].name 不能为空。")
        name = name_value.strip()
        if name in seen_step_names:
            raise ConfigError(f"步骤名重复：{name}")
        seen_step_names.add(name)

        signature_raw = _ensure_mapping(step_raw.get("signature"), f"{name}.signature")
        signature = _parse_signature(signature_raw, name, root)
        action = str(step_raw.get("action", "advance_only")).strip()
        if action not in {
            "match_and_advance",
            "advance_only",
            "hold_to_target",
            "timed_press",
        }:
            raise ConfigError(
                f"{name}.action 只支持 match_and_advance、advance_only "
                "、hold_to_target 或 timed_press。"
            )

        candidates_raw = step_raw.get("candidates", [])
        if not isinstance(candidates_raw, list):
            raise ConfigError(f"{name}.candidates 必须是数组。")
        candidates: list[Candidate] = []
        seen_candidate_names: set[str] = set()
        for c_index, candidate_value in enumerate(candidates_raw):
            candidate_raw = _ensure_mapping(
                candidate_value, f"{name}.candidates[{c_index}]"
            )
            candidate_name = str(candidate_raw.get("name", "")).strip()
            category = str(candidate_raw.get("category", "")).strip()
            if not candidate_name or not category:
                raise ConfigError(
                    f"{name}.candidates[{c_index}] 的 name 和 category 不能为空。"
                )
            if candidate_name in seen_candidate_names:
                raise ConfigError(f"{name} 中候选名重复：{candidate_name}")
            seen_candidate_names.add(candidate_name)
            rect = Rect.from_value(
                candidate_raw.get("rect"), f"{name}.{candidate_name}.rect"
            )
            click_value = candidate_raw.get("click")
            if not isinstance(click_value, (list, tuple)) or len(click_value) != 2:
                raise ConfigError(
                    f"{name}.{candidate_name}.click 必须是 [x, y]。"
                )
            click = (int(click_value[0]), int(click_value[1]))
            candidates.append(Candidate(candidate_name, category, rect, click))

        target_slots_raw = step_raw.get("target_slots")
        if target_slots_raw is None:
            step_target_slots = None
        else:
            if not isinstance(target_slots_raw, list) or not target_slots_raw:
                raise ConfigError(f"{name}.target_slots 必须是非空数组。")
            step_target_slots = tuple(
                Rect.from_value(
                    value, f"{name}.target_slots[{slot_index}]"
                )
                for slot_index, value in enumerate(target_slots_raw)
            )
        next_row_slots_raw = step_raw.get("next_row_target_slots")
        if next_row_slots_raw is None:
            step_next_row_target_slots = None
        else:
            if not isinstance(next_row_slots_raw, list) or not next_row_slots_raw:
                raise ConfigError(
                    f"{name}.next_row_target_slots 必须是非空数组。"
                )
            step_next_row_target_slots = tuple(
                Rect.from_value(
                    value,
                    f"{name}.next_row_target_slots[{slot_index}]",
                )
                for slot_index, value in enumerate(next_row_slots_raw)
            )
        required_raw = step_raw.get("required_categories", [])
        if not isinstance(required_raw, list):
            raise ConfigError(f"{name}.required_categories 必须是数组。")
        required_categories = tuple(str(value).strip() for value in required_raw)
        known_categories = {candidate.category for candidate in candidates}
        for category in required_categories:
            if category not in known_categories:
                raise ConfigError(
                    f"{name}.required_categories 中的 {category!r} "
                    "没有对应的候选项。"
                )

        if action == "match_and_advance" and not candidates:
            raise ConfigError(f"{name} 使用 match_and_advance 时必须有候选。")
        fire_control: Optional[FireControlDef] = None
        if action == "hold_to_target":
            hold_raw = _ensure_mapping(
                step_raw.get("hold_control"), f"{name}.hold_control"
            )
            bar = Rect.from_value(hold_raw.get("bar"), f"{name}.hold_control.bar")
            target_line_threshold = _as_int(
                hold_raw, "target_line_threshold", 60
            )
            fill_threshold = _as_int(hold_raw, "fill_threshold", 90)
            release_lead_pixels = _as_int(
                hold_raw, "release_lead_pixels", 12
            )
            max_hold_seconds = _as_float(hold_raw, "max_hold_seconds", 5.0)
            if target_line_threshold <= 0:
                raise ConfigError(
                    f"{name}.hold_control.target_line_threshold 必须大于 0。"
                )
            if fill_threshold <= 0:
                raise ConfigError(
                    f"{name}.hold_control.fill_threshold 必须大于 0。"
                )
            if release_lead_pixels < 0:
                raise ConfigError(
                    f"{name}.hold_control.release_lead_pixels 不能为负数。"
                )
            if max_hold_seconds <= 0:
                raise ConfigError(
                    f"{name}.hold_control.max_hold_seconds 必须大于 0。"
                )
            fire_control = FireControlDef(
                bar=bar,
                target_line_threshold=target_line_threshold,
                fill_threshold=fill_threshold,
                release_lead_pixels=release_lead_pixels,
                max_hold_seconds=max_hold_seconds,
            )
        timing_control: Optional[TimingControlDef] = None
        if action == "timed_press":
            timing_raw = _ensure_mapping(
                step_raw.get("timing_control"), f"{name}.timing_control"
            )
            arrow_template_value = timing_raw.get("arrow_template")
            if (
                not isinstance(arrow_template_value, str)
                or not arrow_template_value.strip()
            ):
                raise ConfigError(
                    f"{name}.timing_control.arrow_template 不能为空。"
                )
            arrow_template_path = (root / arrow_template_value).resolve()
            if not arrow_template_path.is_file():
                raise ConfigError(
                    f"{name}.timing_control.arrow_template 不存在："
                    f"{arrow_template_path}"
                )
            arrow_roi = Rect.from_value(
                timing_raw.get("arrow_roi"), f"{name}.timing_control.arrow_roi"
            )
            bar = Rect.from_value(
                timing_raw.get("bar"), f"{name}.timing_control.bar"
            )
            arrow_match_threshold = _as_float(
                timing_raw, "arrow_match_threshold", 0.85
            )
            arrow_mask_value_min = _as_int(
                timing_raw, "arrow_mask_value_min", 165
            )
            arrow_mask_saturation_max = _as_int(
                timing_raw, "arrow_mask_saturation_max", 90
            )
            target_brightness_threshold = _as_int(
                timing_raw, "target_brightness_threshold", 175
            )
            arrow_hit_margin_pixels = _as_int(
                timing_raw, "arrow_hit_margin_pixels", 4
            )
            min_press_interval_seconds = _as_float(
                timing_raw, "min_press_interval_seconds", 0.12
            )
            target_change_pixels = _as_int(
                timing_raw, "target_change_pixels", 15
            )
            max_step_seconds = _as_float(
                timing_raw, "max_step_seconds", 60.0
            )
            signature_miss_frames = _as_int(
                timing_raw, "signature_miss_frames", 2
            )
            if not (0 < arrow_match_threshold <= 1):
                raise ConfigError(
                    f"{name}.timing_control.arrow_match_threshold "
                    "必须在 0–1 之间。"
                )
            for field_name, field_value in (
                ("arrow_mask_value_min", arrow_mask_value_min),
                ("arrow_mask_saturation_max", arrow_mask_saturation_max),
                ("target_brightness_threshold", target_brightness_threshold),
            ):
                if not (0 <= field_value <= 255):
                    raise ConfigError(
                        f"{name}.timing_control.{field_name} "
                        "必须在 0–255 之间。"
                    )
            if arrow_hit_margin_pixels < 0:
                raise ConfigError(
                    f"{name}.timing_control.arrow_hit_margin_pixels "
                    "不能为负数。"
                )
            if min_press_interval_seconds < 0:
                raise ConfigError(
                    f"{name}.timing_control.min_press_interval_seconds "
                    "不能为负数。"
                )
            if target_change_pixels < 0:
                raise ConfigError(
                    f"{name}.timing_control.target_change_pixels "
                    "不能为负数。"
                )
            if max_step_seconds <= 0:
                raise ConfigError(
                    f"{name}.timing_control.max_step_seconds 必须大于 0。"
                )
            if signature_miss_frames < 1:
                raise ConfigError(
                    f"{name}.timing_control.signature_miss_frames "
                    "必须至少为 1。"
                )
            timing_control = TimingControlDef(
                arrow_template_path=arrow_template_path,
                arrow_roi=arrow_roi,
                arrow_match_threshold=arrow_match_threshold,
                arrow_mask_value_min=arrow_mask_value_min,
                arrow_mask_saturation_max=arrow_mask_saturation_max,
                bar=bar,
                target_brightness_threshold=target_brightness_threshold,
                arrow_hit_margin_pixels=arrow_hit_margin_pixels,
                min_press_interval_seconds=min_press_interval_seconds,
                target_change_pixels=target_change_pixels,
                max_step_seconds=max_step_seconds,
                signature_miss_frames=signature_miss_frames,
            )

        advance_key = str(step_raw.get("advance_key", "space")).strip()
        if not advance_key:
            raise ConfigError(f"{name}.advance_key 不能为空。")
        wait_for = str(step_raw.get("wait_for", "end")).strip()
        if not wait_for:
            raise ConfigError(f"{name}.wait_for 不能为空。")
        transition_timeout = _as_float(
            step_raw, "transition_timeout_seconds", 20.0
        )
        if transition_timeout <= 0:
            raise ConfigError(f"{name}.transition_timeout_seconds 必须大于 0。")

        steps.append(
            StepDef(
                name=name,
                title=str(step_raw.get("title", name)),
                signature=signature,
                action=action,
                candidates=tuple(candidates),
                target_slots=step_target_slots,
                next_row_target_slots=step_next_row_target_slots,
                required_categories=required_categories,
                advance_key=advance_key,
                wait_for=wait_for,
                transition_timeout_seconds=transition_timeout,
                fire_control=fire_control,
                timing_control=timing_control,
            )
        )

    step_names = {step.name for step in steps}
    for step in steps:
        if step.wait_for != "end" and step.wait_for not in step_names:
            raise ConfigError(
                f"{step.name}.wait_for={step.wait_for!r} 不是已定义步骤或 'end'。"
            )

    end_raw = _ensure_mapping(raw.get("end", {}), "end")
    end_signature: Optional[Signature] = None
    end_template = end_raw.get("template")
    if end_template:
        end_signature = _parse_signature(end_raw, "end", root)
    end = EndDef(signature=end_signature)

    base_width, base_height = baseline
    for rect in target_slots:
        if rect.x + rect.w > base_width or rect.y + rect.h > base_height:
            raise ConfigError("target_slots 中有区域超出基准画面。")
    for step in steps:
        if (
            step.signature.roi.x + step.signature.roi.w > base_width
            or step.signature.roi.y + step.signature.roi.h > base_height
        ):
            raise ConfigError(f"{step.name} 的 signature.roi 超出基准画面。")
        if step.target_slots is not None:
            for rect in step.target_slots:
                if (
                    rect.x + rect.w > base_width
                    or rect.y + rect.h > base_height
                ):
                    raise ConfigError(
                        f"{step.name}.target_slots 中有区域超出基准画面。"
                    )
        if step.next_row_target_slots is not None:
            for rect in step.next_row_target_slots:
                if (
                    rect.x + rect.w > base_width
                    or rect.y + rect.h > base_height
                ):
                    raise ConfigError(
                        f"{step.name}.next_row_target_slots 中有区域超出"
                        "基准画面。"
                    )
        if step.fire_control is not None:
            bar = step.fire_control.bar
            if bar.x + bar.w > base_width or bar.y + bar.h > base_height:
                raise ConfigError(
                    f"{step.name}.hold_control.bar 超出基准画面。"
                )
        if step.timing_control is not None:
            timing = step.timing_control
            for label, rect in (
                ("arrow_roi", timing.arrow_roi),
                ("bar", timing.bar),
            ):
                if rect.x + rect.w > base_width or rect.y + rect.h > base_height:
                    raise ConfigError(
                        f"{step.name}.timing_control.{label} 超出基准画面。"
                    )
        for candidate in step.candidates:
            if (
                candidate.rect.x + candidate.rect.w > base_width
                or candidate.rect.y + candidate.rect.h > base_height
            ):
                raise ConfigError(
                    f"{step.name}.{candidate.name}.rect 超出基准画面。"
                )
            if not (0 <= candidate.click[0] < base_width):
                raise ConfigError(f"{step.name}.{candidate.name}.click 的 x 越界。")
            if not (0 <= candidate.click[1] < base_height):
                raise ConfigError(f"{step.name}.{candidate.name}.click 的 y 越界。")
            marker_x = (
                candidate.rect.x
                + candidate.rect.w
                - marker_settings.right_inset
            )
            marker_y = candidate.rect.y + marker_settings.top_offset
            if (
                marker_x < candidate.rect.x
                or marker_y < candidate.rect.y
                or marker_x + marker_settings.width
                > candidate.rect.x + candidate.rect.w
                or marker_y + marker_settings.height
                > candidate.rect.y + candidate.rect.h
            ):
                raise ConfigError(
                    f"{step.name}.{candidate.name} 的选中标记区域超出候选卡片。"
                )
    if end.signature is not None:
        roi = end.signature.roi
        if roi.x + roi.w > base_width or roi.y + roi.h > base_height:
            raise ConfigError("end.signature.roi 超出基准画面。")
    for signature in (
        entry.title_signature,
        entry.start_button_signature,
        *entry.start_button_alternatives,
    ):
        roi = signature.roi
        if roi.x + roi.w > base_width or roi.y + roi.h > base_height:
            raise ConfigError(f"{signature.name}.roi 超出基准画面。")
    if not (0 <= entry.click[0] < base_width and 0 <= entry.click[1] < base_height):
        raise ConfigError("entry.click 超出基准画面。")

    return AppConfig(
        root=root,
        baseline=baseline,
        countdown_seconds=countdown,
        wait_for_first_step_seconds=first_step_timeout,
        monitor_index=monitor_index,
        aspect_tolerance=aspect_tolerance,
        poll_interval_seconds=poll_interval,
        window=window,
        entry=entry,
        sift=sift,
        target_slots=target_slots,
        target_min_good_matches=target_min_good,
        target_min_margin=target_min_margin,
        target_upscale=target_upscale,
        marker_settings=marker_settings,
        steps=tuple(steps),
        end=end,
    )


# ---------------------------------------------------------------------------
# 特征匹配与分析
# ---------------------------------------------------------------------------


class FeatureMatcher:
    def __init__(self, settings: SiftSettings) -> None:
        self.settings = settings
        self.sift = cv2.SIFT_create(
            nfeatures=settings.nfeatures,
            contrastThreshold=settings.contrast_threshold,
            edgeThreshold=settings.edge_threshold,
        )
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)

    def descriptors(self, gray: np.ndarray, upscale: float = 1.0) -> Optional[np.ndarray]:
        if upscale != 1.0:
            gray = cv2.resize(
                gray,
                None,
                fx=upscale,
                fy=upscale,
                interpolation=cv2.INTER_CUBIC,
            )
        _, descriptor = self.sift.detectAndCompute(gray, None)
        return descriptor

    def good_matches(self, target: Optional[np.ndarray], frame: Optional[np.ndarray]) -> int:
        if (
            target is None
            or frame is None
            or len(target) < 2
            or len(frame) < 2
        ):
            return 0
        try:
            pairs = self.matcher.knnMatch(target, frame, k=2)
        except cv2.error:
            return 0
        return sum(
            1
            for pair in pairs
            if len(pair) == 2
            and pair[0].distance < self.settings.ratio_test * pair[1].distance
        )


@dataclass(frozen=True)
class TargetMatch:
    slot_index: int
    candidate_index: int
    candidate: Candidate
    good_matches: int
    runner_up_matches: int


@dataclass(frozen=True)
class RecordedOrderRow:
    """Step1 识别时记录的一整行图标（不只是当前步骤能匹配到的目标）。"""

    source_step: str
    icons: tuple[tuple[int, int, Optional[np.ndarray]], ...]


@dataclass(frozen=True)
class Observation:
    step: Optional[StepDef]
    step_scores: dict[str, int]
    end_score: int
    is_end: bool
    target_matches: tuple[TargetMatch, ...] = ()
    marker_states: tuple[bool, ...] = ()

    def missing_required_categories(self) -> tuple[str, ...]:
        if self.step is None:
            return ()
        matched = {match.candidate.category for match in self.target_matches}
        return tuple(
            category
            for category in self.step.required_categories
            if category not in matched
        )

    @property
    def clicks(self) -> tuple[tuple[int, int], ...]:
        return tuple(match.candidate.click for match in self.target_matches)


@dataclass(frozen=True)
class EntryObservation:
    title_matches: int
    button_matches: int
    title_ok: bool
    button_ok: bool

    @property
    def is_menu(self) -> bool:
        return self.title_ok and self.button_ok


class Analyzer:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.matcher = FeatureMatcher(config.sift)
        self._step_descriptors: dict[str, np.ndarray] = {}
        for step in config.steps:
            descriptor = self._load_signature(step.signature)
            self._step_descriptors[step.name] = descriptor
        self._entry_title_descriptor = self._load_signature(
            config.entry.title_signature
        )
        self._entry_button_descriptors: tuple[
            tuple[Signature, np.ndarray], ...
        ] = (
            (
                config.entry.start_button_signature,
                self._load_signature(config.entry.start_button_signature),
            ),
            *(
                (signature, self._load_signature(signature))
                for signature in config.entry.start_button_alternatives
            ),
        )
        self._candidate_descriptors: dict[
            str, tuple[Optional[np.ndarray], ...]
        ] = {}
        self._recorded_order_row: Optional[RecordedOrderRow] = None
        self._arrow_templates: dict[Path, tuple[np.ndarray, np.ndarray]] = {}
        self._step_frame_cache: dict[
            Rect, tuple[np.ndarray, Optional[np.ndarray]]
        ] = {}
        self._end_descriptor: Optional[np.ndarray] = None
        if config.end.signature is not None:
            self._end_descriptor = self._load_signature(config.end.signature)
        for step in config.steps:
            if step.timing_control is not None:
                self._get_arrow_template(step.timing_control)

    def _load_signature(self, signature: Signature) -> np.ndarray:
        image = imread_gray(signature.template_path)
        descriptor = self.matcher.descriptors(image, signature.upscale)
        if descriptor is None:
            raise ConfigError(f"特征模板没有可用特征点：{signature.template_path}")
        return descriptor

    def analyze(
        self,
        frame: np.ndarray,
        *,
        skip_actions_for_step: Optional[str] = None,
    ) -> Observation:
        expected = (self.config.baseline[1], self.config.baseline[0])
        if frame.shape[:2] != expected:
            raise BotError(
                f"分析画面尺寸应为 {self.config.baseline[0]}x"
                f"{self.config.baseline[1]}，实际为 {frame.shape[1]}x{frame.shape[0]}。"
            )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # 先判断步骤；步骤画面不会同时是结算画面，只有没有步骤时才做
        # 结束特征识别，避免在每次循环里重复付出这部分匹配成本。
        step, step_scores = self._detect_step(gray)
        end_score = 0
        is_end = False
        if (
            step is None
            and self._end_descriptor is not None
            and self.config.end.signature is not None
        ):
            end_gray = self.config.end.signature.roi.crop(gray)
            end_frame_descriptor = self.matcher.descriptors(end_gray)
            end_score = self.matcher.good_matches(
                self._end_descriptor, end_frame_descriptor
            )
            is_end = (
                end_score >= self.config.end.signature.min_good_matches
            )

        target_matches: tuple[TargetMatch, ...] = ()
        marker_states: tuple[bool, ...] = ()
        if (
            step is not None
            and step.action == "match_and_advance"
            and not is_end
            and step.name != skip_actions_for_step
        ):
            candidate_descriptors = self._get_candidate_descriptors(gray, step)
            marker_states = self._marker_states(gray, step)
            recorded_row = self._recorded_order_row
            if (
                recorded_row is not None
                and recorded_row.source_step != step.name
            ):
                target_matches = self._match_recorded_targets(
                    step, candidate_descriptors
                )
            else:
                target_matches = self._match_targets(
                    gray, step, candidate_descriptors
                )
            if target_matches:
                self._remember_candidate_descriptors(
                    step, candidate_descriptors
                )

        return Observation(
            step=step,
            step_scores=step_scores,
            end_score=end_score,
            is_end=is_end,
            target_matches=target_matches,
            marker_states=marker_states,
        )

    def detect_entry(self, frame: np.ndarray) -> EntryObservation:
        expected = (self.config.baseline[1], self.config.baseline[0])
        if frame.shape[:2] != expected:
            raise BotError(
                f"分析画面尺寸应为 {self.config.baseline[0]}x"
                f"{self.config.baseline[1]}，实际为 {frame.shape[1]}x{frame.shape[0]}。"
            )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        def score(signature: Signature, descriptor: np.ndarray) -> int:
            frame_descriptor = self.matcher.descriptors(
                signature.roi.crop(gray)
            )
            return self.matcher.good_matches(descriptor, frame_descriptor)

        title_score = score(
            self.config.entry.title_signature, self._entry_title_descriptor
        )
        button_results = tuple(
            (signature, score(signature, descriptor))
            for signature, descriptor in self._entry_button_descriptors
        )
        button_scores = tuple(
            button_score for _, button_score in button_results
        )
        button_score = max(button_scores, default=0)
        return EntryObservation(
            title_matches=title_score,
            button_matches=button_score,
            title_ok=title_score
            >= self.config.entry.title_signature.min_good_matches,
            button_ok=any(
                button_score >= signature.min_good_matches
                for signature, button_score in button_results
            ),
        )

    def _detect_step(self, gray: np.ndarray) -> tuple[Optional[StepDef], dict[str, int]]:
        frame_descriptors: dict[Rect, Optional[np.ndarray]] = {}
        scores: dict[str, int] = {}
        selected: Optional[StepDef] = None
        selected_score = 0
        for step in self.config.steps:
            roi = step.signature.roi
            if roi not in frame_descriptors:
                frame_descriptors[roi] = self._step_frame_descriptor(gray, roi)
            score = self.matcher.good_matches(
                self._step_descriptors[step.name], frame_descriptors[roi]
            )
            scores[step.name] = score
            if score >= step.signature.min_good_matches and score > selected_score:
                selected = step
                selected_score = score
        return selected, scores

    def _step_frame_descriptor(
        self,
        gray: np.ndarray,
        roi: Rect,
    ) -> Optional[np.ndarray]:
        crop = roi.crop(gray)
        cached = self._step_frame_cache.get(roi)
        if cached is not None and np.array_equal(cached[0], crop):
            return cached[1]
        descriptor = self.matcher.descriptors(crop)
        self._step_frame_cache[roi] = (crop.copy(), descriptor)
        return descriptor

    def _get_candidate_descriptors(
        self,
        gray: np.ndarray,
        step: StepDef,
    ) -> tuple[Optional[np.ndarray], ...]:
        cached = self._candidate_descriptors.get(step.name)
        if cached is not None:
            return cached
        return tuple(
            self.matcher.descriptors(
                candidate.rect.crop(gray),
                upscale=self.config.target_upscale,
            )
            for candidate in step.candidates
        )

    def _remember_candidate_descriptors(
        self,
        step: StepDef,
        candidate_descriptors: tuple[Optional[np.ndarray], ...],
    ) -> None:
        if all(descriptor is not None for descriptor in candidate_descriptors):
            # 只有至少匹配成功一次后才缓存，避免把过渡动画里尚未完整
            # 渲染的候选卡片当成稳定特征。
            self._candidate_descriptors[step.name] = candidate_descriptors

    def marker_rect(self, candidate: Candidate) -> Rect:
        settings = self.config.marker_settings
        return Rect(
            candidate.rect.x + candidate.rect.w - settings.right_inset,
            candidate.rect.y + settings.top_offset,
            settings.width,
            settings.height,
        )

    def _marker_states(
        self,
        gray: np.ndarray,
        step: StepDef,
    ) -> tuple[bool, ...]:
        """选中标记：读取右侧候选的圆点或方框是否点亮。"""

        states: list[bool] = []
        for candidate in step.candidates:
            crop = self.marker_rect(candidate).crop(gray)
            states.append(self.marker_lit(crop))
        return tuple(states)

    def marker_lit(self, gray_crop: np.ndarray) -> bool:
        if gray_crop.size == 0:
            return False
        p90 = float(np.percentile(gray_crop, 90))
        return p90 >= self.config.marker_settings.min_p90

    def detect_fire_target_y(
        self,
        frame: np.ndarray,
        control: FireControlDef,
    ) -> Optional[int]:
        """精确火候线：在空的火候条中找出最亮的一段横线。"""

        bar = control.bar
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        rows = gray[bar.y : bar.y + bar.h, bar.x : bar.x + bar.w].mean(axis=1)
        above = rows >= control.target_line_threshold
        best_peak = -1.0
        best_y: Optional[int] = None
        index = 0
        while index < len(above):
            if not above[index]:
                index += 1
                continue
            end = index
            while end < len(above) and above[end]:
                end += 1
            peak_index = index + int(np.argmax(rows[index:end]))
            peak = float(rows[peak_index])
            if peak > best_peak:
                best_peak = peak
                best_y = bar.y + peak_index
            index = end
        return best_y

    def detect_fire_fill_top(
        self,
        bar_frame: np.ndarray,
        control: FireControlDef,
    ) -> Optional[int]:
        """火候条：从底部向上找连续填充区域的最高行。"""

        gray = cv2.cvtColor(bar_frame, cv2.COLOR_BGR2GRAY)
        rows = gray.mean(axis=1)
        if rows.size == 0 or rows[-1] < control.fill_threshold:
            return None
        index = rows.size - 1
        while index >= 0 and rows[index] >= control.fill_threshold:
            index -= 1
        return control.bar.y + index + 1

    def _get_arrow_template(
        self,
        control: TimingControlDef,
    ) -> tuple[np.ndarray, np.ndarray]:
        cached = self._arrow_templates.get(control.arrow_template_path)
        if cached is not None:
            return cached
        template_bgr = imread_color(control.arrow_template_path)
        if (
            template_bgr.shape[1] > control.arrow_roi.w
            or template_bgr.shape[0] > control.arrow_roi.h
        ):
            raise ConfigError(
                "Step4 的箭头模板大于 arrow_roi："
                f"{control.arrow_template_path}"
            )
        hsv = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2HSV)
        mask = (
            (hsv[:, :, 2] > control.arrow_mask_value_min)
            & (hsv[:, :, 1] < control.arrow_mask_saturation_max)
        ).astype(np.uint8) * 255
        if not mask.any():
            raise ConfigError(
                "Step4 的箭头模板没有符合亮度/饱和度阈值的像素："
                f"{control.arrow_template_path}"
            )
        template_gray = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2GRAY)
        result = (template_gray, mask)
        self._arrow_templates[control.arrow_template_path] = result
        return result

    def step_signature_score(self, step: StepDef, crop_bgr: np.ndarray) -> int:
        """Step4 的步骤特征：用底部右侧牛奶打发图标判断当前步骤。"""

        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        frame_descriptor = self.matcher.descriptors(gray)
        return self.matcher.good_matches(
            self._step_descriptors[step.name], frame_descriptor
        )

    def detect_step4_arrow_y(
        self,
        arrow_frame: np.ndarray,
        control: TimingControlDef,
    ) -> Optional[int]:
        """箭头：在打发条左侧自动上下移动的白色标记。"""

        template_gray, mask = self._get_arrow_template(control)
        gray = cv2.cvtColor(arrow_frame, cv2.COLOR_BGR2GRAY)
        try:
            result = cv2.matchTemplate(
                gray,
                template_gray,
                cv2.TM_CCORR_NORMED,
                mask=mask,
            )
        except cv2.error:
            return None
        _, score, _, location = cv2.minMaxLoc(result)
        if score < control.arrow_match_threshold:
            return None
        return (
            control.arrow_roi.y
            + location[1]
            + template_gray.shape[0] // 2
        )

    def detect_step4_color_block(
        self,
        bar_frame: np.ndarray,
        control: TimingControlDef,
    ) -> Optional[tuple[int, int]]:
        """色块：打发条内部随机位置的亮色目标区域。"""

        gray = cv2.cvtColor(bar_frame, cv2.COLOR_BGR2GRAY)
        rows = gray.mean(axis=1)
        rows_above = rows >= control.target_brightness_threshold
        groups: list[tuple[int, int]] = []
        start: Optional[int] = None
        for index, above in enumerate(rows_above):
            if above and start is None:
                start = index
            elif not above and start is not None:
                if index - start >= 10:
                    groups.append((start, index - 1))
                start = None
        if start is not None and len(rows_above) - start >= 10:
            groups.append((start, len(rows_above) - 1))
        if not groups:
            return None
        group_start, group_end = max(groups, key=lambda group: group[1] - group[0])
        return control.bar.y + group_start, control.bar.y + group_end

    def _match_targets(
        self,
        gray: np.ndarray,
        step: StepDef,
        candidate_descriptors: tuple[Optional[np.ndarray], ...],
        target_slots_override: Optional[tuple[Rect, ...]] = None,
    ) -> tuple[TargetMatch, ...]:
        if target_slots_override is not None:
            target_slots = target_slots_override
        else:
            target_slots = (
                step.target_slots
                if step.target_slots is not None
                else self.config.target_slots
            )
        if not target_slots:
            return ()

        target_descriptors = tuple(
            (
                slot_index,
                self.matcher.descriptors(
                    slot.crop(gray), upscale=self.config.target_upscale
                ),
            )
            for slot_index, slot in enumerate(target_slots)
        )
        return self._match_target_descriptors(
            step, candidate_descriptors, target_descriptors
        )

    def _match_target_descriptors(
        self,
        step: StepDef,
        candidate_descriptors: tuple[Optional[np.ndarray], ...],
        target_descriptors: Sequence[
            tuple[int, Optional[np.ndarray]]
        ],
    ) -> tuple[TargetMatch, ...]:
        best_by_candidate: dict[int, TargetMatch] = {}
        for slot_index, target_descriptor in target_descriptors:
            if target_descriptor is None or len(target_descriptor) < 2:
                continue
            scored: list[tuple[int, int]] = []
            for candidate_index, candidate_descriptor in enumerate(candidate_descriptors):
                score = self.matcher.good_matches(
                    target_descriptor, candidate_descriptor
                )
                scored.append((score, candidate_index))
            if not scored:
                continue
            scored.sort(reverse=True)
            best_score, best_index = scored[0]
            runner_up = scored[1][0] if len(scored) > 1 else 0
            if best_score < self.config.target_min_good_matches:
                continue
            if best_score - runner_up < self.config.target_min_margin:
                continue
            candidate = step.candidates[best_index]
            existing = best_by_candidate.get(best_index)
            if existing is not None and existing.good_matches >= best_score:
                continue
            best_by_candidate[best_index] = TargetMatch(
                slot_index=slot_index,
                candidate_index=best_index,
                candidate=candidate,
                good_matches=best_score,
                runner_up_matches=runner_up,
            )

        matches = sorted(
            best_by_candidate.values(),
            key=lambda match: (match.slot_index, match.candidate_index),
        )
        return tuple(matches)

    def record_order_row(
        self,
        frame: np.ndarray,
        source_step: str,
        target_slots: Sequence[Rect],
    ) -> int:
        """记录当前订单行全部图标槽位的特征，供后续步骤直接取目标。"""

        expected = (self.config.baseline[1], self.config.baseline[0])
        if frame.shape[:2] != expected:
            raise BotError(
                f"分析画面尺寸应为 {self.config.baseline[0]}x"
                f"{self.config.baseline[1]}，实际为 {frame.shape[1]}x"
                f"{frame.shape[0]}。"
            )
        if not target_slots:
            self._recorded_order_row = None
            return 0
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        icons = tuple(
            (
                slot_index,
                slot.x,
                self.matcher.descriptors(
                    slot.crop(gray), upscale=self.config.target_upscale
                ),
            )
            for slot_index, slot in enumerate(target_slots)
        )
        self._recorded_order_row = RecordedOrderRow(source_step, icons)
        return sum(
            1 for _, _, descriptor in icons if descriptor is not None
        )

    def clear_recorded_order_row(self) -> None:
        self._recorded_order_row = None

    def _match_recorded_targets(
        self,
        step: StepDef,
        candidate_descriptors: tuple[Optional[np.ndarray], ...],
    ) -> tuple[TargetMatch, ...]:
        recorded = self._recorded_order_row
        if recorded is None:
            return ()
        target_slots = (
            step.target_slots
            if step.target_slots is not None
            else self.config.target_slots
        )
        if not target_slots:
            return ()
        # 记录时保存整行图标；取用时只按当前步骤的目标槽位列取，
        # 避免把咖啡豆等非当前步骤图标误当成 Step2 目标。
        descriptors_by_x = {
            x: descriptor for _, x, descriptor in recorded.icons
        }
        target_descriptors = tuple(
            (slot_index, descriptors_by_x.get(slot.x))
            for slot_index, slot in enumerate(target_slots)
        )
        return self._match_target_descriptors(
            step, candidate_descriptors, target_descriptors
        )

    def match_next_row_targets(
        self,
        frame: np.ndarray,
        step: StepDef,
    ) -> tuple[TargetMatch, ...]:
        """行移除过渡中，按下一行目标槽位提前匹配排队订单。"""

        if step.next_row_target_slots is None:
            return ()
        expected = (self.config.baseline[1], self.config.baseline[0])
        if frame.shape[:2] != expected:
            raise BotError(
                f"分析画面尺寸应为 {self.config.baseline[0]}x"
                f"{self.config.baseline[1]}，实际为 {frame.shape[1]}x"
                f"{frame.shape[0]}。"
            )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        candidate_descriptors = self._get_candidate_descriptors(gray, step)
        matches = self._match_targets(
            gray,
            step,
            candidate_descriptors,
            target_slots_override=step.next_row_target_slots,
        )
        if matches:
            self._remember_candidate_descriptors(step, candidate_descriptors)
        return matches


# ---------------------------------------------------------------------------
# 屏幕捕获与输入
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 业务状态机
# ---------------------------------------------------------------------------


class CoffeeBot:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.analyzer = Analyzer(config)
        self.screen: Any = None
        self.input: Any = None

    def analyze_image(self, image_path: str | Path) -> Observation:
        frame = imread_color(Path(image_path))
        frame = normalize_frame(
            frame, self.config.baseline, self.config.aspect_tolerance
        )
        return self.analyzer.analyze(frame)

    def analyze_frame(self, frame: np.ndarray) -> Observation:
        frame = normalize_frame(
            frame, self.config.baseline, self.config.aspect_tolerance
        )
        return self.analyzer.analyze(frame)

    def _enter_from_menu(self) -> None:
        """入口检查只在启动时执行：在“咖啡工坊菜单”中点击“开始制作”。"""

        assert self.screen is not None
        assert self.input is not None
        frame = self.screen.grab()
        observation = self.analyzer.analyze(frame)
        entry = self.analyzer.detect_entry(frame)
        log.info(
            "入口检查：“咖啡工坊”标题匹配 %d，“开始制作”按钮匹配 %d。",
            entry.title_matches,
            entry.button_matches,
        )

        if observation.is_end:
            log.info("启动时已处于结束画面，交给主循环结束。")
            return
        if entry.is_menu:
            log.info(
                "检测到“咖啡工坊菜单”，点击“开始制作”按钮：%s",
                self.config.entry.click,
            )
            self.input.click(self.config.entry.click)
            return
        if observation.step is not None:
            log.info(
                "启动时已处于 %s，跳过“开始制作”。", observation.step.name
            )
            return
        if entry.title_ok and not entry.button_ok:
            raise BotError(
                "检测到“咖啡工坊”标题，但没有识别到“开始制作”按钮；"
                "脚本已结束，不执行下一步。"
            )
        raise BotError(
            "未检测到左上角“咖啡工坊”标题，当前不在“咖啡工坊菜单”或制作流程中；"
            "脚本已结束，不执行下一步。"
        )

    def _run_session(self) -> int:
        assert self.screen is not None
        config = self.config
        advanced_step: Optional[str] = None
        last_seen_step: Optional[str] = None
        clicked_step: Optional[str] = None
        clicked_indices: set[int] = set()
        clicked_at: dict[int, float] = {}
        click_retries: dict[int, int] = {}
        click_retry_delay_seconds = 0.5
        max_click_retries = 2
        deadline = time.monotonic() + config.wait_for_first_step_seconds
        round_number = 0
        step1_name = config.steps[0].name
        early_step1_until = 0.0
        early_step1_window_seconds = 2.0
        recorded_round = -1
        if config.end.signature is None:
            log.warning(
                "未配置结束特征模板：无法自动识别结算界面；"
                "循环只能靠 Esc 停止，异常画面超时会报错。"
            )

        while True:
            if esc_pressed():
                raise AbortRequested("检测到 Esc，已中止。")
            frame = self.screen.grab()
            observation = self.analyzer.analyze(
                frame,
                skip_actions_for_step=advanced_step,
            )
            now = time.monotonic()

            if observation.is_end:
                log.info(
                    "检测到结束特征（匹配 %d），自动结束。", observation.end_score
                )
                return 0

            detected = observation.step
            if detected is None:
                if now >= deadline:
                    if advanced_step is None:
                        raise BotError(
                            "启动超时：没有识别到任何步骤。请确认游戏已进入 "
                            "Step1/Step2、画面为 16:9 全屏且保持前台。"
                        )
                    raise BotError(
                        f"步骤切换超时：当前仍未识别到下一轮/结束特征"
                        f"（上一已推进步骤：{advanced_step}）。"
                    )
                continue

            if detected.name != last_seen_step:
                last_seen_step = detected.name
                if detected.name == step1_name:
                    round_number += 1
                    self.analyzer.clear_recorded_order_row()
                    recorded_round = -1
                    log.info("开始第 %d 轮循环。", round_number)
                    if (
                        round_number > 1
                        and detected.next_row_target_slots is not None
                    ):
                        early_step1_until = (
                            now + early_step1_window_seconds
                        )
                else:
                    early_step1_until = 0.0
                log.info(
                    "识别到 %s（%s）；步骤匹配分数：%s",
                    detected.name,
                    detected.title,
                    observation.step_scores,
                )

            if detected.name == advanced_step:
                if now >= deadline:
                    raise BotError(
                        f"步骤切换超时：当前仍停留在 {detected.name}。"
                        "可能原因：画面未进入下一步、游戏失去焦点、"
                        "Space 未生效，或出现了尚未配置的新步骤。"
                    )
                continue

            if detected.name != clicked_step:
                clicked_step = detected.name
                clicked_indices.clear()
                clicked_at.clear()
                click_retries.clear()
                deadline = now + max(detected.transition_timeout_seconds, 10.0)

            if detected.action == "hold_to_target":
                if self._run_hold_step(detected, frame):
                    clicked_indices.clear()
                    clicked_at.clear()
                    click_retries.clear()
                    advanced_step = detected.name
                    deadline = (
                        time.monotonic()
                        + detected.transition_timeout_seconds
                    )
                elif now >= deadline:
                    raise BotError(
                        f"{detected.name} 火候控制超时：未识别到可开始按住的火候条。"
                    )
                continue

            if detected.action == "timed_press":
                if self._run_timing_step(detected):
                    clicked_indices.clear()
                    clicked_at.clear()
                    click_retries.clear()
                    advanced_step = detected.name
                    deadline = (
                        time.monotonic()
                        + detected.transition_timeout_seconds
                    )
                continue

            if detected.action == "advance_only":
                self._advance(detected)
                clicked_indices.clear()
                clicked_at.clear()
                click_retries.clear()
                advanced_step = detected.name
                deadline = time.monotonic() + detected.transition_timeout_seconds
                continue
            if detected.action != "match_and_advance":
                raise BotError(f"未知的步骤动作：{detected.action}")

            if detected.name == step1_name:
                next_row_used = False
                normal_missing = observation.missing_required_categories()
                if normal_missing and now <= early_step1_until:
                    next_row_matches = (
                        self.analyzer.match_next_row_targets(frame, detected)
                    )
                    if next_row_matches:
                        observation = replace(
                            observation,
                            target_matches=next_row_matches,
                        )
                        next_row_used = True
                        log.info(
                            "Step1 行移除过渡：提前匹配下一行目标：%s。",
                            "，".join(
                                f"槽位{match.slot_index + 1}→"
                                f"{match.candidate.name}"
                                f"({match.candidate.category}, "
                                f"{match.good_matches}分)"
                                for match in next_row_matches
                            ),
                        )
                elif not normal_missing:
                    early_step1_until = 0.0
                if (
                    recorded_round != round_number
                    and not observation.missing_required_categories()
                ):
                    record_slots = (
                        detected.next_row_target_slots
                        if next_row_used
                        else (
                            detected.target_slots
                            if detected.target_slots is not None
                            else config.target_slots
                        )
                    )
                    if record_slots:
                        recorded_count = self.analyzer.record_order_row(
                            frame,
                            detected.name,
                            record_slots,
                        )
                        recorded_round = round_number
                        log.info(
                            "Step1 识别队列：记录当前订单整行图标，"
                            "%d/%d 个图标槽位有特征（%s）。",
                            recorded_count,
                            len(record_slots),
                            "第二行" if next_row_used else "第一行",
                        )

            missing = observation.missing_required_categories()
            if missing:
                if now >= deadline:
                    raise BotError(
                        f"{detected.name} 等待必需目标超时："
                        f"缺少 {'、'.join(missing)}。"
                    )
                # 必需目标仍未出现；行移除过渡的提前匹配已在上面尝试。
                continue

            if observation.target_matches:
                unselected = tuple(
                    match
                    for match in observation.target_matches
                    if not observation.marker_states[match.candidate_index]
                )
                if unselected:
                    for match in unselected:
                        idx = match.candidate_index
                        if (
                            idx in clicked_indices
                            and now - clicked_at.get(idx, 0.0)
                            >= click_retry_delay_seconds
                            and click_retries.get(idx, 0) < max_click_retries
                        ):
                            clicked_indices.discard(idx)
                            click_retries[idx] = click_retries.get(idx, 0) + 1
                            log.warning(
                                "%s 的 %s 点击后 %.1f 秒仍未点亮，准备第 %d/%d 次重试。",
                                detected.name,
                                match.candidate.name,
                                now - clicked_at.get(idx, now),
                                click_retries[idx],
                                max_click_retries,
                            )
                    clickable = tuple(
                        match
                        for match in unselected
                        if match.candidate_index not in clicked_indices
                    )
                    if clickable:
                        self._click_targets(clickable)
                        click_time = time.monotonic()
                        for match in clickable:
                            clicked_indices.add(match.candidate_index)
                            clicked_at[match.candidate_index] = click_time
                        if self._wait_for_target_markers(
                            observation.target_matches,
                            config.marker_settings.click_confirm_timeout_seconds,
                        ):
                            log.info(
                                "%s 的目标标记已点亮（快速轮询），立即推进。",
                                detected.name,
                            )
                            self._advance(detected)
                            clicked_indices.clear()
                            clicked_at.clear()
                            click_retries.clear()
                            advanced_step = detected.name
                            deadline = (
                                time.monotonic()
                                + detected.transition_timeout_seconds
                            )
                        else:
                            log.warning(
                                "快速轮询未在 %.1f 秒内确认标记，"
                                "回到完整识别。",
                                config.marker_settings.click_confirm_timeout_seconds,
                            )
                    elif now >= deadline:
                        raise BotError(
                            f"{detected.name} 点击超时：候选目标仍未点亮"
                            f"（{'、'.join(m.candidate.name for m in unselected)}）。"
                        )
                    continue
                log.info(
                    "%s 的目标选中标记都已点亮，准备推进。",
                    detected.name,
                )
                self._advance(detected)
                clicked_indices.clear()
                clicked_at.clear()
                click_retries.clear()
                advanced_step = detected.name
                deadline = time.monotonic() + detected.transition_timeout_seconds
                continue

            # 没有必需目标、也没有任何匹配目标：沿用可直接跳过的规则。
            log.info(
                "%s 没有匹配到目标，按 %s 跳过。",
                detected.name,
                detected.advance_key,
            )
            self._advance(detected)
            clicked_indices.clear()
            clicked_at.clear()
            click_retries.clear()
            advanced_step = detected.name
            deadline = time.monotonic() + detected.transition_timeout_seconds

    def _click_targets(self, matches: tuple[TargetMatch, ...]) -> None:
        assert self.input is not None
        log.info(
            "目标匹配：%s",
            "，".join(
                f"槽位{match.slot_index + 1}→{match.candidate.name}"
                f"({match.candidate.category}, {match.good_matches}分)"
                for match in matches
            ),
        )
        for match in matches:
            log.info(
                "点击未选中的 %s（%s）：%s",
                match.candidate.name,
                match.candidate.category,
                match.candidate.click,
            )
            self.input.click(match.candidate.click)
        log.info(
            "已发送点击，等待选中标记点亮；本次步骤内不会重复点击同一候选。"
        )

    def _wait_for_target_markers(
        self,
        matches: tuple[TargetMatch, ...],
        timeout_seconds: float,
    ) -> bool:
        """点击后只轮询目标标记区域；全部点亮时立即返回。"""

        assert self.screen is not None
        if not matches:
            return False
        rects = tuple(
            self.analyzer.marker_rect(match.candidate) for match in matches
        )
        deadline = time.monotonic() + timeout_seconds
        while True:
            if esc_pressed():
                raise AbortRequested("检测到 Esc，已中止。")
            crops = self.screen.grab_regions(rects)
            all_lit = True
            for crop in crops:
                gray = (
                    crop
                    if crop.ndim == 2
                    else cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                )
                if not self.analyzer.marker_lit(gray):
                    all_lit = False
                    break
            if all_lit:
                return True
            if time.monotonic() >= deadline:
                return False

    def _run_hold_step(
        self,
        step: StepDef,
        frame: np.ndarray,
    ) -> bool:
        """Step3：按住 Space 填充火候条，接近精确火候线后松开；火候命中范围：由游戏判定。"""

        assert self.screen is not None
        assert self.input is not None
        control = step.fire_control
        if control is None:
            raise BotError(f"{step.name} 缺少 hold_control 配置。")

        existing_fill = self.analyzer.detect_fire_fill_top(
            control.bar.crop(frame), control
        )
        if (
            existing_fill is not None
            and existing_fill < control.bar.y + control.bar.h - 4
        ):
            log.info(
                "Step3 火候条已在填充中（顶部 y=%d），跳过重复按住 %s。",
                existing_fill,
                step.advance_key,
            )
            return False

        target_y = self.analyzer.detect_fire_target_y(frame, control)
        if target_y is None:
            # 目标线尚未稳定可见时先不按键，下一帧继续识别。
            return False

        log.info(
            "Step3 火候条：精确火候线 y=%d，开始按住 %s。",
            target_y,
            step.advance_key,
        )
        self.input.key_down(step.advance_key)
        fill_top: Optional[int] = None
        try:
            deadline = time.monotonic() + control.max_hold_seconds
            while True:
                if esc_pressed():
                    raise AbortRequested("检测到 Esc，已中止。")
                bar_frame = self.screen.grab_regions((control.bar,))[0]
                fill_top = self.analyzer.detect_fire_fill_top(
                    bar_frame, control
                )
                if (
                    fill_top is not None
                    and fill_top
                    <= target_y + control.release_lead_pixels
                ):
                    break
                if time.monotonic() >= deadline:
                    log.warning(
                        "Step3 火候条在 %.1f 秒内未到达精确火候线，"
                        "按超时松开。",
                        control.max_hold_seconds,
                    )
                    break
        finally:
            self.input.key_up(step.advance_key)

        log.info(
            "Step3 松开 %s：填充顶部 y=%s，目标线 y=%d。",
            step.advance_key,
            fill_top if fill_top is not None else "未识别",
            target_y,
        )
        return True

    def _run_timing_step(self, step: StepDef) -> bool:
        """Step4（打发条）：箭头进入色块时按 Space；圆形进度：由游戏累计，满后结束。"""

        assert self.screen is not None
        assert self.input is not None
        control = step.timing_control
        if control is None:
            raise BotError(f"{step.name} 缺少 timing_control 配置。")

        armed = True
        signature_misses = 0
        last_press_time = float("-inf")
        pressed_target_center: Optional[int] = None
        started = time.monotonic()

        while True:
            if esc_pressed():
                raise AbortRequested("检测到 Esc，已中止。")

            signature_crop, arrow_crop, bar_crop = self.screen.grab_regions(
                (step.signature.roi, control.arrow_roi, control.bar)
            )
            signature_score = self.analyzer.step_signature_score(
                step, signature_crop
            )
            if signature_score < step.signature.min_good_matches:
                signature_misses += 1
                if signature_misses >= control.signature_miss_frames:
                    log.info("Step4 结束，继续识别后续步骤。")
                    return True
                continue
            signature_misses = 0

            target = self.analyzer.detect_step4_color_block(bar_crop, control)
            arrow_y = self.analyzer.detect_step4_arrow_y(arrow_crop, control)
            if target is None or arrow_y is None:
                if time.monotonic() - started >= control.max_step_seconds:
                    raise BotError(
                        "Step4 超时：长时间没有同时识别到箭头和色块。"
                        "请检查 timing_control 的 arrow_roi/bar 和模板。"
                    )
                continue

            target_start, target_end = target
            target_center = (target_start + target_end) // 2
            inside = (
                target_start - control.arrow_hit_margin_pixels
                <= arrow_y
                <= target_end + control.arrow_hit_margin_pixels
            )
            if not inside:
                armed = True
            if (
                pressed_target_center is not None
                and abs(target_center - pressed_target_center)
                >= control.target_change_pixels
            ):
                armed = True

            now = time.monotonic()
            if (
                armed
                and inside
                and now - last_press_time
                >= control.min_press_interval_seconds
            ):
                self.input.press(step.advance_key)
                armed = False
                last_press_time = time.monotonic()
                pressed_target_center = target_center
                log.info(
                    "Step4 命中色块：箭头 y=%d，色块 y=%d～%d。",
                    arrow_y,
                    target_start,
                    target_end,
                )

            if time.monotonic() - started >= control.max_step_seconds:
                raise BotError(
                    "Step4 超时：圆形进度尚未结束；"
                    "请检查箭头/色块检测阈值或游戏是否失去焦点。"
                )

    def _advance(self, step: StepDef) -> None:
        assert self.input is not None
        log.info("按 %s 推进。", step.advance_key)
        self.input.press(step.advance_key)


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def describe_observation(observation: Observation) -> str:
    lines: list[str] = []
    if observation.step is None:
        lines.append("步骤：未识别")
    else:
        lines.append(f"步骤：{observation.step.name}（{observation.step.title}）")
    if observation.step_scores:
        lines.append(
            "步骤匹配分数："
            + "，".join(
                f"{name}={score}" for name, score in observation.step_scores.items()
            )
        )
    if observation.is_end:
        lines.append(f"结束特征：命中（{observation.end_score}）")
    else:
        lines.append(f"结束特征：未命中（{observation.end_score}）")

    if observation.step is not None and observation.step.action == "match_and_advance":
        if observation.marker_states:
            lines.append(
                "右侧选中标记："
                + "，".join(
                    f"{candidate.name}={'亮' if selected else '暗'}"
                    for candidate, selected in zip(
                        observation.step.candidates,
                        observation.marker_states,
                    )
                )
            )
        if observation.target_matches:
            lines.append("目标匹配：")
            for match in observation.target_matches:
                selected = observation.marker_states[match.candidate_index]
                lines.append(
                    f"  槽位 {match.slot_index + 1} → "
                    f"{match.candidate.name} [{match.candidate.category}] "
                    f"匹配 {match.good_matches}，次优 {match.runner_up_matches}，"
                    f"{'已选中' if selected else '未选中'}"
                )
        else:
            lines.append("目标匹配：无")
        missing = observation.missing_required_categories()
        if missing:
            lines.append("缺少必需类别：" + "，".join(missing))
    elif observation.step is not None:
        if observation.step.action == "hold_to_target":
            lines.append(
                "动作：Step3 火候控制（按住 Space，"
                "接近精确火候线后松开）"
            )
        elif observation.step.action == "timed_press":
            lines.append(
                "动作：Step4 牛奶打发（箭头进入色块时按 Space）"
            )
        else:
            lines.append(f"动作：{observation.step.action}（不点击目标）")

    if observation.clicks:
        lines.append(
            "计划点击："
            + "，".join(f"({x}, {y})" for x, y in observation.clicks)
        )
    return "\n".join(lines)


def describe_entry_observation(observation: EntryObservation) -> str:
    return (
        f"入口检查：“咖啡工坊”标题匹配 {observation.title_matches}"
        f"（{'通过' if observation.title_ok else '未通过'}），"
        f"“开始制作”按钮匹配 {observation.button_matches}"
        f"（{'通过' if observation.button_ok else '未通过'}），"
        f"菜单={'是' if observation.is_menu else '否'}"
    )
