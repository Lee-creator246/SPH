"""一条龙界面：左边排任务，中间调设置，右边看记录。任务和设置都按 catalog 自动生成。

启动游戏、资源盘点是内置步骤：每次开始都先做，不占清单的位置。
"""
from __future__ import annotations

from dataclasses import replace
import os
import time

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QInputDialog, QListWidget, QMessageBox,
                               QStackedWidget, QWidget)
from qfluentwidgets import FluentIcon as Icon, isDarkTheme

from .kit import (Button, Check, Choice, Glyph, Number, caption, colors, font, label, layout, rule, scroll,
                  surface, toggle)

from . import catalog, paths, skin, store
from .cli import Options
from .contracts import QueueConfig, QueueItem, Status
from .i18n import t, tr_text
from .journal import open_folder
from .profiles import ProfileManager


SPENDS = {'energy': '体力', 'idle': '空闲行程', 'gift': '礼物'}
_SPEND_KEYS = {'energy': 'dragon.spend.energy', 'idle': 'dragon.spend.idle', 'gift': 'dragon.spend.gift'}


def _step_name(spec: catalog.StepSpec) -> str:
    return t(f'step.{spec.id}.name', default=spec.name)


def _step_hint(spec: catalog.StepSpec) -> str:
    return t(f'step.{spec.id}.hint', default=spec.hint)


def _param_label(step_id: str, p: catalog.Param) -> str:
    return t(f'param.{step_id}.{p.key}', default=p.label)


def _param_hint(step_id: str, p: catalog.Param) -> str:
    return t(f'param.{step_id}.{p.key}.hint', default=p.hint) if p.hint else ''


def _choice_text(step_id: str, p: catalog.Param, choice_val, fallback: str) -> str:
    if p.key in ('tier', 'weekly_tier') and isinstance(choice_val, int):
        return t(f'param.tier.{choice_val}', default=fallback)
    if p.key == 'difficulty' and choice_val == 0:
        return t('param.tier.0', default=fallback)
    if choice_val == '':
        return t('common.unset', default=fallback)
    if isinstance(choice_val, str):
        return t(f'param.{step_id}.{p.key}.{choice_val}', default=tr_text(fallback))
    return tr_text(fallback)


def _is_fake_mode() -> bool:
    return bool(os.environ.get('DRAGON_FAKE'))


def _normalize_config(cfg: QueueConfig) -> QueueConfig:
    """补齐新增步骤、移除未知步骤；内置步骤排在最前面，移出清单的排在最后。"""
    steps = catalog.STEPS
    by_id = catalog.BY_ID
    had_items = bool(cfg.items)
    seen = set()
    ordered = []
    for item in cfg.items:
        if item.id not in by_id or item.id in seen:
            continue
        seen.add(item.id)
        spec = by_id[item.id]
        params = catalog.defaults(item.id)
        if isinstance(item.params, dict):
            params.update({k: v for k, v in item.params.items() if k in params})
        listed = spec.locked or item.listed
        ordered.append(QueueItem(item.id, spec.locked or (listed and bool(item.enabled)), params, listed))
    for spec in steps:
        if spec.id not in seen:
            seen.add(spec.id)
            enabled = True if spec.locked else (False if had_items else spec.default_on)
            ordered.append(QueueItem(spec.id, enabled, catalog.defaults(spec.id), spec.locked or not had_items))
    ordered.sort(key=lambda i: 0 if by_id[i.id].locked else 1 if i.listed else 2)
    cfg.items = ordered
    return cfg


def _format_summary(spec: catalog.StepSpec, params: dict) -> str:
    """根据步骤定义与当前参数自动生成一行摘要。"""
    if not spec.params:
        return _step_hint(spec)
    parts = []
    has_claim = any(p.key == 'claim' and p.kind == 'bool' for p in spec.params)
    claim_on = bool(params.get('claim', False)) if has_claim else True
    for p in spec.params:
        val = params.get(p.key, p.default)
        p_label = _param_label(spec.id, p)
        if p.kind == 'choice':
            if val == '':
                continue
            raw_text = dict(p.choices).get(val, str(val))
            text = _choice_text(spec.id, p, val, raw_text)
            if val == p.default and p.key == 'tier':
                continue
            if ' · ' in text:
                text = text.split(' · ')[-1]
            parts.append(text)
        elif p.kind == 'int':
            if p.key == 'budget' and has_claim and not claim_on:
                continue
            parts.append(f'{p_label} {val}')
        elif p.kind == 'bool':
            if p.key == 'claim':
                parts.append(t('dragon.summary.claim_on') if val else t('dragon.summary.claim_off'))
            elif val and not p.default:
                parts.append(p_label)
            elif not val and p.default:
                parts.append(t('dragon.summary.disable_prefix', label=p_label))
    return ' · '.join(parts) if parts else _step_hint(spec)


def _record_state(rec) -> tuple[str, bool]:
    """兼容 StepResult 或 dict 形式的今日进度记录。"""
    if rec is None:
        return '', False
    if isinstance(rec, dict):
        return str(rec.get('status', '')), bool(rec.get('uncertain', False))
    status = getattr(rec, 'status', '')
    if hasattr(status, 'value'):
        status = status.value
    return str(status), bool(getattr(rec, 'uncertain', False))


class TaskRow(QFrame):
    """清单里的一项：勾选、名字、一行摘要、状态、移出。点一下在中间打开它的设置，按住可以拖动排序。"""

    HEIGHT = 52     # 默认窗口里要放得下 8 项
    NARROW = 250    # 比这窄就收起序号，把地方留给名字

    def __init__(self, spec: catalog.StepSpec, item: QueueItem, page: 'DragonPage'):
        super().__init__()
        self.spec = spec
        self.step_id = spec.id
        self.page = page
        self.state = 'wait'
        self.picked = False
        self._tone = 'dim'
        self._hover = False
        self._press = None
        self._dragging = False
        self.setFixedHeight(self.HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f'{_step_name(spec)} {t("nav.settings")}')

        row = layout(self, True, (12, 6, 17, 6), 8)
        self.check = skin.Tick(bool(item.enabled))
        self.check.setAccessibleName(_step_name(spec))
        self.check.setToolTip(t('dragon.row.enable_tip'))
        self.check.toggled.connect(lambda checked: self.page._on_toggle_step(self.step_id, checked))
        row.addWidget(self.check)

        self.num_lbl = label('', 30)
        self.num_lbl.setFont(skin.latin('number', 32))
        self.num_lbl.setFixedWidth(26)
        row.addWidget(self.num_lbl)
        texts = layout(None, gap=1)
        texts.setAlignment(Qt.AlignVCenter)
        self.name_lbl = label(_step_name(spec), 15, elide=True)
        self.name_lbl.setFont(font(15, True, serif=True))
        texts.addWidget(self.name_lbl)
        self.summary_lbl = label(_format_summary(spec, item.params), 12, ink='dim', elide=True)
        texts.addWidget(self.summary_lbl)
        row.addLayout(texts, 1)

        self.status_lbl = label('', 12, True)
        self.status_lbl.setAlignment(Qt.AlignCenter)
        self.status_lbl.setFixedHeight(22)
        row.addWidget(self.status_lbl, 0, Qt.AlignVCenter)
        self.drop_btn = skin.Cross()
        self.drop_btn.setAccessibleName(_step_name(spec))
        self.drop_btn.setToolTip(t('dragon.row.drop_tip'))
        self.drop_btn.clicked.connect(lambda: self.page.drop(self.step_id))
        row.addWidget(self.drop_btn, 0, Qt.AlignVCenter)

    def retranslate(self):
        name = _step_name(self.spec)
        self.setAccessibleName(f'{name} {t("nav.settings")}')
        self.name_lbl.setText(name)
        self.check.setToolTip(t('dragon.row.enable_tip'))
        self.drop_btn.setToolTip(t('dragon.row.drop_tip'))
        if self.state in ('wait', 'ok'):
            self.summary_lbl.setText(self.page.summary_of(self.step_id))
        if self.status_lbl.text():
            self.status_lbl.setText(tr_text(self.status_lbl.text()))

    # 状态 ----------------------------------------------------------------
    def set_status(self, state: str, text: str, tone: str = 'dim', detail: str = ''):
        """state 给进度条用；detail 是第二行，不给就显示设置摘要。"""
        self.state = state
        self._tone = tone
        self.status_lbl.setText(text)
        self.summary_lbl.setText(detail or self.page.summary_of(self.step_id))
        self.apply_theme()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.num_lbl.setVisible(self.width() >= self.NARROW)

    def set_picked(self, on: bool):
        self.picked = self.check.picked = self.drop_btn.picked = on
        self.apply_theme()

    def apply_theme(self):
        c = colors()
        ink, dim = (c['pickink'], c['pickdim']) if self.picked else (c['ink'], c['dim'])
        for lbl, color in ((self.name_lbl, ink), (self.summary_lbl, dim), (self.num_lbl, dim)):
            lbl.setStyleSheet(f'color:{color}; background:transparent; border:none')
        # 状态字垫一块墨黑底，在银白、钴蓝两种卡片上都看得清
        tone = skin.DARK['dim' if self._tone == 'dim' else self._tone]
        self.status_lbl.setStyleSheet(f'color:{tone}; background:rgba(4,6,13,205); border:none; padding:2px 8px'
                                      if self.status_lbl.text() else 'background:transparent; border:none')
        self.update()

    def paintEvent(self, _event):
        c = colors()
        p = QPainter(self)
        side = c[self._tone] if self.state in ('running', 'failed', 'warn') else c['gold'] if self.picked else c['script']
        skin.paint_row(p, self.rect(), picked=self.picked, on=self.check.isChecked(),
                       hover=self._hover, side=side)
        if self.hasFocus() and not self.picked:
            p.setPen(QColor(c['gold']))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5))

    # 鼠标和键盘 ------------------------------------------------------------
    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press = event.globalPosition().toPoint()
            self.page.select(self.step_id)

    def mouseMoveEvent(self, event):
        if self._press is None:
            return
        here = event.globalPosition().toPoint()
        if not self._dragging and (here - self._press).manhattanLength() < QApplication.startDragDistance():
            return
        self._dragging = True
        self.setCursor(Qt.ClosedHandCursor)
        self.page.drag_to(self.step_id, here)

    def mouseReleaseEvent(self, event):
        self._press = None
        self._dragging = False
        self.setCursor(Qt.PointingHandCursor)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.page.select(self.step_id)
        elif event.key() == Qt.Key_Space and self.check.isEnabled():
            self.check.toggle()
        elif event.modifiers() & Qt.AltModifier and event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.page._move_step(self.step_id, -1 if event.key() == Qt.Key_Up else 1)
        else:
            super().keyPressEvent(event)


class TaskPanel(QWidget):
    """一个任务的全部设置，按 catalog 的 Param 自动生成。

    一条龙页放在中间；单项任务页放在最右一栏（slim），那里窄，只留设置本身。
    """

    GRID_FROM = 3       # 连续这么多个没有说明的开关，改排成多列勾选格

    def __init__(self, spec: catalog.StepSpec, item: QueueItem, page: 'DragonPage', slim: bool = False):
        super().__init__()
        self.spec = spec
        self.step_id = spec.id
        self.page = page
        self.slim = slim
        self._locked = False
        self.param_widgets: dict[str, QWidget] = {}
        self._param_labels: dict[str, tuple[object, object, catalog.Param]] = {}
        self.banner = None
        self.intro_lbl = None
        self.no_params_lbl = None

        root = layout(self, margins=(0, 0, 0, 0) if slim else (24, 16, 14, 14), gap=10)
        self.up_btn = self.down_btn = self.default_btn = None
        self._build_head(root)
        if not slim:
            rule(root)

        area = scroll()
        root.addWidget(area, 1)
        self.form = layout(area.widget(), margins=(0, 0, 10, 8), gap=0)
        self.form.setAlignment(Qt.AlignTop)
        if spec.params:
            self._build_form(item)
        else:
            self.form.addSpacing(10)
            self.no_params_lbl = caption(t('dragon.panel.no_params'))
            self.form.addWidget(self.no_params_lbl)
        self._sync_dependencies(item.params)
        self.apply_theme()

    def _intro_text(self) -> str:
        spec = self.spec
        hint = _step_hint(spec)
        intro = f'{hint}。' if hint and hint[-1] not in '。！？.!' else f'{hint} ' if hint and hint[-1] in '.!' else hint
        spends = t('dragon.panel.spends', resource=t(_SPEND_KEYS[spec.spends])) if spec.spends in _SPEND_KEYS else ''
        limit = t('dragon.panel.timeout', minutes=spec.timeout_min)
        return f'{intro}{spends}{limit}'

    def _build_head(self, root):
        spec, page = self.spec, self.page
        if spec.params:
            self.default_btn = Button('secondary', t('common.restore_default'), Icon.RETURN,
                                      lambda: page.restore_defaults(self.step_id), 30)
            self.default_btn.setToolTip(t('dragon.panel.restore_tip'))
        self.fail_wrap = QFrame()
        self.fail_wrap.setObjectName('dragonFailBar')
        self.fail_wrap.hide()
        if self.slim:
            return
        head = layout(None, True, gap=8)
        self.banner = skin.Banner(_step_name(spec), skin.english(spec.id))
        head.addWidget(self.banner, 1)
        self.up_btn = Button('small', '', Icon.UP, lambda: page._move_step(self.step_id, -1), 30)
        self.down_btn = Button('small', '', Icon.DOWN, lambda: page._move_step(self.step_id, 1), 30)
        for btn, key in ((self.up_btn, 'common.move_up'), (self.down_btn, 'common.move_down')):
            action = t(key)
            btn.setFixedWidth(30)
            btn.setToolTip(t('dragon.panel.move_tip', action=action))
            btn.setAccessibleName(f'{action} {_step_name(spec)}')
            head.addWidget(btn)
        if self.default_btn is not None:
            head.addWidget(self.default_btn)
        head.addSpacing(10)
        root.addLayout(head)

        self.intro_lbl = caption(self._intro_text())
        root.addWidget(self.intro_lbl)

        # 失败原因与单项重做条（默认隐藏）
        fail_row = layout(self.fail_wrap, True, (12, 8, 10, 8), 10)
        fail_row.addWidget(Glyph(Icon.INFO, 'danger', 15), 0, Qt.AlignVCenter)
        self.fail_reason_lbl = label('', 13, ink='danger', wrap=True)
        fail_row.addWidget(self.fail_reason_lbl, 1, Qt.AlignVCenter)
        self.retry_btn = Button('secondary', t('common.retry_one'), Icon.SYNC, lambda: page.run_one(self.step_id), 30)
        self.retry_btn.setAccessibleName(f'{t("common.retry_one")} {_step_name(spec)}')
        fail_row.addWidget(self.retry_btn, 0, Qt.AlignVCenter)
        root.addWidget(self.fail_wrap)

    def _build_form(self, item: QueueItem):
        params, i, first = self.spec.params, 0, True
        while i < len(params):
            run = i
            while run < len(params) and params[run].kind == 'bool' and not params[run].hint:
                run += 1
            if not first:
                rule(self.form)
            first = False
            if run - i >= self.GRID_FROM:
                self._add_grid(params[i:run], item.params)
                i = run
            else:
                self._add_row(params[i], item.params.get(params[i].key, params[i].default))
                i += 1

    def _add_grid(self, group, values):
        grid = QGridLayout()
        grid.setContentsMargins(0, 12, 0, 12)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        for n, p in enumerate(group):
            box = Check(_param_label(self.step_id, p))
            box.setChecked(bool(values.get(p.key, p.default)))
            box.toggled.connect(lambda v, k=p.key: self.page._on_param_changed(self.step_id, k, bool(v)))
            self.param_widgets[p.key] = box
            self._param_labels[p.key] = (box, None, p)
            grid.addWidget(box, *divmod(n, 2 if self.slim else 3))
        self.form.addLayout(grid)

    def _add_row(self, p: catalog.Param, value):
        # 从属的设置（例如「优先周本」下面的周本、难度）往里缩一点
        row = layout(None, True, (18 if self._parent_of(p) else 0, 11, 0, 11), 14)
        texts = layout(None, gap=3)
        title_lbl = label(_param_label(self.step_id, p), 14, True, wrap=self.slim)
        texts.addWidget(title_lbl)
        hint_lbl = None
        if p.hint:
            hint_lbl = label(_param_hint(self.step_id, p), 12, ink='dim', wrap=True)
            texts.addWidget(hint_lbl)
        self._param_labels[p.key] = (title_lbl, hint_lbl, p)
        stacked = self.slim and p.kind == 'choice'     # 窄栏里下拉框放到说明下面，占满一行
        if stacked:
            row = layout(None, margins=(row.contentsMargins().left(), 11, 0, 11), gap=8)
            row.addLayout(texts)
        else:
            row.addLayout(texts, 1)
        change = self.page._on_param_changed
        if p.kind == 'bool':
            widget = toggle(bool(value), f'{_step_name(self.spec)} · {_param_label(self.step_id, p)}')
            widget.checkedChanged.connect(lambda v, k=p.key: change(self.step_id, k, bool(v)))
        elif p.kind == 'int':
            widget = Number()
            widget.setRange(p.low, p.high)
            widget.setSingleStep(max(1, p.step))
            widget.setValue(int(value))
            wide = 138 if p.high < 10000 else 164   # 六位数要更宽，不然最后一位被按钮挡住
            widget.snug() if self.slim else widget.setFixedWidth(wide)
            widget.valueChanged.connect(lambda v, k=p.key: change(self.step_id, k, int(v)))
            if p.step > 1:
                def snap(w=widget, param=p):
                    val = w.value()
                    fixed = max(param.low, min(param.high, param.low + round((val - param.low) / param.step) * param.step))
                    if fixed != val:
                        w.setValue(fixed)
                widget.editingFinished.connect(snap)
        elif p.kind == 'choice':
            widget = Choice()
            for choice_val, text in p.choices:
                widget.addItem(_choice_text(self.step_id, p, choice_val, text), userData=choice_val)
            widget.setCurrentIndex(self._choice_index(p, value))
            widget.currentIndexChanged.connect(lambda _i, w=widget, k=p.key: change(self.step_id, k, w.currentData()))
        else:
            widget = label(str(value), 12, ink='dim')
        widget.setAccessibleName(f'{_step_name(self.spec)} · {_param_label(self.step_id, p)}')
        self.param_widgets[p.key] = widget
        row.addWidget(widget, 0, Qt.AlignTop if stacked else Qt.AlignVCenter)
        self.form.addLayout(row)

    def retranslate(self):
        name = _step_name(self.spec)
        if self.banner is not None:
            self.banner.set_text(name)
        if self.intro_lbl is not None:
            self.intro_lbl.setText(self._intro_text())
        if self.no_params_lbl is not None:
            self.no_params_lbl.setText(t('dragon.panel.no_params'))
        if self.default_btn is not None:
            self.default_btn.setText(t('common.restore_default'))
            self.default_btn.setToolTip(t('dragon.panel.restore_tip'))
        if self.up_btn is not None:
            self.up_btn.setToolTip(t('dragon.panel.move_tip', action=t('common.move_up')))
        if self.down_btn is not None:
            self.down_btn.setToolTip(t('dragon.panel.move_tip', action=t('common.move_down')))
        if not self.slim:
            self.retry_btn.setText(t('common.retry_one'))
        item = self.page._item(self.step_id)
        for key, (title_widget, hint_lbl, p) in self._param_labels.items():
            title_widget.setText(_param_label(self.step_id, p))
            if hint_lbl is not None:
                hint_lbl.setText(_param_hint(self.step_id, p))
            if p.kind == 'choice':
                w = self.param_widgets[key]
                val = item.params.get(key, p.default)
                with QSignalBlocker(w):
                    w.clear()
                    for choice_val, text in p.choices:
                        w.addItem(_choice_text(self.step_id, p, choice_val, text), userData=choice_val)
                    w.setCurrentIndex(self._choice_index(p, val))

    @staticmethod
    def _choice_index(p: catalog.Param, value) -> int:
        return next((i for i, (v, _) in enumerate(p.choices) if v == value), 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 窗口窄的时候下拉框跟着变窄，别把右边挤出去
        for p in self.spec.params:
            if p.kind == 'choice' and self.slim:
                self.param_widgets[p.key].setFixedWidth(max(130, self.width() - (32 if self._parent_of(p) else 14)))
            elif p.kind == 'choice':
                want = 270 if any(len(text) > 12 for _, text in p.choices) else 200
                self.param_widgets[p.key].setFixedWidth(max(130, min(want, int(self.width() * .42))))

    def _parent_of(self, p: catalog.Param) -> str:
        """从属关系靠命名：开关叫 weekly，weekly_name 这些就归它管；空闲行程上限归「领取奖励」管。"""
        bools = {q.key for q in self.spec.params if q.kind == 'bool'}
        if p.key == 'budget' and self.spec.spends == 'idle' and 'claim' in bools:
            return 'claim'
        return next((b for b in bools if p.key.startswith(b + '_')), '')

    def sync_from_item(self, item: QueueItem):
        for p in self.spec.params:
            w, val = self.param_widgets[p.key], item.params.get(p.key, p.default)
            with QSignalBlocker(w):
                if p.kind == 'bool':
                    w.setChecked(bool(val))
                elif p.kind == 'int' and w.value() != int(val):     # 正在输入的那个框不能重写，光标会跳
                    w.setValue(int(val))
                elif p.kind == 'choice':
                    w.setCurrentIndex(self._choice_index(p, val))
        self._sync_dependencies(item.params)

    def _sync_dependencies(self, params: dict):
        for p in self.spec.params:
            parent = self._parent_of(p)
            self.param_widgets[p.key].setEnabled(not self._locked and (not parent or bool(params.get(parent))))

    def set_edit_state(self, *, locked: bool, can_up: bool, can_down: bool, params: dict, busy: bool):
        self._locked = locked
        for btn, on in ((self.up_btn, can_up), (self.down_btn, can_down), (self.default_btn, not locked)):
            if btn is not None:
                btn.setEnabled(on)
                btn.tint = 'ink' if on else 'dim'
                btn.refresh()
        self._sync_dependencies(params)
        if not self.slim:
            self.retry_btn.setEnabled(not busy)

    def show_failure(self, reason: str, busy: bool):
        self.fail_reason_lbl.setText(t('dragon.panel.fail_reason', reason=reason or t('dragon.panel.fail_unknown')))
        self.retry_btn.setEnabled(not busy)
        self.fail_wrap.show()

    def clear_failure(self):
        self.fail_wrap.hide()

    def apply_theme(self):
        rgb = '255,146,146' if isDarkTheme() else '179,32,47'
        self.fail_wrap.setStyleSheet(
            f'#dragonFailBar {{background:rgba({rgb},24); border:1px solid rgba({rgb},110); border-radius:2px}}')


class AddPanel(QWidget):
    """中间：还没放进清单的任务，点一下就加到清单最后。"""

    def __init__(self, page: 'DragonPage'):
        super().__init__()
        self.page = page
        self.cards: dict[str, QWidget] = {}
        root = layout(self, margins=(24, 16, 14, 14), gap=10)
        self.banner = skin.Banner(t('dragon.heading.add_task'), 'Add')
        root.addWidget(self.banner)
        self.intro = caption('')
        root.addWidget(self.intro)
        rule(root)
        area = scroll()
        root.addWidget(area, 1)
        self.body = layout(area.widget(), margins=(0, 4, 10, 8), gap=8)
        self.body.setAlignment(Qt.AlignTop)
        for spec in catalog.STEPS:
            if spec.locked:
                continue
            card = surface('inset')
            row = layout(card, True, (16, 11, 12, 11), 12)
            texts = layout(None, gap=3)
            name = label(_step_name(spec), 15)
            name.setFont(font(15, True, serif=True))
            texts.addWidget(name)
            hint_lbl = caption(_step_hint(spec))
            texts.addWidget(hint_lbl)
            row.addLayout(texts, 1)
            add = Button('secondary', t('common.add'), Icon.ADD, lambda _=False, sid=spec.id: page.add(sid), 32)
            add.setAccessibleName(f'{t("common.add")} {_step_name(spec)}')
            row.addWidget(add, 0, Qt.AlignVCenter)
            card.spec = spec
            card.name_lbl = name
            card.hint_lbl = hint_lbl
            card.add_btn = add
            self.cards[spec.id] = card
            self.body.addWidget(card)

    def refresh(self):
        left = [i.id for i in self.page.cfg.items if not i.listed]
        for step_id, card in self.cards.items():
            card.setVisible(step_id in left)
        self.intro.setText(t('dragon.add.intro_left') if left else t('dragon.add.intro_empty'))

    def retranslate(self):
        self.banner.set_text(t('dragon.heading.add_task'))
        for card in self.cards.values():
            card.name_lbl.setText(_step_name(card.spec))
            card.hint_lbl.setText(_step_hint(card.spec))
            card.add_btn.setText(t('common.add'))
        self.refresh()


class DragonPage(QWidget):
    """一条龙主页面：左边排任务，中间调当前任务的设置，右边看进度和记录。"""

    changed = Signal()      # 开始、暂停、继续、结束，或者换了设置：单项任务页跟着刷新

    MAX_LOG_LINES = 200
    # (文案键, close_game, close_on_fail)
    FINISH = (('dragon.finish.stay', False, False),
              ('dragon.finish.close_ok', True, False),
              ('dragon.finish.close_always', True, True))

    def __init__(self, panel, controller):
        super().__init__()
        self.panel = panel
        self.controller = controller
        self.profiles = ProfileManager(paths.CONFIG)
        self.cfg = _normalize_config(store.load_config(paths.CONFIG))
        self.rows: dict[str, TaskRow] = {}
        self.panels: dict[str, TaskPanel] = {}
        self.selected = ''
        self._running_id = ''
        self._run_done_ids: set[str] = set()
        self._only_ids: set[str] = set()
        self.one = ''           # 正在单独做的那一项；一条龙时是空的
        self.mirrors: dict[str, TaskPanel] = {}     # 单项任务页里的同一份设置
        self._saw_queue_end = False

        root = layout(self, margins=(16, 14, 16, 14), gap=10)

        # 演示模式提示条
        self.demo_banner = QFrame()
        self.demo_banner.setObjectName('dragonDemoBanner')
        demo_row = layout(self.demo_banner, True, (14, 7, 14, 7), 10)
        self.demo_icon = Glyph(Icon.INFO, 'gold', 16)
        demo_row.addWidget(self.demo_icon)
        self.demo_title = label(t('dragon.demo.title'), 13, True, ink='gold')
        demo_row.addWidget(self.demo_title)
        self.demo_desc = caption(t('dragon.demo.desc'))
        demo_row.addWidget(self.demo_desc, 1)
        self.demo_banner.setVisible(_is_fake_mode())
        root.addWidget(self.demo_banner)

        # 游戏画面上的进度（类似 BetterGI），只在运行中、游戏在最前面时显示；F12 统一由主窗口 Hotkeys 处理
        from .overlay import Overlay
        try:
            self.overlay = Overlay(hotkey=False)
        except TypeError:
            self.overlay = Overlay()
        getattr(controller, 'on_shutdown', []).append(self.overlay.dispose)

        columns = layout(None, True, gap=12)
        root.addLayout(columns, 1)
        columns.addWidget(self._build_queue(), 31)
        self.editor = skin.Frame()
        self.stack = QStackedWidget()
        layout(self.editor, margins=(1, 1, 1, 1)).addWidget(self.stack)
        columns.addWidget(self.editor, 47)
        columns.addWidget(self._build_side(), 22)
        self._build_rows()

        # 绑定控制器信号
        self.controller.pause_key.connect(self._toggle_pause)
        self.controller._started.connect(self._on_started)
        self.controller._start_failed.connect(self._on_start_failed)
        self.controller.event.connect(self._on_event)
        self.controller.finished.connect(self._on_finished)

        self._refresh_profiles()
        self._load_today_status()
        self._refresh_order_and_locks()
        self.select(next((i.id for i in self.queue()), ''))
        self.apply_theme()

    def _build_queue(self) -> QWidget:
        box = skin.Frame()
        box.setMinimumWidth(252)
        root = layout(box, margins=(14, 14, 14, 14), gap=10)
        head = layout(None, True, (6, 0, 0, 0), 6)
        self.queue_heading = skin.Heading(t('dragon.heading.queue'), 'Itinerary')
        head.addWidget(self.queue_heading)
        head.addStretch()
        self.add_btn = Button('secondary', t('dragon.btn.add_task'), Icon.ADD, lambda: self.select(''), 30)
        head.addWidget(self.add_btn)
        root.addLayout(head)

        prof_row = layout(None, True, (2, 0, 0, 0), 6)
        self.profile_lbl = label(t('dragon.profile.label'), 12, True, ink='dim')
        prof_row.addWidget(self.profile_lbl, 0, Qt.AlignVCenter)
        self.profile_box = Choice()
        self.profile_box.setAccessibleName(t('dragon.profile.accessible'))
        self.profile_box.currentIndexChanged.connect(self._on_profile_selected)
        prof_row.addWidget(self.profile_box, 1)
        root.addLayout(prof_row)

        prof_btns = layout(None, True, (2, 0, 0, 0), 6)
        self.profile_new_btn = Button('secondary', t('common.new'), None, self._on_profile_new, 26)
        self.profile_new_btn.setAccessibleName(t('dragon.profile.new_accessible'))
        self.profile_clone_btn = Button('secondary', t('common.clone'), None, self._on_profile_clone, 26)
        self.profile_clone_btn.setAccessibleName(t('dragon.profile.clone_accessible'))
        self.profile_del_btn = Button('secondary', t('common.delete'), None, self._on_profile_delete, 26)
        self.profile_del_btn.setAccessibleName(t('dragon.profile.delete_accessible'))
        prof_btns.addWidget(self.profile_new_btn, 1)
        prof_btns.addWidget(self.profile_clone_btn, 1)
        prof_btns.addWidget(self.profile_del_btn, 1)
        root.addLayout(prof_btns)

        self.queue_area = scroll()
        root.addWidget(self.queue_area, 1)
        self.rows_layout = layout(self.queue_area.widget(), margins=(0, 0, 8, 0), gap=6)
        self.rows_layout.setAlignment(Qt.AlignTop)

        rule(root)
        self.finish_lbl = label(t('dragon.finish.label'), 13, True)
        root.addWidget(self.finish_lbl)
        self.finish_box = Choice()
        self.finish_box.setAccessibleName(t('dragon.finish.label'))
        for key, *_ in self.FINISH:
            self.finish_box.addItem(t(key))
        self.finish_box.setToolTip(t('dragon.finish.tip'))
        self.finish_box.setCurrentIndex(self._finish_index())
        self.finish_box.currentIndexChanged.connect(self._on_finish_changed)
        root.addWidget(self.finish_box)

        root.addSpacing(2)
        buttons = layout(None, True, gap=8)
        self.start_btn = Button('go', t('dragon.btn.start'), Icon.PLAY_SOLID, self._on_start_clicked, 50)
        self.start_btn.setFont(font(17, True))
        self.start_btn.setAccessibleName(t('dragon.btn.start'))
        buttons.addWidget(self.start_btn, 3)
        # 运行中才出现：立即停止（和 F8 一样）。旁边的开始按钮那时变成「暂停 / 继续」
        self.stop_btn = Button('go', t('dragon.btn.stop_f8'), None, self._on_stop_clicked, 50)
        self.stop_btn.set_tone('red')
        self.stop_btn.setFont(font(15, True, serif=True))
        self.stop_btn.setAccessibleName(t('dragon.btn.stop_f8'))
        self.stop_btn.setVisible(False)
        buttons.addWidget(self.stop_btn, 2)
        root.addLayout(buttons)
        return box

    def _build_side(self) -> QWidget:
        box = skin.Frame()
        box.setMinimumWidth(216)
        root = layout(box, margins=(18, 14, 14, 12), gap=8)
        head = layout(None, True, (2, 0, 4, 0), 8)
        self.today_heading = skin.Heading(t('dragon.heading.today'), 'Today')
        head.addWidget(self.today_heading)
        head.addStretch()
        root.addLayout(head)
        self.tally = skin.Tally()
        root.addWidget(self.tally)
        self.ladder = skin.Ladder()
        root.addWidget(self.ladder)
        self.last_run_label = label(t('dragon.last.never'), 13, ink='dim', wrap=True)
        root.addWidget(self.last_run_label)
        rule(root)
        self.journal_heading = skin.Heading(t('dragon.heading.journal'), 'Journal', 16)
        root.addWidget(self.journal_heading)
        self.log_list = QListWidget()
        self.log_list.setObjectName('dragonLog')
        self.log_list.setAccessibleName(t('dragon.heading.journal'))
        self.log_list.setFont(font(12))
        self.log_list.setWordWrap(True)
        self.log_list.setSelectionMode(QListWidget.NoSelection)
        self.log_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.log_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.log_list.setResizeMode(QListWidget.Adjust)
        root.addWidget(self.log_list, 1)
        foot = layout(None, True, gap=8)
        self.open_logs_btn = Button('secondary', t('dragon.btn.log_folder'), None, self.open_log_folder, 30)
        self.reset_today_btn = Button('secondary', t('dragon.btn.reset_today'), None, self.reset_today, 30)
        self.reset_today_btn.setToolTip(t('dragon.btn.reset_today_tip'))
        foot.addWidget(self.open_logs_btn, 1)
        foot.addWidget(self.reset_today_btn, 1)
        root.addLayout(foot)
        return box

    def _build_rows(self):
        self.adder = AddPanel(self)
        self.stack.addWidget(self.adder)
        for item in self.cfg.items:
            spec = catalog.BY_ID[item.id]
            if spec.locked:
                continue
            self.rows[item.id] = TaskRow(spec, item, self)
            self.panels[item.id] = TaskPanel(spec, item, self)
            self.stack.addWidget(self.panels[item.id])
        self._reorder_widgets()

    def queue(self) -> list[QueueItem]:
        """清单里看得到的任务，不含内置步骤和移出去的。"""
        return [i for i in self.cfg.items if i.listed and not catalog.BY_ID[i.id].locked]

    # 选中和排序 -------------------------------------------------------------
    def select(self, step_id: str):
        """空字符串表示打开「添加任务」。"""
        self.selected = step_id
        if not step_id:
            self.adder.refresh()
        self.stack.setCurrentWidget(self.panels[step_id] if step_id else self.adder)
        for sid, row in self.rows.items():
            row.set_picked(sid == step_id)
        if step_id:
            self.queue_area.ensureWidgetVisible(self.rows[step_id], 0, 6)

    def add(self, step_id: str):
        """加到清单最后，勾上，设置用上次留下的。"""
        item = self._item(step_id)
        if item.listed:
            return
        rest = [i for i in self.cfg.items if i.id != step_id]
        at = sum(i.listed for i in rest)
        self._replace_items([*rest[:at], replace(item, enabled=True, listed=True), *rest[at:]])
        self._after_membership(step_id)
        self.select(step_id)

    def drop(self, step_id: str):
        item = self._item(step_id)
        if self._is_row_locked(step_id) or not item.listed:
            return
        near = [i.id for i in self.queue()]
        at = near.index(step_id)
        near.remove(step_id)
        rest = [i for i in self.cfg.items if i.id != step_id]
        self._replace_items([*rest, replace(item, enabled=False, listed=False)])
        self._after_membership(step_id)
        if self.selected == step_id:
            self.select(near[min(at, len(near) - 1)] if near else '')
        elif not self.selected:
            self.adder.refresh()

    def _after_membership(self, step_id: str):
        item = self._item(step_id)
        with QSignalBlocker(self.rows[step_id].check):
            self.rows[step_id].check.setChecked(item.enabled)
        self._set_waiting(item)
        self._reorder_widgets()
        self._refresh_order_and_locks()

    def _item(self, step_id: str) -> QueueItem:
        return next(i for i in self.cfg.items if i.id == step_id)

    def summary_of(self, step_id: str) -> str:
        return _format_summary(catalog.BY_ID[step_id], self._item(step_id).params)

    def drag_to(self, step_id: str, where):
        """拖到哪一行就和它换位置，一次换一格，遇到不能动的就停住。"""
        y = self.queue_area.widget().mapFromGlobal(where).y()
        order = [i.id for i in self.queue()]
        at = order.index(step_id)
        if at > 0 and y < self.rows[order[at - 1]].geometry().center().y():
            self._move_step(step_id, -1)
        elif at < len(order) - 1 and y > self.rows[order[at + 1]].geometry().center().y():
            self._move_step(step_id, 1)
        self.queue_area.ensureVisible(0, y, 0, 30)

    def _refresh_progress(self):
        """菱形按队列顺序排；没勾选的不算。"""
        states = [self.rows[i.id].state for i in self.queue() if i.enabled]
        self.tally.show_count(states.count('ok'), len(states))
        self.ladder.show_states(states)

    def _set_status(self, step_id: str, state: str, text: str, tone: str = 'dim', detail: str = ''):
        if step_id in self.rows:
            self.rows[step_id].set_status(state, text, tone, detail)
            self._refresh_progress()

    def _set_waiting(self, item: QueueItem):
        self._set_status(item.id, 'wait', '')

    def _replace_items(self, new_items: list[QueueItem]):
        """按 R18 用新列表整体替换 cfg.items，并立即落盘保存。"""
        fresh = [replace(i, params=dict(i.params)) for i in new_items]
        self.cfg.items = fresh
        if self.controller.active and self.controller.cfg is not None and self.controller.cfg is not self.cfg:
            self.controller.cfg.items = fresh
        self.profiles.save_active(self.cfg)

    def _is_row_locked(self, step_id: str) -> bool:
        if catalog.BY_ID[step_id].locked:
            return True
        if self.controller.active and (step_id == self._running_id or step_id in self._run_done_ids):
            return True
        return False

    def _refresh_order_and_locks(self):
        busy = self.controller.active
        items = self.queue()
        for idx, item in enumerate(items):
            row = self.rows[item.id]
            row.num_lbl.setText(f'{idx + 1:02d}')
            locked = self._is_row_locked(item.id)
            can_up = (not locked) and idx > 0 and (not self._is_row_locked(items[idx - 1].id))
            can_down = (not locked) and idx < len(items) - 1 and (not self._is_row_locked(items[idx + 1].id))
            row.check.setEnabled(not locked)
            row.drop_btn.setEnabled(not locked)
            self.panels[item.id].set_edit_state(
                locked=locked, can_up=can_up, can_down=can_down, params=item.params, busy=busy)
        for step_id, panel in self.mirrors.items():
            panel.set_edit_state(locked=self._is_row_locked(step_id), can_up=False, can_down=False,
                                 params=self._item(step_id).params, busy=busy)
        self.profile_box.setEnabled(not busy)
        self.profile_new_btn.setEnabled(not busy)
        self.profile_clone_btn.setEnabled(not busy)
        self.profile_del_btn.setEnabled((not busy) and self.profile_box.count() > 1)
        self._refresh_progress()
        self.changed.emit()

    # 配置方案管理 -----------------------------------------------------------
    def _refresh_profiles(self):
        names = self.profiles.list_profiles()
        active = self.profiles.active_name()
        with QSignalBlocker(self.profile_box):
            self.profile_box.clear()
            for name in names:
                self.profile_box.addItem(name, userData=name)
            idx = names.index(active) if active in names else 0
            self.profile_box.setCurrentIndex(idx)
        self.profile_del_btn.setEnabled((not self.controller.active) and len(names) > 1)

    def _apply_profile_config(self, cfg: QueueConfig):
        self.cfg = _normalize_config(cfg)
        for step_id, row in self.rows.items():
            item = self._item(step_id)
            with QSignalBlocker(row.check):
                row.check.setChecked(bool(item.enabled))
            self._show_params(step_id)
            self._set_waiting(item)
        with QSignalBlocker(self.finish_box):
            self.finish_box.setCurrentIndex(self._finish_index())
        self._reorder_widgets()
        self._load_today_status()
        self._refresh_order_and_locks()
        listed = [i.id for i in self.queue()]
        if self.selected and self.selected not in listed:
            self.select(listed[0] if listed else '')
        elif not self.selected:
            self.adder.refresh()

    def switch_profile(self, name: str) -> bool:
        if self.controller.active or not name:
            return False
        try:
            cfg = self.profiles.switch_profile(name)
        except (KeyError, ValueError) as exc:
            self.append_log(f'切换配置方案失败 · {exc}')
            self._refresh_profiles()
            return False
        self._apply_profile_config(cfg)
        self._refresh_profiles()
        if hasattr(self.panel, 'set_pref'):
            self.panel.set_pref('active_profile', name)
        self.append_log(f'已切换到配置方案：{name}')
        return True

    def _on_profile_selected(self, _index: int):
        name = self.profile_box.currentData()
        if name and name != self.profiles.active_name():
            self.switch_profile(name)

    def _on_profile_new(self):
        if self.controller.active:
            return
        name, ok = QInputDialog.getText(self.panel, t('dragon.profile.new_title'), t('dragon.profile.new_prompt'))
        if not ok or not name.strip():
            return
        try:
            cfg = self.profiles.create_profile(name, switch_to=True)
        except ValueError as exc:
            QMessageBox.warning(self.panel, t('dragon.profile.new_err_title'), str(exc))
            return
        active = self.profiles.active_name()
        self._apply_profile_config(cfg)
        self._refresh_profiles()
        if hasattr(self.panel, 'set_pref'):
            self.panel.set_pref('active_profile', active)
        self.append_log(t('dragon.profile.created', name=active))

    def _on_profile_clone(self):
        if self.controller.active:
            return
        current = self.profiles.active_name()
        name, ok = QInputDialog.getText(
            self.panel,
            t('dragon.profile.clone_title'),
            t('dragon.profile.clone_prompt', name=current),
            text=t('dragon.profile.clone_suffix', name=current),
        )
        if not ok or not name.strip():
            return
        try:
            cfg = self.profiles.clone_profile(current, name, switch_to=True)
        except (KeyError, ValueError) as exc:
            QMessageBox.warning(self.panel, t('dragon.profile.clone_err_title'), str(exc))
            return
        active = self.profiles.active_name()
        self._apply_profile_config(cfg)
        self._refresh_profiles()
        if hasattr(self.panel, 'set_pref'):
            self.panel.set_pref('active_profile', active)
        self.append_log(t('dragon.profile.cloned', name=active))

    def _on_profile_delete(self):
        if self.controller.active:
            return
        names = self.profiles.list_profiles()
        current = self.profiles.active_name()
        if len(names) <= 1:
            QMessageBox.information(self.panel, t('dragon.profile.delete_err_title'), t('dragon.profile.delete_min_msg'))
            return
        fallback = next(n for n in names if n != current)
        reply = QMessageBox.question(
            self.panel,
            t('dragon.profile.delete_title'),
            t('dragon.profile.delete_confirm', current=current, fallback=fallback),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        if self.switch_profile(fallback):
            try:
                self.profiles.delete_profile(current)
            except (KeyError, ValueError) as exc:
                QMessageBox.warning(self.panel, t('dragon.profile.delete_err_title'), str(exc))
                return
            self._refresh_profiles()
            self.append_log(t('dragon.profile.deleted', name=current))

    def _load_today_status(self):
        try:
            progress = store.Progress(paths.STATE, self.cfg.reset_hour)
        except Exception:
            progress = None
        done_count = 0
        for item in self.queue():
            spec = catalog.BY_ID[item.id]
            rec = progress.get(item.id) if (item.enabled and progress is not None and spec.remember) else None
            st, uncertain = _record_state(rec)
            if uncertain:
                self._set_status(item.id, 'warn', '待检查', 'gold', '上次没确认是否已消耗，请手动检查')
            elif st == Status.OK.value:
                done_count += 1
                self._set_status(item.id, 'ok', '今天已完成', 'mint')
            else:
                self._set_waiting(item)
        if done_count:
            self.last_run_label.setText(f'今天已完成 {done_count} 项，再次开始会自动跳过')

    def _on_toggle_step(self, step_id: str, checked: bool):
        if self._is_row_locked(step_id):
            return
        self._replace_items([replace(i, enabled=checked) if i.id == step_id else i for i in self.cfg.items])
        self._set_waiting(self._item(step_id))

    def _move_step(self, step_id: str, delta: int):
        items = self.cfg.items
        idx = next((k for k, it in enumerate(items) if it.id == step_id), -1)
        target = idx + delta
        if idx < 0 or not (0 <= target < len(items)) or not (items[idx].listed and items[target].listed):
            return
        if self._is_row_locked(items[idx].id) or self._is_row_locked(items[target].id):
            return
        new_items = list(items)
        new_items[idx], new_items[target] = new_items[target], new_items[idx]
        self._replace_items(new_items)
        self._reorder_widgets()
        self._refresh_order_and_locks()

    def _reorder_widgets(self):
        listed = [i.id for i in self.queue()]
        for n, step_id in enumerate(listed):
            self.rows_layout.insertWidget(n, self.rows[step_id])
        for step_id, row in self.rows.items():
            if step_id not in listed:
                self.rows_layout.removeWidget(row)
                row.setParent(None)
            row.setVisible(step_id in listed)
        self.rows_layout.activate()

    def _on_param_changed(self, step_id: str, key: str, value):
        if self._is_row_locked(step_id):
            return
        self._replace_items([replace(i, params={**i.params, key: value}) if i.id == step_id else i
                             for i in self.cfg.items])
        self._show_params(step_id)

    def _show_params(self, step_id: str):
        item = self._item(step_id)
        for panel in (self.panels[step_id], self.mirrors.get(step_id)):
            if panel is not None:
                panel.sync_from_item(item)
        if self.rows[step_id].state in ('wait', 'ok'):
            self.rows[step_id].summary_lbl.setText(self.summary_of(step_id))
        self.changed.emit()

    def restore_defaults(self, step_id: str):
        if self._is_row_locked(step_id):
            return
        self._replace_items([replace(i, params=catalog.defaults(i.id)) if i.id == step_id else i
                             for i in self.cfg.items])
        self._show_params(step_id)

    def _finish_index(self) -> int:
        return 0 if not self.cfg.close_game else 2 if self.cfg.close_on_fail else 1

    def _on_finish_changed(self, index: int):
        _, self.cfg.close_game, self.cfg.close_on_fail = self.FINISH[index]
        # 单独做一项时做完总是留在游戏里，不受这里影响
        running = self.controller.cfg if self.controller.active and not self.one else None
        if running is not None:
            running.close_game, running.close_on_fail = self.cfg.close_game, self.cfg.close_on_fail
        self.profiles.save_active(self.cfg)

    # 启停 -----------------------------------------------------------------
    def _on_start_clicked(self):
        if self.controller.active:
            self._toggle_pause()
            return
        why = self.controller.start(self.cfg, Options())
        if why:
            self._on_start_failed(why)

    def _toggle_pause(self):
        """运行中开始按钮是「暂停 / 继续」，按 F10 也走这里：停在原处，继续时接着做。"""
        if not self.controller.active or self.start_btn.text() == t('common.stopping'):
            return
        if self.controller.paused:
            self.controller.resume()
            self._set_start_button_running(True)
            self.overlay.set_paused(False)
            self.append_log(t('dragon.log.resumed'))
        elif self.controller.pause():
            self._set_start_button_paused()
            self.overlay.set_paused(True)
            self.append_log(t('dragon.log.paused'))

    def _on_stop_clicked(self):
        if not self.controller.active:
            return
        self.controller.stop()
        self.stop_btn.setEnabled(False)
        self.start_btn.setText(t('common.stopping'))
        self.append_log(t('dragon.log.stop_requested'))

    def run_one(self, step_id: str) -> str:
        """单独做一项，今天做过也再做一次。游戏没开会先启动，已经开着就直接接手。返回没能开始的原因。"""
        if self.controller.active:
            return '有别的任务正在做'
        # 用一份副本：做完留在游戏里，也不改一条龙的清单
        cfg = replace(self.cfg, close_game=False, close_on_fail=False,
                      items=[replace(i, enabled=i.id == step_id or catalog.BY_ID[i.id].locked, params=dict(i.params))
                             for i in self.cfg.items])
        self.one = step_id
        why = self.controller.start(cfg, Options(only=tuple(dict.fromkeys(('launch', step_id))), force=True))
        if why:
            self.one = ''
            self._on_start_failed(why)
        return why

    def _on_started(self, cfg: QueueConfig, options: Options):
        if cfg is not self.cfg and not self.one:
            self.cfg = _normalize_config(cfg)
            self._reorder_widgets()
            for step_id, row in self.rows.items():
                item = self._item(step_id)
                self._show_params(step_id)
                with QSignalBlocker(row.check):
                    row.check.setChecked(bool(item.enabled))
        with QSignalBlocker(self.finish_box):
            self.finish_box.setCurrentIndex(self._finish_index())

        self._running_id = ''
        self._run_done_ids = set()
        self._only_ids = set(options.only) if options and options.only else set()
        self._saw_queue_end = False

        self._set_start_button_running(True)
        if hasattr(self.panel, 'apply_debug_overlay'):
            self.panel.apply_debug_overlay(bool(self.panel.prefs.debug_overlay))
        self.overlay.begin('单项任务' if self.one else '一条龙')
        self.reset_today_btn.setEnabled(False)

        for step_id in self.rows:
            if self._only_ids and step_id not in self._only_ids:
                continue
            self.panels[step_id].clear_failure()
            self._set_waiting(self._item(step_id))

        self._refresh_order_and_locks()

    def _on_start_failed(self, why: str):
        self.last_run_label.setText(f'无法开始：{why}')
        self.append_log(f'无法开始 · {why}')

    def _on_event(self, e):
        known = e.step in self.rows
        step_name = catalog.BY_ID[e.step].name if e.step in catalog.BY_ID else ''
        if e.kind == 'queue_start':
            self.append_log(f'开始运行 · {e.text}' if e.text else '开始运行')
        elif e.kind == 'step_start':
            self.overlay.step(step_name)
            self._running_id = e.step
            if known:
                self.panels[e.step].clear_failure()
                self._set_status(e.step, 'running', '运行中', 'blue')
                self.queue_area.ensureWidgetVisible(self.rows[e.step], 0, 6)
            self.last_run_label.setText(f'正在做：{step_name}')
            self._refresh_order_and_locks()
            self.append_log(f'{step_name} · 开始')
        elif e.kind == 'note':
            if self.controller.paused and self.start_btn.text() != '继续':
                # 脚本自己停住了（调试暂停），按钮跟着变成「继续」
                self._set_start_button_paused()
                self.overlay.set_paused(True)
            if known:
                self._set_status(e.step, 'running', '运行中', 'blue', e.text)
            self.append_log(f'{step_name} · {e.text}' if step_name else e.text)
        elif e.kind == 'step_end':
            self._run_done_ids.add(e.step)
            if self._running_id == e.step:
                self._running_id = ''
            if e.result is not None:
                self._show_result(e.step, step_name, e.result)
            self._refresh_order_and_locks()
        elif e.kind == 'queue_end':
            self._saw_queue_end = True
            self.append_log('本次结束')     # 每一项的结果上面都写过了，完整汇总在日志文件里

    def _show_result(self, step_id: str, name: str, res):
        said = f'：{res.message}' if res.message else ''
        if step_id not in self.rows:        # 内置步骤没有卡片，只写进记录；没做成时整条都会停，原因见「上次」
            word = {Status.OK: '已完成', Status.SKIPPED: '已跳过', Status.STOPPED: '已停止'}.get(res.status, '失败')
            self.append_log(f'{name} · {word}{said}')
            return
        if res.status == Status.OK:
            self.panels[step_id].clear_failure()
            self._set_status(step_id, 'ok', '已完成', 'mint', res.message)
            self.append_log(f'{name} · 已完成{said}')
        elif res.status == Status.SKIPPED:
            self.panels[step_id].clear_failure()
            # 今天做过的也算完成，进度条照样填实
            done = res.message == '今天已完成'
            self._set_status(step_id, 'ok' if done else 'skip', '已跳过', 'dim', res.message)
            self.append_log(f'{name} · 已跳过{said}')
        elif res.status == Status.STOPPED:
            self._set_status(step_id, 'warn', '已停止', 'gold', res.message)
            self.append_log(f'{name} · 已停止')
        else:
            self._set_status(step_id, 'failed', '失败', 'danger', res.message)
            self.panels[step_id].show_failure(res.message, busy=True)
            self.append_log(f'{name} · 失败{said}')

    def _on_finished(self, outcome):
        interrupted = self._running_id
        self._running_id = ''
        self._run_done_ids = set()
        self._only_ids = set()
        one, self.one = self.one, ''

        if interrupted in self.rows:
            if outcome.status == Status.STOPPED:
                self._set_status(interrupted, 'warn', '已停止', 'gold', outcome.message)
            elif outcome.status == Status.FAILED:
                self._set_status(interrupted, 'failed', '失败', 'danger', outcome.message)
                self.panels[interrupted].show_failure(outcome.message, busy=False)

        self._set_start_button_running(False)
        self.overlay.end({Status.OK: '全部完成', Status.STOPPED: '已停止'}.get(
            outcome.status, f'未全部完成 · {outcome.message}' if outcome.message else '未全部完成'))
        self.reset_today_btn.setEnabled(True)
        self._refresh_order_and_locks()

        stamp = time.strftime('%H:%M')
        if one:
            word = {Status.OK: '已完成', Status.STOPPED: '已停止'}.get(outcome.status, '没做成')
            self.last_run_label.setText(f'上次：今天 {stamp} 单独做「{catalog.BY_ID[one].name}」，{word}')
        elif outcome.status == Status.OK:
            self.last_run_label.setText(f'上次：今天 {stamp} 全部完成')
        elif outcome.status == Status.STOPPED:
            self.last_run_label.setText(f'上次：今天 {stamp} 已停止')
        else:
            failed = [i.id for i in self.queue() if self.rows[i.id].state == 'failed']
            names = '、'.join(catalog.BY_ID[sid].name for sid in failed)
            detail = f'{names} 没做成' if names and self._saw_queue_end else outcome.message
            self.last_run_label.setText(f'上次：今天 {stamp} 未全部完成' + (f' · {detail}' if detail else ''))
            if failed:
                self.select(failed[0])      # 直接翻到失败的任务，原因和「只重做这一项」都在那里
        if outcome.status == Status.FAILED and not self._saw_queue_end and outcome.message:
            self.append_log(f'运行异常 · {outcome.message}')

    def _start_button(self, text: str, symbol, tone: str):
        self.start_btn.setText(text)
        self.start_btn.setAccessibleName(text if text == '开始一条龙' else f'{text}一条龙')
        self.start_btn.symbol = symbol
        self.start_btn.set_tone(tone)

    def _set_start_button_running(self, running: bool):
        if running:
            self._start_button(t('common.pause'), Icon.PAUSE_BOLD, 'dark')
            self.stop_btn.setEnabled(True)
        else:
            self._start_button(t('dragon.btn.start'), Icon.PLAY_SOLID, 'main')
        self.stop_btn.setVisible(running)
        self.changed.emit()

    def _set_start_button_paused(self):
        self._start_button(t('common.resume'), Icon.PLAY_SOLID, 'green')
        self.changed.emit()

    def append_log(self, text: str):
        self.overlay.note(text)
        self.panel.note(text)       # 「日志」页也要看得到
        stamp = time.strftime('%H:%M:%S')
        self.log_list.addItem(f'{stamp}  {text}')
        while self.log_list.count() > self.MAX_LOG_LINES:
            self.log_list.takeItem(0)
        self.log_list.scrollToBottom()

    def open_log_folder(self):
        if why := open_folder(paths.LOGS):
            self.append_log(why)

    def reset_today(self):
        if self.controller.active:
            return
        reply = QMessageBox.question(
            self.panel,
            t('dragon.reset.title'),
            t('dragon.reset.confirm'),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        store.Progress(paths.STATE, self.cfg.reset_hour).clear()
        for step_id in self.rows:
            self.panels[step_id].clear_failure()
            self._set_waiting(self._item(step_id))
        self.changed.emit()
        self.last_run_label.setText(t('dragon.last.reset_done'))
        self.append_log(t('dragon.log.reset_done'))

    def retranslate(self):
        self.demo_title.setText(t('dragon.demo.title'))
        self.demo_desc.setText(t('dragon.demo.desc'))
        self.queue_heading.set_text(t('dragon.heading.queue'))
        self.add_btn.setText(t('dragon.btn.add_task'))
        self.profile_lbl.setText(t('dragon.profile.label'))
        self.profile_box.setAccessibleName(t('dragon.profile.accessible'))
        self.profile_new_btn.setText(t('common.new'))
        self.profile_clone_btn.setText(t('common.clone'))
        self.profile_del_btn.setText(t('common.delete'))
        self.finish_lbl.setText(t('dragon.finish.label'))
        self.finish_box.setAccessibleName(t('dragon.finish.label'))
        self.finish_box.setToolTip(t('dragon.finish.tip'))
        idx = self._finish_index()
        with QSignalBlocker(self.finish_box):
            self.finish_box.clear()
            for key, *_ in self.FINISH:
                self.finish_box.addItem(t(key))
            self.finish_box.setCurrentIndex(idx)
        self.stop_btn.setText(t('dragon.btn.stop_f8'))
        if self.controller.active:
            if self.controller.paused:
                self._set_start_button_paused()
            else:
                self._set_start_button_running(True)
        else:
            self._set_start_button_running(False)
        self.today_heading.set_text(t('dragon.heading.today'))
        self.journal_heading.set_text(t('dragon.heading.journal'))
        self.open_logs_btn.setText(t('dragon.btn.log_folder'))
        self.reset_today_btn.setText(t('dragon.btn.reset_today'))
        self.reset_today_btn.setToolTip(t('dragon.btn.reset_today_tip'))
        self.last_run_label.setText(tr_text(self.last_run_label.text()))
        self.adder.retranslate()
        for row in self.rows.values():
            row.retranslate()
        for panel in (*self.panels.values(), *self.mirrors.values()):
            panel.retranslate()
        self.overlay.retranslate()
        self.changed.emit()

    def apply_theme(self):
        c = colors()
        self.demo_banner.setStyleSheet(
            f'#dragonDemoBanner {{background:{c["chip"]}; border:1px solid {c["gold"]}; border-radius:2px}}')
        self.log_list.setStyleSheet(
            f'#dragonLog {{background:transparent; border:none; color:{c["ink"]}; outline:none}}'
            '#dragonLog::item {padding:3px 0px; background:transparent; color:%s}' % c['ink'] +
            'QScrollBar:vertical {background:transparent; width:6px; margin:0px}'
            f'QScrollBar::handle:vertical {{background:{c["edge"]}; border-radius:3px; min-height:24px}}'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0px}'
            'QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent}')
        for part in (*self.rows.values(), *self.panels.values(), *self.mirrors.values()):
            part.apply_theme()
