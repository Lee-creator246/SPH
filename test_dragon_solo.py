"""单项任务页：点一下只做一项、游戏没开先启动、和一条龙共用设置、一直开着的帮手、F8。"""
from __future__ import annotations

import threading
from unittest.mock import patch
import unittest

from PySide6.QtWidgets import QSpinBox
from qfluentwidgets import SwitchButton

from dragon import catalog, paths, store
from dragon.contracts import Status, StepResult
from dragon.fake import FakeToolbox
from dragon.solo import HELPERS
import test_dragon_page as base


class SoloPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.DragonPageTest.setUpClass.__func__(cls)

    wait_until = base.DragonPageTest.wait_until
    throw_away = base.DragonPageTest.throw_away

    def setUp(self):
        base.DragonPageTest.setUp(self)
        self.solo = self.p.solo
        self.open = self.enterContext(patch('dragon.solo.game_open', return_value=False))
        self.done = []
        self.helper_done = threading.Event()

        def pretend(ctx, params):
            while not ctx.wait(.01):
                if self.helper_done.is_set():
                    return StepResult(Status.FAILED, '游戏没有打开')
            return StepResult(Status.STOPPED, '')
        self.p.helpers._run = pretend           # 测试里不真的看游戏

    def toolbox(self, gate='', **results):
        box = FakeToolbox(0.0)
        for s in catalog.STEPS:
            box.runners[s.id] = base.RecordingGateRunner(s.id, self.done, gate=s.id == gate, result=results.get(s.id))
        self.p.dragon.make_toolbox = lambda cfg: box
        return box

    def finish(self):
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active and not self.solo.job and not self.solo.waiting))

    def words(self, key):
        return '\n'.join(f'{b.title_lbl.text()}\n{b.text_lbl.text()}' for b in self.solo.talks[key].bubbles)

    def test_one_flat_list_without_groups_or_builtin_steps(self):
        self.assertIs(self.p.pages['tasks'], self.solo)
        self.p.sidebar.items['tasks'].click()
        self.assertIs(self.p.content.currentWidget(), self.solo)
        self.assertEqual(list(self.solo.rows), [s.id for s in catalog.STEPS if not s.locked] + list(HELPERS))

    def test_start_launches_the_game_then_does_only_that_task(self):
        v, s = self.view, self.solo
        self.toolbox()
        v.finish_box.setCurrentIndex(2)         # 一条龙设成做完退出，单独做一项也要留在游戏里
        before = store.load_config(paths.CONFIG)
        s.select('coffee')
        self.assertFalse(v._item('coffee').enabled)
        s.go_btn.click()
        self.finish()
        self.assertEqual(self.done, ['launch', 'coffee'])
        self.assertIn('先启动游戏', self.words('coffee'))
        self.assertIn('做完了', self.words('coffee'))
        self.assertEqual(store.load_config(paths.CONFIG), before)       # 一条龙的清单和「做完以后」没有被改
        self.assertTrue(v.cfg.close_game)
        self.assertIn('单独做「咖啡工坊」', v.last_run_label.text())

    def test_takes_over_when_the_game_is_open_and_can_repeat(self):
        s = self.solo
        self.open.return_value = True
        self.toolbox()
        s.select('estate')
        s.go_btn.click()
        self.finish()
        self.assertIn('直接接手', self.words('estate'))
        self.assertEqual(s.go_btn.text(), '再做一次')
        self.assertIn('今天做过了', s.note_lbl.text())
        s.go_btn.click()
        self.finish()
        self.assertEqual(self.done.count('estate'), 2)

    def test_does_not_close_the_game(self):
        box = self.toolbox()
        self.view.finish_box.setCurrentIndex(2)
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.finish()
        self.assertNotIn('close', box.world.log)

    def test_failure_says_why_and_can_start_again(self):
        self.toolbox(estate=StepResult(Status.FAILED, '未找到派遣按钮'))
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.finish()
        self.assertIn('未找到派遣按钮', self.words('estate'))
        self.assertIn('没做成', self.solo.rows['estate'].last_lbl.text())
        self.assertEqual((self.solo.go_btn.text(), self.solo.go_btn.isEnabled()), ('开始', True))

    def test_launch_failure_stops_before_the_task(self):
        self.toolbox(launch=StepResult(Status.FAILED, '没找到启动器', fatal=True))
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.finish()
        self.assertEqual(self.done, ['launch'])
        self.assertIn('没找到启动器', self.words('estate'))

    def test_pause_stop_and_other_tasks_wait(self):
        s = self.solo
        box = self.toolbox(gate='estate')
        s.select('estate')
        s.go_btn.click()
        self.assertTrue(box.runners['estate'].started.wait(3))
        self.assertTrue(self.wait_until(lambda: s.go_btn.text() == '暂停'))
        with patch('dragon.controller.Controller._front_game'):
            s.go_btn.click()
            self.assertEqual((s.go_btn.text(), self.p.dragon.paused), ('继续', True))
            s.go_btn.click()
            self.assertEqual((s.go_btn.text(), self.p.dragon.paused), ('暂停', False))
        s.select('coffee')
        self.assertFalse(s.go_btn.isEnabled())
        self.assertTrue(s.stop_btn.isHidden())
        self.assertIn('房产派遣', s.note_lbl.text())
        s.select('estate')
        s.stop_btn.click()
        self.finish()
        self.assertEqual(self.p.dragon.outcome.status, Status.STOPPED)
        self.assertIn('已停下', self.words('estate'))

    def test_settings_are_shared_both_ways(self):
        v, s = self.view, self.solo
        here, there = v.mirrors['training'].param_widgets['reserve'], v.panels['training'].param_widgets['reserve']
        here.setValue(90)
        self.assertEqual((there.value(), v._item('training').params['reserve']), (90, 90))
        there.setValue(60)
        self.assertEqual(here.value(), 60)
        s.select('training')
        self.assertIn('保留体力 60', s.plan_lbl.text())
        v.mirrors['training'].default_btn.click()
        self.assertEqual((here.value(), there.value()), (0, 0))

    def test_removed_task_can_still_be_done_alone(self):
        self.toolbox()
        self.view.drop('estate')
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.finish()
        self.assertEqual(self.done, ['launch', 'estate'])
        self.assertFalse(self.view._item('estate').listed)

    def test_helper_runs_alone_until_f8_stops_it(self):
        p, s = self.p, self.solo
        self.open.return_value = True
        power = p.sidebar.power
        self.assertTrue(power.isHidden())               # 没有东西可停时不占地方
        s.select('quest')
        s.go_btn.click()
        self.assertEqual(p.helpers.on, {'quest'})
        self.assertEqual((s.go_btn.text(), power.toolTip()), ('停止', '停止跟随追踪任务'))
        self.assertTrue(p.helpers.params['quest'] and p.helpers.params['battle'] and p.helpers.params['talk'])
        s.options.currentWidget().findChildren(SwitchButton)[0].setChecked(False)
        self.assertFalse(p.helpers.params['battle'])    # 开着的时候改设置，马上生效
        p.helpers.said.emit('走向目标')
        self.assertIn('走向目标', self.words('quest'))
        p.halt()                                        # F8 停下
        self.assertFalse(p.helpers.active)
        self.assertIn('已停下', self.words('quest'))
        self.assertTrue(power.isHidden())
        p.halt()                                        # 多按一下不能又开起来
        self.assertFalse(p.helpers.active or p.dragon.active)
        s.go_btn.click()                                # 接着用要自己点
        self.assertEqual(p.helpers.on, {'quest'})
        s.go_btn.click()
        self.assertFalse(p.helpers.active)

    def test_helper_that_stops_by_itself_says_why(self):
        self.open.return_value = True
        self.solo.select('talk')
        self.solo.go_btn.click()
        self.helper_done.set()
        self.assertTrue(self.wait_until(lambda: not self.p.helpers.active))
        self.assertIn('游戏没有打开', self.words('talk'))
        self.assertIn('已停下', self.words('talk'))

    def test_starting_a_task_stops_the_helpers(self):
        self.toolbox()
        self.open.return_value = True
        self.solo.select('talk')
        self.solo.go_btn.click()
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.assertFalse(self.p.helpers.active)         # 两边不能同时动鼠标
        self.finish()

    def test_helper_launches_the_game_first(self):
        self.toolbox()
        self.solo.select('talk')
        self.solo.go_btn.click()
        self.assertFalse(self.p.helpers.active)
        self.finish()
        self.assertEqual(self.done, ['launch'])
        self.assertEqual(self.p.helpers.on, {'talk'})

    def test_numbers_in_the_narrow_column_are_never_cut_off(self):
        self.p.sidebar.items['tasks'].click()
        for size in ((1300, 880), (980, 640)):
            self.p.resize(*size)
            for key in self.solo.topics:
                self.solo.select(key)
                self.qt.processEvents()
                for box in self.solo.options.currentWidget().findChildren(QSpinBox):
                    box.setValue(box.maximum())
                    need = box.fontMetrics().horizontalAdvance(box.text())
                    self.assertGreater(box.lineEdit().width(), need + 4, (size, key, box.accessibleName()))

    def test_f8_never_starts_anything_or_the_game(self):
        self.toolbox()
        self.p.halt()                                   # 什么都没做过
        self.solo.select('estate')
        self.solo.go_btn.click()
        self.finish()
        self.solo.select('talk')
        self.solo.go_btn.click()
        self.finish()
        self.p.halt()                                   # 停下帮手
        did = list(self.done)
        self.p.halt()                                   # 游戏没开时再按
        self.qt.processEvents()
        self.assertFalse(self.p.helpers.active or self.p.dragon.active or self.solo.waiting)
        self.assertEqual(self.done, did)


if __name__ == '__main__':
    unittest.main()
