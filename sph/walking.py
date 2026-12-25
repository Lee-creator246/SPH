"""在大世界里走到一个看得见的标记跟前。

转多少、什么时候边转边走，换算表改自 YXHXianYu/MaaSP 的 agent/stamina/combat.py 里的
compute_beacon_yaw_step 和 track_and_open_reward_beacon（MIT，Copyright (c) 2024 MaaXYZ）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .boxes import BUS, DetectionBox
from .game import Game
from .reading import Box, Page, closeup
from .servo import servo_to

PROMPT: Box = (560, 290, 960, 470)          # 「F 开启历练」这类提示出现的地方
Spot = tuple[int, int]
_images: dict[str, np.ndarray] = {}


def picture(name: str) -> np.ndarray:
    if name not in _images:
        data = np.frombuffer((Path(__file__).with_name('assets') / f'{name}.png').read_bytes(), np.uint8)
        _images[name] = cv2.imdecode(data, cv2.IMREAD_COLOR)        # imread 读不了中文路径
    return _images[name]


def find_picture_box(
    page: Page,
    name: str,
    least: float,
    *,
    label: str = '',
    kind: str = 'target',
    color: str = '#00e676',
    source: str = 'walking',
) -> DetectionBox | None:
    """标记的完整外框（规范 1280×720 坐标），并发布到 BoxBus。左上角小地图不看。

    1.0x 未命中时尝试 0.85x / 1.15x 多尺度回退，避免远近距离导致模板漏检。
    """
    base = picture(name)
    img_h, img_w = page.image.shape[:2]

    def match_at(scale: float) -> tuple[float, int, int, int, int] | None:
        if scale == 1.0:
            tmpl = base
        else:
            tw = max(4, round(base.shape[1] * scale))
            th = max(4, round(base.shape[0] * scale))
            if tw >= img_w or th >= img_h:
                return None
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            tmpl = cv2.resize(base, (tw, th), interpolation=interp)
        score = cv2.matchTemplate(page.image, tmpl, cv2.TM_CCOEFF_NORMED)
        score[:220, :220] = -1
        _, best, _, (x, y) = cv2.minMaxLoc(score)
        return float(best), int(x), int(y), tmpl.shape[1], tmpl.shape[0]

    hit = match_at(1.0)
    if hit is None or hit[0] < least:
        best_alt = None
        for scale in (0.85, 1.15):
            cand = match_at(scale)
            if cand is not None and (best_alt is None or cand[0] > best_alt[0]):
                best_alt = cand
        if best_alt is not None and best_alt[0] >= least:
            hit = best_alt
        else:
            return None

    best, x, y, w, h = hit
    box = DetectionBox(
        x1=float(x),
        y1=float(y),
        x2=float(x + w),
        y2=float(y + h),
        label=label or name,
        score=best,
        kind=kind,
        color=color,
    )
    BUS.publish([box], aim=(640.0, box.cy), source=source)
    return box


def find_picture(page: Page, name: str, least: float) -> Spot | None:
    """标记在画面哪里。左上角是小地图，上面有一样的小图标，不看。"""
    box = find_picture_box(page, name, least)
    return (int(box.cx), int(box.cy)) if box is not None else None


def reward_mark(page: Page) -> Spot | None:
    """打完以后奖励点上方的白色标记。实机截图上是 0.89，没有它的画面最高 0.63。"""
    return find_picture(page, 'reward_mark', .72)


def prompt(page: Page, pattern: str) -> bool:
    return closeup(page, PROMPT, 1.5).has(pattern)


def turn_for(x: int, y: int, before: int | None = None) -> tuple[int, bool]:
    """标记在 (x, y) 时要转多少（鼠标计数，正数向右）、能不能同时往前走。

    before 是上一眼的偏差：这次偏到了另一边，说明转过头了，减半并允许往前挪步，避免近距离左右来回晃。
    偏得远时标记会贴在屏幕边上，看不出真正差多少，就一次多转些。
    """
    off = x - 640
    side = 1 if off >= 0 else -1
    if y >= 468:                                    # 标记掉到下边，说明在身后
        return side * 2600, False
    u = min(1., abs(off) / 640)
    if u <= .05:
        return 0, True
    if u <= .18:
        amount, walk = 40 + (u - .05) / .13 * 120, True
    elif u < .38:
        amount, walk = 180 + ((u - .18) / .20) ** 1.15 * 360, False
    else:
        amount, walk = 650 + ((u - .38) / .62) ** 1.2 * 1150, False
    if before:
        if off * before < 0:
            amount = max(30, amount / 2)
            if u < .38:                             # 来回过头说明离得很近，边微调边往前挪一步
                walk = True
        elif u >= .38 and abs(off) >= abs(before) * .88:
            amount = max(amount, 1800)
    return side * round(amount), walk


def walk_to(game: Game, find: Callable[[Page], Spot | DetectionBox | None], arrived: Callable[[Page], object],
            steps: int = 60, search: bool = True):
    """朝 find 找到的标记走，直到 arrived 连续两帧成立，返回它的结果；走不到返回 None。

    使用分步稳健视觉伺服（sph/servo.py, paced=True）：先对准方向，再短步稳步前进并短暂停顿
    让画面停稳无拖影，每帧实时向 BoxBus 发布识别框与瞄准准星。
    """
    def detect(page: Page) -> DetectionBox | None:
        found = find(page)
        if found is None:
            return None
        if isinstance(found, DetectionBox):
            return found
        return DetectionBox.around(found[0], found[1], 48.0, 48.0, 'mark', score=1.0, kind='target')

    return servo_to(
        game,
        detect,
        arrived,
        aim_x=640.0,
        max_steps=steps,
        search=search,
        source='walking',
        paced=True,
        walk_band=140.0,
        step_hold=0.28,
        pulse_hold=0.16,
        step_pause=0.16,
        close_y=255.0,
        overshoot_tap=0.45,
        confirm_delay=0.15,
    )
