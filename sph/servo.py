"""BGI-style continuous visual servoing, global yaw calibration, and visual stuck escape.

- YawCalibrator: global camera sensitivity (`counts_per_deg`), configurable & persisted.
- VisualStuckDetector: detects W held > 1.5s while target box (cx, cy, h) barely changes,
  and performs a progressive sidestep/jump escape maneuver.
- servo_to(): holds W continuously while steering yaw proportionally with damping toward
  aim_x, paces speed by box height/y, checks arrival every frame to halt immediately without
  overshoot, and publishes live DetectionBoxes to BoxBus.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .boxes import BUS, BoxBus, DetectionBox
from .game import Game
from .reading import Page

log = logging.getLogger('sph.servo')

DEFAULT_COUNTS_PER_DEG = 290.0
MIN_COUNTS_PER_DEG = 20.0
MAX_COUNTS_PER_DEG = 2000.0
DEFAULT_FOCAL = 1150.0


class YawCalibrator:
    """Global camera yaw sensitivity calibration (`counts_per_deg`)."""

    def __init__(
        self,
        counts_per_deg: float = DEFAULT_COUNTS_PER_DEG,
        path: str | Path | None = None,
        focal: float = DEFAULT_FOCAL,
    ):
        self.path = Path(path) if path is not None else None
        self.focal = float(focal)
        self.counts_per_deg = self._clamp(counts_per_deg)
        if self.path is not None and self.path.is_file():
            self.load()

    @staticmethod
    def _clamp(value: float) -> float:
        return max(MIN_COUNTS_PER_DEG, min(MAX_COUNTS_PER_DEG, float(value)))

    def load(self) -> float:
        """Load `counts_per_deg` from JSON if available; keep safe default on error."""
        if self.path is None or not self.path.is_file():
            return self.counts_per_deg
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            val = data.get('counts_per_deg')
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                self.counts_per_deg = self._clamp(val)
        except Exception as exc:
            log.warning('读取视角灵敏度标定失败：%s', exc)
        return self.counts_per_deg

    def save(self) -> None:
        """Persist `counts_per_deg` to JSON if a path was configured."""
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({'counts_per_deg': round(self.counts_per_deg, 3)}, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
        except Exception as exc:
            log.warning('保存视角灵敏度标定失败：%s', exc)

    def offset_to_deg(self, dx_px: float) -> float:
        """Convert horizontal canonical pixel offset from center to degrees."""
        return math.degrees(math.atan(dx_px / self.focal))

    def counts_for_deg(self, deg: float) -> int:
        return round(deg * self.counts_per_deg)

    def counts_for_offset(self, dx_px: float) -> int:
        return self.counts_for_deg(self.offset_to_deg(dx_px))

    def update(self, sent_counts: int, measured_deg: float, *, alpha: float = 0.5) -> float | None:
        """Update `counts_per_deg` from a measured turn; returns new value or None if invalid."""
        if measured_deg is None or abs(measured_deg) < 1.0 or sent_counts * measured_deg <= 0:
            return None
        observed = sent_counts / measured_deg
        if not (MIN_COUNTS_PER_DEG <= observed <= MAX_COUNTS_PER_DEG):
            return None
        # Large mode jump (e.g. Windows pointer acceleration 4x switch) snaps immediately
        ratio = observed / self.counts_per_deg
        if ratio > 1.8 or ratio < 0.55:
            self.counts_per_deg = self._clamp(observed)
        else:
            self.counts_per_deg = self._clamp((1.0 - alpha) * self.counts_per_deg + alpha * observed)
        self.save()
        return self.counts_per_deg

    def calibrate_from_frames(self, before: np.ndarray, after: np.ndarray, sent_counts: int) -> float | None:
        """Measure actual turned degrees from two frames using ORB feature matching."""
        from .hotel import gauge

        measured = gauge.turned(before, after)
        if measured is None:
            return None
        return self.update(sent_counts, measured)


CALIBRATOR = YawCalibrator()


class VisualStuckDetector:
    """Detects when W is held > `stuck_seconds` while target box (cx, cy, h) barely changes."""

    def __init__(
        self,
        stuck_seconds: float = 1.5,
        dx_tol: float = 12.0,
        dy_tol: float = 8.0,
        dh_tol: float = 6.0,
    ):
        self.stuck_seconds = max(0.2, float(stuck_seconds))
        self.dx_tol = float(dx_tol)
        self.dy_tol = float(dy_tol)
        self.dh_tol = float(dh_tol)
        self._anchor: tuple[float, float, float] | None = None
        self._since: float | None = None
        self.escapes: int = 0

    def reset(self) -> None:
        self._anchor = None
        self._since = None

    def observe(self, box: DetectionBox, now: float, *, moving: bool = True) -> bool:
        """Observe current target box at timestamp `now`. Returns True when stuck threshold is reached."""
        if not moving:
            self.reset()
            return False
        cur = (box.cx, box.cy, box.h)
        if self._anchor is None or self._since is None:
            self._anchor = cur
            self._since = now
            return False
        ax, ay, ah = self._anchor
        if abs(cur[0] - ax) > self.dx_tol or abs(cur[1] - ay) > self.dy_tol or abs(cur[2] - ah) > self.dh_tol:
            self._anchor = cur
            self._since = now
            return False
        if now - self._since >= self.stuck_seconds:
            self.escapes += 1
            self.reset()
            return True
        return False

    def escape(self, game: Game) -> str:
        """Execute a progressive escape maneuver (jump -> sidestep right -> sidestep left)."""
        game.hands.lift('w')
        phase = self.escapes % 3
        if phase == 1:
            game.tap('space')
            game.tap('w', 0.5)
            return 'jump'
        if phase == 2:
            game.tap('s', 0.35)
            game.tap('d', 0.65)
            return 'right'
        game.tap('s', 0.35)
        game.tap('a', 0.65)
        return 'left'


def servo_to(
    game: Game,
    detect: Callable[[Page], DetectionBox | None],
    arrived: Callable[[Page], Any],
    *,
    aim_x: float | Callable[[DetectionBox], float] = 640.0,
    max_steps: int = 80,
    timeout: float | None = None,
    search: bool = True,
    calibrator: YawCalibrator | None = None,
    bus: BoxBus | None = None,
    source: str = 'servo',
    kp: float = 0.48,
    kd: float = 0.16,
    deadband: float = 28.0,
    walk_band: float = 180.0,
    close_h: float = 95.0,
    close_y: float = 255.0,
    stuck_seconds: float = 1.5,
    confirm_delay: float = 0.12,
    on_lost: Callable[[Page, int], bool] | None = None,
    on_turn: Callable[[int], None] | None = None,
    on_escape: Callable[[int, DetectionBox], None] | None = None,
    overshoot_tap: float = 0.45,
    max_turn_counts: int = 1800,
    pulse_hold: float = 0.16,
    frame_pause: float = 0.04,
    paced: bool = True,
    step_hold: float = 0.28,
    step_pause: float = 0.16,
    turn_pause: float = 0.10,
) -> Any:
    """Visually servo toward a detected target box until `arrived(page)` succeeds.

    - When `paced=True` (default): step-then-recognize mode. Aligns direction first
      (`abs(err) <= walk_band`), pauses `turn_pause` after turns, then advances in controlled
      short `W` steps (`step_hold` far, `pulse_hold` close) followed by `step_pause` so every
      captured frame is completely stationary and motion-blur-free.
    - When `paced=False`: continuous `W` hold when target is far and aligned, steering yaw
      proportionally with derivative damping every frame, switching to short `W` pulses when close.
    - Immediately lifts `W` when `arrived(page)` triggers, then re-checks `arrived` up to 3x
      standing completely still (plus a tiny `S` tap fallback) so it NEVER walks forward past
      an interact/dialogue prompt.
    - Detects visual stall via `VisualStuckDetector` and triggers escape maneuver.
    - Publishes live `DetectionBox` and aim crosshair to `BoxBus`.
    """
    cal = calibrator or CALIBRATOR
    target_bus = bus or BUS
    stuck = VisualStuckDetector(stuck_seconds=stuck_seconds)
    deadline = (game.clock() + timeout) if timeout is not None else None

    prev_err: float | None = None
    last_side = 1
    lost = 0
    close_seen = False

    def do_turn(counts: int) -> None:
        if not counts:
            return
        if on_turn is not None:
            on_turn(counts)
        else:
            game.turn(counts)
        if paced and turn_pause > 0:
            game.pause_for(turn_pause)

    try:
        for _ in range(max_steps):
            if deadline is not None and game.clock() >= deadline:
                return None
            page = game.look()
            if got := arrived(page):
                game.hands.lift('w')
                if confirm_delay <= 0:
                    return got
                # Stand completely still and re-check up to 3 times — never walk forward past a prompt!
                for _ in range(3):
                    game.pause_for(confirm_delay)
                    if confirmed := arrived(game.look()):
                        return confirmed
                # Still vanished after 3 stationary checks -> tiny step back to recover prompt
                game.tap('s', 0.12)
                if step_pause > 0:
                    game.pause_for(step_pause)
                if confirmed := arrived(game.look()):
                    return confirmed
                continue

            box = detect(page)
            if box is None:
                game.hands.lift('w')
                target_bus.publish([], aim=None, source=source)
                lost += 1
                prev_err = None
                stuck.reset()
                if lost == 1 and close_seen and overshoot_tap > 0:
                    close_seen = False
                    game.tap('s', overshoot_tap)
                    continue
                close_seen = False
                if on_lost is not None and on_lost(page, lost):
                    continue
                if not search and lost <= 6:
                    if paced:
                        game.tap('w', 0.22)
                        game.pause_for(0.15)
                    else:
                        game.tap('w', 0.3)
                elif not search and paced and lost > 10:
                    return None
                else:
                    if lost % 8 == 0:
                        game.tap('s', 0.4)
                    do_turn(last_side * 1300)
                continue

            lost = 0
            tx = float(aim_x(box)) if callable(aim_x) else float(aim_x)
            ty = box.cy
            target_bus.publish([box], aim=(tx, ty), source=source)

            err = box.cx - tx
            if abs(err) > 20:
                last_side = 1 if err > 0 else -1

            # Target dropped to bottom edge -> behind the camera
            if box.cy >= 468:
                game.hands.lift('w')
                do_turn(last_side * 2600)
                prev_err = None
                stuck.reset()
                continue

            # Proportional + derivative damping yaw steering
            if abs(err) <= deadband:
                turn_counts = 0
            else:
                d_err = (err - prev_err) if prev_err is not None else 0.0
                if prev_err is not None and err * prev_err < 0:
                    # Sign flip -> overshoot damping
                    turn_counts = round(cal.counts_for_offset(kp * err) * 0.5)
                    if turn_counts == 0:
                        turn_counts = 30 if err > 0 else -30
                else:
                    turn_counts = cal.counts_for_offset(kp * err + kd * d_err)
                turn_counts = max(-max_turn_counts, min(max_turn_counts, turn_counts))
            prev_err = err

            if turn_counts:
                do_turn(turn_counts)

            # Too far off-center to walk forward safely
            if abs(err) > walk_band:
                game.hands.lift('w')
                stuck.reset()
                close_seen = False
                continue

            now = game.clock()
            if stuck.observe(box, now, moving=True):
                game.hands.lift('w')
                if on_escape is not None:
                    on_escape(stuck.escapes, box)
                else:
                    stuck.escape(game)
                close_seen = False
                continue

            is_close = (box.h >= close_h) or (box.cy <= close_y)
            close_seen = is_close or abs(err) < 220
            if paced:
                game.hands.lift('w')
                game.tap('w', pulse_hold if is_close else step_hold)
                if step_pause > 0:
                    game.pause_for(step_pause)
            elif is_close:
                game.hands.lift('w')
                game.tap('w', pulse_hold)
            else:
                game.keep('w')
                if frame_pause > 0:
                    game.pause_for(frame_pause)
        return None
    finally:
        game.hands.lift('w')
        target_bus.clear(source)
