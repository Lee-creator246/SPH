"""Unit tests for gentle mouse conflict (sph/hands.py), BoxBus/ONNX stub (sph/boxes.py),
and BGI-style continuous visual servoing (sph/servo.py + walking/reach/helper publishing).
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from sph.boxes import BUS, BoxBus, DetectionBox, Detector, OnnxBoxDetector
from sph.hands import Hands, LostFocus
from sph.hotel import crossing, reach
from sph.servo import VisualStuckDetector, YawCalibrator, servo_to
from sph.steps import helper
from sph.walking import find_picture_box, picture, walk_to
from test_sph import WORLD, Fake, FakePort, RULER, page, play, word


class GentleMouseTests(unittest.TestCase):
    def test_waits_for_cursor_idle_and_restores_preserving_user_delta(self):
        class MovingPort(FakePort):
            def __init__(self):
                super().__init__()
                self.at = (100, 200)
                # First 2 polls: user is moving (100,200) -> (130,200) -> (160,200) -> (161,200) idle!
                self._seq = [(100, 200), (130, 200), (160, 200), (161, 200)]
                self._clicked_move = False

            def move(self, x, y):
                super().move(x, y)

            def button(self, name, down):
                super().button(name, down)
                if not down:
                    # Simulate user nudging mouse by (+12, -8) during the tap
                    self.at = (self.at[0] + 12, self.at[1] - 8)

            def where(self):
                if self._seq:
                    return self._seq.pop(0)
                return self.at

        port = MovingPort()
        hands = Hands(port, lambda s: None, restore_cursor=True)
        hands.click(1, 500, 400)
        # Tap happened
        self.assertIn(('left', True), port.log)
        self.assertIn(('left', False), port.log)
        # Restored cursor = idle_pos (161, 200) + user delta (+12, -8) = (173, 192)
        self.assertEqual(port.at, (173, 192))

    def test_default_click_does_not_teleport_cursor_away_from_button(self):
        port = FakePort()
        port.at = (100, 200)
        hands = Hands(port, lambda s: None)
        hands.click(1, 500, 400)
        self.assertEqual(port.at, (500, 400))

    def test_retries_up_to_3x_when_user_moves_during_click_then_succeeds(self):
        class ConflictThenClearPort(FakePort):
            def __init__(self):
                super().__init__()
                self.at = (80, 90)
                self.move_calls = 0

            def move(self, x, y):
                self.move_calls += 1
                super().move(x, y)

            def where(self):
                # On attempts 1 and 2, right after moving to target (300, 300), report user pulled away
                if self.at == (300, 300) and self.move_calls <= 2:
                    return (900, 900)
                return self.at

        port = ConflictThenClearPort()
        hands = Hands(port, lambda s: None)
        hands.click(1, 300, 300)
        self.assertEqual(port.log, [('left', True), ('left', False)])
        # Attempt 1 & 2 failed, attempt 3 succeeded (+1 restore move)
        self.assertGreaterEqual(port.move_calls, 3)

    def test_raises_lost_focus_after_3_gentle_retries(self):
        port = FakePort()
        port.pull = (999, 999)
        hands = Hands(port, lambda s: None)
        with self.assertRaises(LostFocus):
            hands.click(1, 50, 50)
        self.assertEqual(port.log, [])


class BoxBusAndDetectorTests(unittest.TestCase):
    def test_box_bus_publish_snapshot_and_ttl_expiry(self):
        now = [100.0]
        bus = BoxBus(ttl=1.0, clock=lambda: now[0])
        b1 = DetectionBox(100, 200, 160, 280, label='mark', score=0.92)
        bus.publish([b1], aim=(640, 240), source='walking')

        boxes, aim = bus.snapshot()
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].cx, 130.0)
        self.assertEqual(boxes[0].cy, 240.0)
        self.assertEqual((boxes[0].w, boxes[0].h), (60.0, 80.0))
        self.assertEqual(aim, (640.0, 240.0))

        # Advance past TTL -> auto-cleared
        now[0] = 101.5
        boxes2, aim2 = bus.snapshot()
        self.assertEqual(boxes2, [])
        self.assertIsNone(aim2)

    def test_onnx_detector_stub_protocol_and_graceful_fallback(self):
        det = OnnxBoxDetector(model_path='nonexistent_yolo_nano.onnx', labels={0: 'beacon'})
        self.assertIsInstance(det, Detector)
        self.assertFalse(det.available)
        self.assertEqual(det.backend, 'unavailable')
        self.assertEqual(det.detect(np.zeros((720, 1280, 3), np.uint8)), [])

    def test_onnx_detector_decodes_fake_session_output_to_canonical_coords(self):
        class FakeInput:
            name = 'images'

        class FakeSession:
            def get_inputs(self):
                return [FakeInput()]

            def run(self, _out, _feed):
                # 640x640 model coords -> scaled to 1280x720
                return [np.array([
                    [160.0, 160.0, 320.0, 320.0, 0.88, 0.0],
                    [10.0, 10.0, 40.0, 40.0, 0.20, 0.0],  # below conf_threshold
                ], dtype=np.float32)]

        det = OnnxBoxDetector(labels=['beacon'], conf_threshold=0.5, input_size=(640, 640), session=FakeSession())
        self.assertTrue(det.available)
        boxes = det.detect(np.zeros((720, 1280, 3), np.uint8))
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].label, 'beacon')
        self.assertAlmostEqual(boxes[0].x1, 320.0, places=2)
        self.assertAlmostEqual(boxes[0].y1, 180.0, places=2)
        self.assertAlmostEqual(boxes[0].x2, 640.0, places=2)
        self.assertAlmostEqual(boxes[0].y2, 360.0, places=2)


class YawCalibratorTests(unittest.TestCase):
    def test_persistence_and_updates(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / 'yaw_cal.json'
            cal = YawCalibrator(counts_per_deg=290.0, path=cfg)
            self.assertEqual(cal.counts_per_deg, 290.0)
            # Valid measurement near current -> EMA update & persisted
            updated = cal.update(sent_counts=3000, measured_deg=10.0, alpha=0.5)
            self.assertIsNotNone(updated)
            self.assertAlmostEqual(cal.counts_per_deg, 295.0, places=2)
            self.assertTrue(cfg.is_file())
            # Reload from disk
            cal2 = YawCalibrator(counts_per_deg=290.0, path=cfg)
            self.assertAlmostEqual(cal2.counts_per_deg, 295.0, places=2)
            # Large 4x Windows pointer accel jump snaps immediately
            cal2.update(sent_counts=670, measured_deg=10.0)
            self.assertAlmostEqual(cal2.counts_per_deg, 67.0, places=2)
            # Invalid sign/zero ignored
            self.assertIsNone(cal2.update(sent_counts=670, measured_deg=-5.0))
            self.assertIsNone(cal2.update(sent_counts=670, measured_deg=0.2))


class VisualStuckDetectorTests(unittest.TestCase):
    def test_detects_stall_after_1_5s_and_escapes(self):
        det = VisualStuckDetector(stuck_seconds=1.5)
        box = DetectionBox.around(640, 320, 40, 40, 'target')
        self.assertFalse(det.observe(box, 0.0, moving=True))
        self.assertFalse(det.observe(DetectionBox.around(644, 322, 41, 41, 'target'), 1.0, moving=True))
        self.assertTrue(det.observe(DetectionBox.around(645, 321, 42, 42, 'target'), 1.6, moving=True))
        self.assertEqual(det.escapes, 1)

        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        game.keep('w')
        maneuver = det.escape(game)
        self.assertEqual(maneuver, 'jump')
        self.assertFalse(game.hands.holding('w'))
        self.assertIn(('space', True), game.hands.port.log)


class ServoToTests(unittest.TestCase):
    def test_continuous_w_hold_while_steering_and_immediate_halt_on_prompt(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        bus = BoxBus(ttl=2.0)

        # Far target (y=340, h=30) slightly off-center; each frame advances closer while W is held
        state = {'err': 120.0, 'dist': 4}
        orig_turn = game.hands.port.turn

        def on_turn(dx, dy):
            state['err'] -= dx * 0.2
            orig_turn(dx, dy)

        game.hands.port.turn = on_turn

        def detect(_page):
            if game.hands.holding('w'):
                state['dist'] -= 1
            return DetectionBox.around(640.0 + state['err'], 340.0, 30.0, 30.0, 'beacon', score=0.95)

        def arrived(_page):
            return 'F 开启历练' if state['dist'] <= 0 else None

        res = servo_to(game, detect, arrived, bus=bus, source='test_servo', paced=False, confirm_delay=0.0, frame_pause=0.0)
        self.assertEqual(res, 'F 开启历练')
        # W was held continuously (pressed once, lifted once on arrival!)
        w_downs = [e for e in game.hands.port.log if e == ('w', True)]
        w_ups = [e for e in game.hands.port.log if e == ('w', False)]
        self.assertEqual(len(w_downs), 1)
        self.assertEqual(len(w_ups), 1)
        self.assertFalse(game.hands.holding('w'))
        # Bus cleaned up on exit
        self.assertEqual(bus.snapshot()[0], [])

    def test_servo_publishes_boxes_and_triggers_stuck_escape(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        now = [0.0]
        game.clock = lambda: now[0]
        bus = BoxBus(ttl=5.0, clock=lambda: now[0])
        seen_snapshots = []

        def detect(_page):
            now[0] += 0.6
            boxes, aim = bus.snapshot()
            if boxes:
                seen_snapshots.append((boxes, aim))
            # Unchanging far box -> should trigger VisualStuckDetector after 1.5s
            return DetectionBox.around(640.0, 340.0, 30.0, 30.0, 'stuck_beacon', score=0.9)

        escapes = []
        servo_to(
            game,
            detect,
            lambda _p: len(escapes) >= 1,
            bus=bus,
            source='test_stuck',
            stuck_seconds=1.5,
            confirm_delay=0.0,
            frame_pause=0.0,
            on_escape=lambda n, b: escapes.append((n, b.label)),
        )
        self.assertEqual(escapes, [(1, 'stuck_beacon')])
        self.assertTrue(seen_snapshots)
        self.assertEqual(seen_snapshots[0][0][0].label, 'stuck_beacon')
        self.assertEqual(seen_snapshots[0][1], (640.0, 340.0))

    def test_walking_and_helper_publish_detection_boxes(self):
        BUS.clear()
        mark_img = picture('reward_mark')
        image = RULER.copy()
        image[200:200 + mark_img.shape[0], 700:700 + mark_img.shape[1]] = mark_img
        box = find_picture_box(page(image=image), 'reward_mark', 0.72)
        self.assertIsNotNone(box)
        live, aim = BUS.snapshot()
        self.assertTrue(any(b.label == 'reward_mark' for b in live))
        self.assertIsNotNone(aim)

        # Helper publishes quest mark box
        BUS.clear()
        world = Fake('here', {'here': [*WORLD, word('雾都疑云', 120, 170, 90), word('前往码头', 170, 198, 120), word('35m', 90, 216, 40)]}, {})
        game = play(world)
        h = helper.Helper(game, {'quest': True})
        with patch.object(helper, 'mark', lambda _p: (700, 320)):
            h.step(game.look())
        live2, aim2 = BUS.snapshot()
        self.assertTrue(any(b.kind == 'quest' for b in live2))
        self.assertEqual(aim2, (640.0, 320.0))
        game.hands.release()
        BUS.clear()

    def test_paced_servo_aligns_then_walks_in_short_blur_free_steps(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        bus = BoxBus(ttl=2.0)

        taps: list[tuple[str, float | None]] = []
        pauses: list[float] = []
        orig_tap = game.tap

        def rec_tap(key, hold=None):
            taps.append((key, hold))
            orig_tap(key, hold)

        game.tap = rec_tap
        game.pause_for = lambda s: pauses.append(s)

        # Frame 1: far off-center (err=220 > walk_band=140) -> align only, no W
        # Frame 2: aligned & far (y=340, h=30) -> W tap with step_hold=0.32 + step_pause=0.12
        # Frame 3: aligned & close (y=200, h=110) -> W tap with pulse_hold=0.18 + step_pause=0.12
        # Frame 4: arrived!
        frames = [
            DetectionBox.around(860.0, 340.0, 30.0, 30.0, 'dungeon', score=0.9),
            DetectionBox.around(660.0, 340.0, 30.0, 30.0, 'dungeon', score=0.92),
            DetectionBox.around(650.0, 200.0, 40.0, 110.0, 'dungeon', score=0.95),
        ]
        idx = [0]

        def detect(_page):
            b = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return b

        res = servo_to(
            game,
            detect,
            lambda _p: 'arrived' if idx[0] >= 3 else None,
            bus=bus,
            source='test_paced',
            paced=True,
            walk_band=140.0,
            step_hold=0.28,
            pulse_hold=0.16,
            step_pause=0.16,
            turn_pause=0.10,
            confirm_delay=0.0,
        )
        self.assertEqual(res, 'arrived')
        # First frame turned without walking (0.10s settle pause); second frame used step_hold; third used pulse_hold
        self.assertEqual(taps, [('w', 0.28), ('w', 0.16)])
        self.assertEqual(pauses, [0.10, 0.16, 0.16])
        self.assertFalse(game.hands.holding('w'))

    def test_arrived_flicker_confirms_stationary_and_never_steps_forward(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        taps: list[tuple[str, float | None]] = []
        orig_tap = game.tap

        def rec_tap(key, hold=None):
            taps.append((key, hold))
            orig_tap(key, hold)

        game.tap = rec_tap

        # Case 1: arrived triggers -> flickers False once -> returns True on 2nd stationary check -> ZERO W/S taps!
        seq1 = ['F 对话', None, 'F 对话']
        res1 = servo_to(
            game,
            lambda _p: DetectionBox.around(640.0, 260.0, 40.0, 40.0, 'npc'),
            lambda _p: seq1.pop(0) if seq1 else None,
            confirm_delay=0.12,
        )
        self.assertEqual(res1, 'F 对话')
        self.assertEqual(taps, [])

        # Case 2: arrived triggers -> all 3 stationary checks miss -> tries tiny S (0.12s) -> recovers prompt, still ZERO W taps!
        seq2 = ['F 对话', None, None, None, 'F 对话']
        res2 = servo_to(
            game,
            lambda _p: DetectionBox.around(640.0, 260.0, 40.0, 40.0, 'npc'),
            lambda _p: seq2.pop(0) if seq2 else None,
            confirm_delay=0.12,
        )
        self.assertEqual(res2, 'F 对话')
        self.assertEqual(taps, [('s', 0.12)])

    def test_find_picture_box_multiscale_fallback_085x_and_115x(self):
        import cv2
        BUS.clear()
        mark_img = picture('reward_mark')
        for scale in (0.85, 1.15):
            with self.subTest(scale=scale):
                sw = round(mark_img.shape[1] * scale)
                sh = round(mark_img.shape[0] * scale)
                scaled = cv2.resize(mark_img, (sw, sh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
                image = RULER.copy()
                image[260:260 + sh, 720:720 + sw] = scaled
                box = find_picture_box(page(image=image), 'reward_mark', 0.72)
                self.assertIsNotNone(box)
                self.assertAlmostEqual(box.cx, 720 + sw / 2, delta=4)
                self.assertAlmostEqual(box.cy, 260 + sh / 2, delta=4)
        BUS.clear()

    def test_paced_no_search_walks_gently_then_returns_none_early(self):
        world = Fake('world', {'world': WORLD}, {})
        game = play(world)
        taps: list[tuple[str, float | None]] = []
        pauses: list[float] = []
        turns: list[int] = []
        orig_tap = game.tap

        def rec_tap(key, hold=None):
            taps.append((key, hold))
            orig_tap(key, hold)

        game.tap = rec_tap
        game.pause_for = lambda s: pauses.append(s)
        game.turn = lambda dx, dy=0, whole=False: turns.append(dx)

        looks = [0]

        def detect(_page):
            looks[0] += 1
            return None

        res = servo_to(
            game,
            detect,
            lambda _p: None,
            max_steps=40,
            search=False,
            paced=True,
            confirm_delay=0.0,
        )
        self.assertIsNone(res)
        # Returned early at lost == 11 (did not burn all 40 steps)
        self.assertEqual(looks[0], 11)
        # First 6 lost frames walked gently with 0.22s W tap + 0.15s pause
        self.assertEqual(taps[:6], [('w', 0.22)] * 6)
        self.assertEqual(pauses[:6], [0.15] * 6)
        # Only spun 4 times (lost 7..10) before returning None on lost == 11
        self.assertEqual(len(turns), 4)


if __name__ == '__main__':
    unittest.main()
