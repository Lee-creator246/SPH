"""一条龙页面测试：目录驱动生成、保存与恢复、运行中热调整(R18)、失败单项重做、确认清空与主题切换。"""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from qfluentwidgets import isDarkTheme

from dragon import catalog, page as dragon_page, paths, prefs, skin, store
from dragon.contracts import QueueConfig, Status, StepResult
from dragon.fake import FakeToolbox
from dragon.window import F10, Hotkeys, MainWindow


class RecordingGateRunner:
    """记录执行顺序的步骤，可选在运行中卡住等待放行。"""

    def __init__(self, step_id, log, *, gate=False, result=None):
        self.step_id = step_id
        self.log = log
        self.gate = gate
        self.started = threading.Event()
        self.release = threading.Event()
        self.result = result or StepResult(Status.OK, '完成（模拟）')

    def run(self, ctx, params):
        self.log.append(self.step_id)
        self.started.set()
        ctx.note('模拟执行中')
        if self.gate:
            while not self.release.is_set():
                if ctx.wait(0.02):
                    return StepResult(Status.STOPPED, '已停止')
        return self.result

    def abort(self):
        pass


class DragonPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, 'CONFIG', self.root / 'cfg'))
        self.enterContext(patch.object(paths, 'STATE', self.root / 'state'))
        self.enterContext(patch.object(paths, 'LOGS', self.root / 'logs'))

        self.p = p = MainWindow()
        p.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.throw_away, p)
        p.show()
        self.qt.processEvents()
        p.keys.stop()
        self.view = p.pages['dragon']

    def throw_away(self, p):
        """关掉还不够：留着的窗口会让后面每次换主题都变慢，测试越跑越久。"""
        p.close()
        p.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait_until(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.qt.processEvents()
        return predicate()

    def test_generated_from_catalog_with_idle_warnings_and_dynamic_steps(self):
        p = self.p
        v = self.view
        self.assertIs(p.content.currentWidget(), v)
        self.assertIn('dragon', p.sidebar.items)
        self.assertEqual([i.id for i in v.cfg.items], [s.id for s in catalog.STEPS])

        # 启动和盘点是内置的，清单里看不到
        shown = [s for s in catalog.STEPS if not s.locked]
        self.assertEqual(list(v.rows), [s.id for s in shown])
        self.assertEqual([i.id for i in v.queue()], [s.id for s in shown])
        self.assertEqual({s.id for s in catalog.STEPS if s.locked}, {'launch', 'survey'})
        for spec in shown:
            self.assertEqual(v.rows[spec.id].name_lbl.text(), spec.name)
            self.assertEqual(set(v.panels[spec.id].param_widgets), {param.key for param in spec.params})
            self.assertEqual(v.panels[spec.id].default_btn is None, not spec.params)

        # 咖啡按用户要求默认领奖，其余消耗空闲行程的开关默认关闭；三个任务的设置里都要提到“空闲行程”
        for sid, key, expected in (('coffee', 'claim', True), ('vine', 'claim', False), ('rewards', 'coffee', False)):
            panel = v.panels[sid]
            self.assertEqual(panel.param_widgets[key].isChecked(), expected)
            texts = [lbl.text() for lbl in panel.findChildren(QLabel)]
            self.assertTrue(any('空闲行程' in t for t in texts), f'{sid} 应写明消耗空闲行程')

        # 扩展 catalog.STEPS 时页面自动渲染新步骤，无需改页面代码
        extra = catalog.StepSpec(
            'mail', '领邮件', '领取全部未读邮件',
            (catalog.Param('auto', '自动删除已读', 'bool', False),),
            default_on=False,
        )
        new_steps = (*catalog.STEPS, extra)
        new_by_id = {**catalog.BY_ID, 'mail': extra}
        with patch.object(catalog, 'STEPS', new_steps), patch.object(catalog, 'BY_ID', new_by_id):
            rebuilt = dragon_page.DragonPage(p, p.dragon)
            self.addCleanup(rebuilt.deleteLater)
            self.assertIn('mail', rebuilt.rows)
            self.assertIn('auto', rebuilt.panels['mail'].param_widgets)

    def test_clicking_a_task_shows_its_settings(self):
        v = self.view
        self.assertEqual(v.selected, 'training')
        v.select('coffee')
        self.assertIs(v.stack.currentWidget(), v.panels['coffee'])
        self.assertEqual([sid for sid, row in v.rows.items() if row.picked], ['coffee'])

    def test_many_plain_switches_become_a_grid_and_dependents_follow_their_switch(self):
        people = tuple(catalog.Param(f'p{n}', f'同谋{n}', 'bool', True) for n in range(19))
        gift = catalog.StepSpec('gift', '同谋赠礼', '每天送礼', (
            catalog.Param('restock', '缺货补买', 'bool', False, '用古董币买'),
            catalog.Param('restock_max', '最多花多少', 'int', 100, '', 0, 1000, 100),
            *people), spends='gift')
        with patch.object(catalog, 'STEPS', (*catalog.STEPS, gift)), \
             patch.object(catalog, 'BY_ID', {**catalog.BY_ID, 'gift': gift}):
            view = dragon_page.DragonPage(self.p, self.p.dragon)
            self.addCleanup(view.deleteLater)
            panel = view.panels['gift']
            self.assertEqual(len(panel.param_widgets), 21)
            panel.param_widgets['p7'].setChecked(False)
            self.assertFalse(view._item('gift').params['p7'])
            # restock_max 归 restock 管：关着时不能改
            self.assertFalse(panel.param_widgets['restock_max'].isEnabled())
            panel.param_widgets['restock'].setChecked(True)
            self.assertTrue(panel.param_widgets['restock_max'].isEnabled())
            panel.default_btn.click()
            self.assertTrue(panel.param_widgets['p7'].isChecked())
            self.assertEqual(view._item('gift').params, catalog.defaults('gift'))

    def drag(self, row, end_y):
        """从 row 中间按住，拖到队列里 end_y 的高度。"""
        body = self.view.queue_area.widget()
        start = row.mapToGlobal(row.rect().center())
        end = body.mapToGlobal(QPoint(60, end_y))
        def send(kind, where, buttons):
            local = QPointF(row.mapFromGlobal(where))
            self.qt.sendEvent(row, QMouseEvent(kind, local, QPointF(where), Qt.LeftButton, buttons, Qt.NoModifier))
        send(QEvent.MouseButtonPress, start, Qt.LeftButton)
        for n in range(1, 21):
            send(QEvent.MouseMove, start + (end - start) * n / 20, Qt.LeftButton)
        send(QEvent.MouseButtonRelease, end, Qt.NoButton)

    def lift(self, step_id, above):
        """一次次点上移，直到排到 above 前面。不写死次数，清单加了新步骤也不用改。"""
        def place(sid):
            return [i.id for i in self.view.cfg.items].index(sid)
        while place(step_id) > place(above):
            before = place(step_id)
            self.view.panels[step_id].up_btn.click()
            self.assertEqual(place(step_id), before - 1)

    def test_drag_reorders_but_never_above_the_fixed_steps(self):
        v = self.view
        self.drag(v.rows['rewards'], 2)
        order = [i.id for i in v.cfg.items]
        self.assertEqual(order[:3], ['launch', 'survey', 'rewards'])
        self.assertEqual([v.rows_layout.itemAt(n).widget().step_id for n in range(len(order) - 2)], order[2:])
        self.assertEqual([i.id for i in store.load_config(paths.CONFIG).items], order)

    def test_window_opens_in_the_middle_of_the_screen(self):
        w, screen = self.p, self.p.screen().availableGeometry()
        self.assertEqual(w.x(), max(screen.left(), screen.center().x() - w.width() // 2))
        self.assertEqual(w.y(), max(screen.top(), screen.center().y() - w.height() // 2))

    def test_decorative_fonts_ship_with_the_code(self):
        for kind, (file, fallback) in skin.LATIN.items():
            self.assertTrue((skin.FONTS / file).is_file())
            self.assertNotEqual(skin.latin(kind, 20).family(), fallback)

    def test_tasks_can_be_removed_and_added_back_with_their_settings(self):
        v = self.view
        v.panels['training'].param_widgets['reserve'].setValue(90)
        v.select('training')
        v.rows['training'].drop_btn.click()
        self.assertNotIn('training', [i.id for i in v.queue()])
        self.assertTrue(v.rows['training'].isHidden())
        self.assertEqual(v.selected, 'estate')          # 接着显示顶上来的那一项
        self.assertEqual(v.rows['estate'].num_lbl.text(), '01')

        # 存盘再打开还是不在清单里，也不会去做
        saved = {i.id: i for i in store.load_config(paths.CONFIG).items}
        self.assertEqual((saved['training'].listed, saved['training'].enabled), (False, False))
        reopened = dragon_page.DragonPage(self.p, self.p.dragon)
        self.addCleanup(reopened.deleteLater)
        self.assertNotIn('training', [i.id for i in reopened.queue()])

        v.add_btn.click()
        self.assertIs(v.stack.currentWidget(), v.adder)
        self.assertEqual([k for k, card in v.adder.cards.items() if not card.isHidden()], ['training'])
        v.adder.cards['training'].add_btn.click()
        self.assertEqual(v.queue()[-1].id, 'training')
        self.assertTrue(v.queue()[-1].enabled)
        self.assertTrue(v.rows['training'].check.isChecked())
        self.assertEqual(v.queue()[-1].params['reserve'], 90)
        self.assertEqual(v.selected, 'training')

    def test_empty_queue_still_runs_the_builtin_steps(self):
        v = self.view
        for step_id in list(v.rows):
            v.rows[step_id].drop_btn.click()
        self.assertEqual(v.queue(), [])
        self.assertIs(v.stack.currentWidget(), v.adder)
        done = []
        box = FakeToolbox(0.0)
        for s in catalog.STEPS:
            box.runners[s.id] = RecordingGateRunner(s.id, done)
        self.p.dragon.make_toolbox = lambda cfg: box
        v.start_btn.click()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(done, ['launch', 'survey'])

    def test_finish_choice_is_saved_and_closes_the_game(self):
        v = self.view
        fail = {'estate': StepResult(Status.FAILED, '未找到房产派遣按钮')}
        # (选项, 有没有任务失败, 应不应该退出游戏)
        for index, results, closes in ((0, {}, False), (1, {}, True), (1, fail, False), (2, fail, True)):
            with self.subTest(index=index, failed=bool(results)):
                v.finish_box.setCurrentIndex(index)
                saved: QueueConfig = store.load_config(paths.CONFIG)
                self.assertEqual((saved.close_game, saved.close_on_fail), v.FINISH[index][1:])
                store.Progress(paths.STATE, 5).clear()
                box = FakeToolbox(0.0, **results)
                self.p.dragon.make_toolbox = lambda cfg, box=box: box
                v.start_btn.click()
                self.assertTrue(self.wait_until(lambda: not self.p.dragon.active and v.stop_btn.isHidden()))
                self.assertEqual('close' in box.world.log, closes)
                lines = [v.log_list.item(i).text() for i in range(v.log_list.count())]
                self.assertEqual(any('退出游戏 · 游戏已关闭' in t for t in lines), closes)
                v.log_list.clear()

    def test_demo_mode_banner_tracks_env_var(self):
        with patch.dict(os.environ, {'DRAGON_FAKE': '1'}):
            demo_view = dragon_page.DragonPage(self.p, self.p.dragon)
            self.addCleanup(demo_view.deleteLater)
            self.assertFalse(demo_view.demo_banner.isHidden())
            self.assertIn('演示模式，不会操作游戏', demo_view.demo_title.text())

        env_no_fake = {k: v for k, v in os.environ.items() if k != 'DRAGON_FAKE'}
        with patch.dict(os.environ, env_no_fake, clear=True):
            real_view = dragon_page.DragonPage(self.p, self.p.dragon)
            self.addCleanup(real_view.deleteLater)
            self.assertTrue(real_view.demo_banner.isHidden())

    def test_builtin_steps_cannot_be_turned_off_moved_or_removed(self):
        v = self.view
        # 第一个可移动的步骤不能上移超过内置步骤
        self.assertEqual([i.id for i in v.cfg.items[:2]], ['launch', 'survey'])
        second_id = v.cfg.items[2].id
        self.assertFalse(v.panels[second_id].up_btn.isEnabled())

        # 直接调用内部方法也无法取消或移动 launch
        v._on_toggle_step('launch', False)
        v._move_step('launch', 1)
        v._move_step(second_id, -1)
        v.drop('launch')
        self.assertEqual(v.cfg.items[0].id, 'launch')
        self.assertTrue(v.cfg.items[0].enabled)

    def test_edits_save_and_persist_after_reopen(self):
        v = self.view
        # 修改勾选、顺序、参数和全局选项
        v.rows['estate'].check.setChecked(False)
        v.rows['coffee'].check.setChecked(True)
        self.lift('rewards', 'vine')
        v.panels['training'].param_widgets['reserve'].setValue(90)
        v.panels['training'].param_widgets['tier'].setCurrentIndex(2)
        v.panels['training'].param_widgets['double'].setChecked(False)
        v.panels['coffee'].param_widgets['claim'].setChecked(True)
        v.panels['coffee'].param_widgets['budget'].setValue(60)
        v.finish_box.setCurrentIndex(2)

        expected_order = [i.id for i in v.cfg.items]
        self.assertLess(expected_order.index('rewards'), expected_order.index('vine'))

        # 重新打开页面，确认配置全部保留
        reopened = dragon_page.DragonPage(self.p, self.p.dragon)
        self.addCleanup(reopened.deleteLater)
        self.assertEqual([i.id for i in reopened.cfg.items], expected_order)
        by_id = {i.id: i for i in reopened.cfg.items}
        self.assertFalse(by_id['estate'].enabled)
        self.assertTrue(by_id['coffee'].enabled)
        self.assertEqual(by_id['training'].params['reserve'], 90)
        self.assertEqual(by_id['training'].params['tier'], 2)
        self.assertFalse(by_id['training'].params['double'])
        self.assertTrue(by_id['coffee'].params['claim'])
        self.assertEqual(by_id['coffee'].params['budget'], 60)
        self.assertEqual(reopened.finish_box.currentIndex(), 2)

    def test_mid_run_live_edits_affect_remaining_steps_and_lock_active_and_done(self):
        v = self.view
        executed = []
        box = FakeToolbox(0.0)
        gate_training = RecordingGateRunner('training', executed, gate=True)
        gate_rewards = RecordingGateRunner('rewards', executed, gate=True)
        for s in catalog.STEPS:
            if s.id == 'training':
                box.runners[s.id] = gate_training
            elif s.id == 'rewards':
                box.runners[s.id] = gate_rewards
            else:
                box.runners[s.id] = RecordingGateRunner(s.id, executed)
        self.p.dragon.make_toolbox = lambda cfg: box

        # 默认勾选：launch, training, estate, rewards
        v.start_btn.click()
        self.assertTrue(gate_training.started.wait(2))
        self.assertTrue(self.wait_until(lambda: v._running_id == 'training'))

        # 运行中开始按钮变为「暂停」，旁边出现「停止 F8」
        self.assertEqual(v.start_btn.text(), '暂停')
        self.assertFalse(v.stop_btn.isHidden())
        self.assertIn('F8', v.stop_btn.text())

        # 正在运行(training)的步骤锁住，不可改动
        self.assertFalse(v.rows['training'].check.isEnabled())
        self.assertFalse(v.panels['training'].up_btn.isEnabled())
        self.assertFalse(v.panels['training'].down_btn.isEnabled())
        self.assertFalse(v.panels['training'].param_widgets['reserve'].isEnabled())

        # 未开始的 estate 不能上移覆盖正在运行的 training，但可以取消勾选
        self.assertFalse(v.panels['estate'].up_btn.isEnabled())
        self.assertTrue(v.rows['estate'].check.isEnabled())

        # R18：运行途中取消 estate、勾选 coffee、把 rewards 移到 coffee 前面，必须整体替换 cfg.items
        before_list = v.cfg.items
        v.rows['estate'].check.setChecked(False)
        self.assertIsNot(v.cfg.items, before_list)

        v.rows['coffee'].check.setChecked(True)
        self.lift('rewards', 'coffee')
        order_now = [i.id for i in v.cfg.items]
        self.assertLess(order_now.index('rewards'), order_now.index('coffee'))

        # 放行 training，待 rewards 运行中时验证非锁定且已做完的 training 仍然锁住
        gate_training.release.set()
        self.assertTrue(gate_rewards.started.wait(2))
        self.assertTrue(self.wait_until(lambda: v._running_id == 'rewards'))
        self.assertFalse(v.rows['training'].check.isEnabled())
        self.assertFalse(v.panels['training'].up_btn.isEnabled())
        self.assertFalse(v.panels['training'].down_btn.isEnabled())
        self.assertFalse(v.panels['training'].param_widgets['reserve'].isEnabled())

        # 放行 rewards，验证剩余步骤按最新列表执行
        gate_rewards.release.set()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(executed, ['launch', 'survey', 'training', 'rewards', 'coffee'])
        self.assertEqual(v.start_btn.text(), '开始一条龙')
        self.assertTrue(v.rows['training'].check.isEnabled())
        self.assertIn('全部完成', v.last_run_label.text())

    def test_failed_step_displays_reason_and_supports_single_step_retry(self):
        v = self.view
        box_fail = FakeToolbox(0.0, estate=StepResult(Status.FAILED, '未找到房产派遣按钮'))
        self.p.dragon.make_toolbox = lambda cfg: box_fail

        v.start_btn.click()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))

        estate_row, estate = v.rows['estate'], v.panels['estate']
        self.assertTrue(self.wait_until(lambda: v.selected == 'estate'))    # 自动翻到失败的任务
        self.assertEqual(estate_row.status_lbl.text(), '失败')
        self.assertFalse(estate.fail_wrap.isHidden())
        self.assertIn('未找到房产派遣按钮', estate.fail_reason_lbl.text())
        self.assertTrue(estate.retry_btn.isEnabled())

        # 点“只重做这一项”：先确认游戏开着，再只做 estate，并清除失败条
        rerun_log = []
        box_ok = FakeToolbox(0.0)
        for s in catalog.STEPS:
            box_ok.runners[s.id] = RecordingGateRunner(s.id, rerun_log)
        self.p.dragon.make_toolbox = lambda cfg: box_ok

        estate.retry_btn.click()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(rerun_log, ['launch', 'estate'])
        self.assertEqual(estate_row.status_lbl.text(), '已完成')
        self.assertTrue(estate.fail_wrap.isHidden())

    def test_stop_button_stops_run_and_restores_ui(self):
        v = self.view
        executed = []
        gate = RecordingGateRunner('launch', executed, gate=True)
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        self.p.dragon.make_toolbox = lambda cfg: box

        v.start_btn.click()
        self.assertTrue(gate.started.wait(2))
        self.assertTrue(self.wait_until(lambda: v.start_btn.text() == '暂停'))

        v.stop_btn.click()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(self.p.dragon.outcome.status, Status.STOPPED)
        self.assertTrue(self.wait_until(lambda: v.start_btn.text() == '开始一条龙'))
        self.assertTrue(v.stop_btn.isHidden())
        self.assertIn('已停止', v.last_run_label.text())

    def run_paused(self):
        v = self.view
        gate = RecordingGateRunner('launch', [], gate=True)
        box = FakeToolbox(0.0)
        box.runners['launch'] = gate
        self.p.dragon.make_toolbox = lambda cfg: box
        v.start_btn.click()
        self.assertTrue(gate.started.wait(2))
        self.assertTrue(self.wait_until(lambda: v.start_btn.text() == '暂停'))
        v.start_btn.click()
        return gate

    def test_f10_toggles_pause_once_per_press(self):
        from dragon.pause import PAUSE
        v, held = self.view, set()
        with patch('dragon.controller.Controller._front_game'), patch.object(Hotkeys, 'down', side_effect=lambda key: key in held):
            def press():
                held.add(F10)
                for _ in range(5):          # 按住不放只算一次
                    self.p.keys.look()
                held.clear()
                self.p.keys.look()
            press()
            self.assertFalse(PAUSE.paused)  # 没在运行时不理
            gate = self.run_paused()
            for text, paused in (('暂停', False), ('继续', True), ('暂停', False)):
                press()
                self.assertEqual((v.start_btn.text(), PAUSE.paused), (text, paused))
                self.assertEqual(v.overlay.state.startswith('已暂停'), paused)
            self.assertTrue(self.p.dragon.active)
            v.stop_btn.click()              # 正在停止时不能再暂停，否则停不下来
            press()
            self.assertFalse(PAUSE.paused)
        gate.release.set()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))

    def test_control_file_pauses_and_resumes_like_f10(self):
        from dragon.pause import PAUSE
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder, patch('dragon.controller.Controller._front_game'), \
                patch('dragon.controller.CONTROL', Path(folder) / 'control.txt') as control, patch('dragon.controller.DEBUG', True):
            gate = self.run_paused()
            for want, paused in (('resume', False), ('pause', True), ('pause', True), ('别的', True), ('resume', False)):
                control.write_text(want, encoding='utf-8')
                self.p.dragon.remote()
                self.assertFalse(control.exists())
                self.assertEqual(PAUSE.paused, paused)
        gate.release.set()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))

    def test_pause_keeps_the_run_and_continue_resumes_in_place(self):
        from dragon.pause import PAUSE
        v = self.view
        with patch('dragon.controller.Controller._front_game') as front:
            gate = self.run_paused()
            self.assertTrue(PAUSE.paused)
            self.assertTrue(self.p.dragon.active)
            self.assertEqual(v.start_btn.text(), '继续')
            self.assertTrue(v.overlay.state.startswith('已暂停'))
            self.assertTrue(any('已暂停' in v.log_list.item(i).text() for i in range(v.log_list.count())))
            v.start_btn.click()
            self.assertFalse(PAUSE.paused)
            self.assertEqual(v.start_btn.text(), '暂停')
            front.assert_called_once_with()
        gate.release.set()
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(self.p.dragon.outcome.status, Status.OK)

    def test_stop_while_paused_releases_the_gate(self):
        from dragon.pause import PAUSE
        v = self.view
        self.run_paused()
        self.assertTrue(PAUSE.paused)
        v.stop_btn.click()
        self.assertFalse(PAUSE.paused)
        self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        self.assertEqual(self.p.dragon.outcome.status, Status.STOPPED)

    def test_reset_today_requires_confirmation(self):
        v = self.view
        with patch.object(store.Progress, 'clear') as clear, \
             patch('dragon.page.QMessageBox.question', return_value=QMessageBox.No):
            v.reset_today_btn.click()
            clear.assert_not_called()

        with patch.object(store.Progress, 'clear') as clear, \
             patch('dragon.page.QMessageBox.question', return_value=QMessageBox.Yes):
            v.reset_today_btn.click()
            clear.assert_called_once_with()
            self.assertIn('清空', v.last_run_label.text())

    def test_engine_exception_recovers_page_and_shows_reason(self):
        v = self.view
        self.p.dragon.make_toolbox = lambda cfg: FakeToolbox(0.0)
        with patch('dragon.engine.Engine.run', side_effect=RuntimeError('模拟编排异常')):
            v.start_btn.click()
            self.assertTrue(self.wait_until(lambda: not self.p.dragon.active))
        # 结束信号先清“运行中”，界面随后才改按钮；电脑忙时两步之间会隔一拍
        self.assertTrue(self.wait_until(lambda: v.start_btn.text() == '开始一条龙'))
        self.assertIn('模拟编排异常', v.last_run_label.text())
        logs = [v.log_list.item(i).text() for i in range(v.log_list.count())]
        self.assertTrue(any('模拟编排异常' in line for line in logs))

    def test_tabs_and_theme_switching(self):
        p = self.p
        v = self.view
        p.sidebar.items['tasks'].click()
        self.assertIs(p.content.currentWidget(), p.pages['tasks'])

        p.sidebar.items['dragon'].click()
        self.assertIs(p.content.currentWidget(), v)

        # 浅色 / 深色切换不报错并更新状态
        theme = p.pages['settings'].theme
        for index, dark in ((1, False), (0, True)):
            theme.setCurrentIndex(index)
            self.qt.processEvents()
            self.assertEqual(isDarkTheme(), dark)
            self.assertEqual(prefs.load(paths.CONFIG).theme, theme.currentData())

    def test_profile_switcher_create_clone_switch_and_delete(self):
        v = self.view
        self.assertEqual(v.profile_box.currentData(), '默认')
        self.assertFalse(v.profile_del_btn.isEnabled())

        v.panels['training'].param_widgets['reserve'].setValue(90)
        with patch('dragon.page.QInputDialog.getText', return_value=('周末方案', True)):
            v.profile_clone_btn.click()
        self.assertEqual(v.profile_box.currentData(), '周末方案')
        self.assertTrue(v.profile_del_btn.isEnabled())
        self.assertEqual(v._item('training').params['reserve'], 90)

        with patch('dragon.page.QInputDialog.getText', return_value=('新建方案', True)):
            v.profile_new_btn.click()
        self.assertEqual(v.profile_box.currentData(), '新建方案')
        self.assertEqual(v._item('training').params['reserve'], 0)

        # 切回默认方案，参数恢复为 90
        self.assertTrue(v.switch_profile('默认'))
        self.assertEqual(v._item('training').params['reserve'], 90)

        # 切到新建方案并删除，自动回退且从列表移除
        self.assertTrue(v.switch_profile('新建方案'))
        with patch('dragon.page.QMessageBox.question', return_value=QMessageBox.Yes):
            v.profile_del_btn.click()
        self.assertNotIn('新建方案', v.profiles.list_profiles())

    def test_settings_controls_persist_and_f12_toggles_debug_overlay(self):
        from dragon.window import F12
        p = self.p
        s = p.pages['settings']

        # 做完后动作与单步失败策略落盘保存
        s.after_run_box.setCurrentIndex(3)   # shutdown
        s.on_fail_box.setCurrentIndex(0)     # stop
        loaded = prefs.load(paths.CONFIG)
        self.assertEqual(loaded.after_run, 'shutdown')
        self.assertEqual(loaded.on_fail, 'stop')

        # F12 切换调试识别框，同步设置开关与 overlay.set_mode（若存在）
        modes = []
        self.view.overlay.set_mode = modes.append
        p._on_key(F12)
        self.assertTrue(p.prefs.debug_overlay)
        self.assertTrue(s.debug_overlay_switch.isChecked())
        self.assertEqual(modes[-1], 'debug_boxes')

        p._on_key(F12)
        self.assertFalse(p.prefs.debug_overlay)
        self.assertFalse(s.debug_overlay_switch.isChecked())
        self.assertEqual(modes[-1], 'status')

    def test_update_check_banners_and_diagnostic_export_button(self):
        from dragon import evidence, updater
        p = self.p
        about = p.pages['about']
        settings = p.pages['settings']

        # 模拟更新检查返回新版本：关于页与设置页都显示提示且不自动执行任何文件
        res = updater.UpdateResult('update_available', '1.0.0', '1.2.0', '修复若干问题',
                                   'https://github.com/Lee-creator246/SPH/releases/tag/v1.2.0')
        p.update_checked.emit(res)
        self.qt.processEvents()
        self.assertFalse(about.update_banner.isHidden())
        self.assertIn('1.2.0', about.update_banner_title.text())
        self.assertFalse(settings.open_release_btn.isHidden())

        # 一键导出诊断包按钮调用 dragon.evidence.export_diagnostic_zip
        fake_zip = self.root / 'diag.zip'
        fake_zip.write_bytes(b'PK')
        with patch.object(evidence, 'export_diagnostic_zip', create=True, return_value=fake_zip) as export_fn, \
             patch('dragon.settings.open_folder') as open_fn:
            settings.export_diag_btn.click()
            export_fn.assert_called_once_with()
            open_fn.assert_called_once_with(fake_zip.parent)
            self.assertIn('diag.zip', settings.diag_status_lbl.text())


if __name__ == '__main__':
    unittest.main()
