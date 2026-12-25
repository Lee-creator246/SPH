"""游戏画面上的进度（dragon/overlay.py）。"""
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from dragon import overlay as overlay_mod
from dragon.overlay import HINT, MODES, Overlay, WDA_EXCLUDEFROMCAPTURE
from sph.boxes import BoxBus, DetectionBox


class OverlayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make(self, rect=None, bus=None, mode='status'):
        box = [rect]
        o = Overlay(locate=lambda: box[0], bus=bus, mode=mode, hotkey=False)
        self.addCleanup(o.dispose)
        return o, box

    def test_only_shown_while_running_and_game_in_front(self):
        o, box = self.make()
        o.follow()
        self.assertFalse(o.isVisible())
        box[0] = (100, 100, 1920, 1080)
        o.follow()
        self.assertFalse(o.isVisible())          # 还没开始运行
        o.begin()
        self.assertTrue(o.isVisible())
        x, y, w, h = o.placed
        self.assertEqual((x, y), (116, 100 + 432))   # 左侧中间，避开小地图和底部按钮
        self.assertGreaterEqual(w, 320)
        box[0] = None                            # 游戏不在最前面或被最小化
        o.follow()
        self.assertFalse(o.isVisible())

    def test_keeps_the_latest_lines_and_shows_pause(self):
        o, _ = self.make()
        o.note('还没开始')
        self.assertEqual(list(o.lines), [])
        o.begin()
        o.step('刷副本')
        for i in range(6):
            o.note(f'第 {i} 行')
        self.assertEqual(o.title, '一条龙 · 刷副本')
        self.assertEqual(list(o.lines), ['第 2 行', '第 3 行', '第 4 行', '第 5 行'])
        o.set_paused(True)
        self.assertTrue(o.state.startswith('已暂停'))
        o.set_paused(False)
        self.assertEqual(o.state, '运行中')
        o.end('全部完成')
        self.assertEqual((o.state, o.lines[-1]), ('已结束', '全部完成'))

    def test_paints_title_lines_and_hint(self):
        o, _ = self.make()
        o.begin()
        o.step('咖啡工坊')
        o.note('第 3 局 · 营收 1158')
        o.resize(420, 180)
        image = o.grab().toImage()
        self.assertFalse(image.isNull())
        self.assertIn('F8', HINT)
        self.assertIn('F12', HINT)

    def test_click_through_and_never_takes_focus(self):
        from PySide6.QtCore import Qt
        o, _ = self.make()
        flags = o.windowFlags()
        for flag in (Qt.WindowTransparentForInput, Qt.WindowDoesNotAcceptFocus, Qt.WindowStaysOnTopHint, Qt.Tool):
            self.assertTrue(flags & flag, flag)
        self.assertTrue(o.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertTrue(o.testAttribute(Qt.WA_TransparentForMouseEvents))

    def test_three_mode_toggle_and_debug_boxes_rendering(self):
        bus = BoxBus(ttl=5.0)
        bus.publish(
            [DetectionBox(500, 260, 620, 360, label='beacon', score=0.93, color='#00e676')],
            aim=(640, 310),
            source='test',
        )
        o, _ = self.make(rect=(50, 40, 1280, 720), bus=bus)
        self.assertEqual(o.mode, 'status')
        o.begin()
        self.assertTrue(o.isVisible())

        # status -> debug_boxes (covers full game client rect)
        self.assertEqual(o.cycle_mode(), 'debug_boxes')
        self.assertEqual(o.placed, (50, 40, 1280, 720))
        self.assertTrue(o.isVisible())
        img = o.grab().toImage()
        self.assertFalse(img.isNull())

        # debug_boxes -> off (hides overlay)
        self.assertEqual(o.cycle_mode(), 'off')
        self.assertFalse(o.isVisible())

        # off -> status (shows compact card again)
        self.assertEqual(o.cycle_mode(), 'status')
        self.assertTrue(o.isVisible())
        self.assertEqual(o.placed[:2], (66, 40 + int(720 * .40)))

        # Invalid mode raises ValueError
        with self.assertRaises(ValueError):
            o.set_mode('invalid')
        self.assertEqual(MODES, ('off', 'status', 'debug_boxes'))

    def test_exclude_from_capture_and_f12_hotkey(self):
        fake_user32 = MagicMock()
        fake_user32.GetWindowLongW.return_value = 0
        fake_user32.SetWindowDisplayAffinity.return_value = 1
        fake_user32.GetWindowRect.return_value = 0
        # Rising edge of F12: pressed -> still pressed -> released -> pressed again
        fake_user32.GetAsyncKeyState.side_effect = [0x8000, 0x8000, 0, 0x8000]

        with patch.object(overlay_mod, '_USER32', fake_user32):
            o = Overlay(locate=lambda: (0, 0, 1280, 720), hotkey=True)
            self.addCleanup(o.dispose)
            o._click_through()
            fake_user32.SetWindowDisplayAffinity.assert_called_with(int(o.winId()), WDA_EXCLUDEFROMCAPTURE)
            self.assertTrue(o.capture_excluded)

            self.assertTrue(o.poll_hotkey())
            self.assertEqual(o.mode, 'debug_boxes')
            self.assertFalse(o.poll_hotkey())       # held down -> no repeat
            self.assertFalse(o.poll_hotkey())       # released
            self.assertTrue(o.poll_hotkey())        # pressed again -> cycles to off
            self.assertEqual(o.mode, 'off')


if __name__ == '__main__':
    unittest.main()
