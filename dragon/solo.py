"""单项任务：从左到右是任务、对话、设置，像和助手聊天一样，点一下就单独做一件事。

- 清单里的每个步骤都能单独做：游戏没开就先启动，已经开着就直接接手。走的是一条龙同一套引擎，设置也共用。
- 自动战斗、推进对话、跟随任务是一直开着的帮手，不会自己做完，再点一次停下。
"""
from __future__ import annotations

from dataclasses import dataclass
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QFrame, QStackedWidget, QWidget
from qfluentwidgets import FluentIcon as Icon

from .kit import Button, Glyph, caption, colors, font, label, layout, rule, scroll, surface
from sph import window as game_window

from . import catalog, paths, skin, store
from .contracts import Status
from .helpers import KEYS as HELPERS
from .i18n import t, tr_text
from .page import SPENDS, TaskPanel, _record_state
from .settings import row, switch

# 帮手：名字、说明、图标，和它用到的设置（设置名、标题、说明）
GUARD = (('guard', '自动化解', '敌人的攻击可以化解时，自动按化解。'), ('dodge', '自动闪避', '来不及化解的攻击，往旁边闪。'))
HELP = {
    'auto_combat': ('自动战斗', '遇到敌人就自动打', Icon.GAME, GUARD),
    'talk': ('推进对话', '自动点下一句，遇到分支让你选', Icon.CHAT, ()),
    'quest': ('跟随追踪任务', '朝正在追踪的任务标记走', Icon.MOVE,
              (('quest_battle', '遇到敌人自动打', ''), ('quest_talk', '自动推进对话', '遇到分支还是停下来让你选。'), *GUARD)),
}
ICONS = {'training': Icon.POWER_BUTTON, 'estate': Icon.HOME, 'coffee': Icon.CAFE, 'vine': Icon.LIBRARY,
         'gift': Icon.HEART, 'rewards': Icon.CALENDAR, 'hotel': Icon.QUIET_HOURS}
RESULTS = {Status.OK: ('做完了', 'mint'), Status.SKIPPED: ('这次不用做', 'dim'),
           Status.STOPPED: ('已停下', 'gold'), Status.FAILED: ('没做成', 'danger')}


def game_open() -> bool:
    """游戏窗口在不在。只用来决定怎么说和要不要先启动。"""
    return bool(game_window.find_game())


def spent(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f'{m} 分 {s:02d} 秒' if m else f'{s} 秒'


@dataclass(frozen=True)
class Topic:
    key: str
    name: str
    hint: str
    icon: object
    helper: bool = False


def topics() -> list[Topic]:
    steps = [Topic(s.id, s.name, s.hint, ICONS.get(s.id, Icon.TILES)) for s in catalog.STEPS if not s.locked]
    return steps + [Topic(k, *HELP[k][:3], True) for k in HELPERS]


class TopicRow(QFrame):
    """最左边的一个任务：图标、名字、最后一句话。"""

    def __init__(self, topic: Topic, page: 'SoloPage'):
        super().__init__()
        self.topic, self.page = topic, page
        self.picked = self._hover = False
        self.tone = 'dim'
        self.setFixedHeight(56)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(topic.name)
        row = layout(self, True, (15, 6, 16, 6), 12)
        self.icon = Glyph(topic.icon, 'dim', 19)
        row.addWidget(self.icon)
        texts = layout(None, gap=1)
        texts.setAlignment(Qt.AlignVCenter)
        self.name_lbl = label(topic.name, 15)
        self.name_lbl.setFont(font(15, True, serif=True))
        self.last_lbl = label('', 12, ink='dim', elide=True)
        texts.addWidget(self.name_lbl)
        texts.addWidget(self.last_lbl)
        row.addLayout(texts, 1)

    def show_last(self, text: str, tone: str = 'dim'):
        self.tone = tone
        self.last_lbl.setText(text)
        self.apply_theme()

    def set_picked(self, on: bool):
        self.picked = on
        self.apply_theme()

    def apply_theme(self):
        c = colors()
        ink, dim = (c['pickink'], c['pickdim']) if self.picked else (c['ink'], c['dim'])
        # 选中的卡片底色是银白的，状态色在上面看不清，就只用深色字
        last = dim if self.picked or self.tone == 'dim' else c[self.tone]
        self.name_lbl.setStyleSheet(f'color:{ink}; background:transparent; border:none')
        self.last_lbl.setStyleSheet(f'color:{last}; background:transparent; border:none')
        self.icon.tint = '#1c46c0' if self.picked and ink == '#0b1330' else ink
        self.icon.refresh()
        self.update()

    def paintEvent(self, _event):
        c = colors()
        p = QPainter(self)
        side = c[self.tone] if self.tone != 'dim' else c['gold'] if self.picked else c['script']
        skin.paint_row(p, self.rect(), picked=self.picked, on=True, hover=self._hover, side=side)
        if self.hasFocus() and not self.picked:
            p.setPen(QColor(c['gold']))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5))

    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.page.select(self.topic.key)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.page.select(self.topic.key)
        else:
            super().keyPressEvent(event)


class Bubble(QWidget):
    """对话里的一句。自己的话在右边，银白底；助手的话在左边，墨蓝底，前面一颗星。"""

    STAR = 34       # 助手那一边给星星留的宽度

    def __init__(self, text: str, mine: bool = False, tone: str = 'script', title: str = ''):
        super().__init__()
        self.mine, self.tone = mine, tone
        self.box = layout(self, margins=(16, 10, 16, 11) if mine else (self.STAR + 16, 10, 16, 11), gap=5)
        self.title_lbl = label(title, 14)
        self.title_lbl.setFont(font(14, True, serif=True))
        self.title_lbl.setVisible(bool(title))
        self.box.addWidget(self.title_lbl)
        self.text_lbl = label(text, 13, wrap=True)
        self.box.addWidget(self.text_lbl)
        self.apply_theme()

    def set_text(self, text: str):
        self.text_lbl.setText(text)
        self.text_lbl.setVisible(bool(text))

    def fit(self, room: int):
        """按最长的一行定宽度，最多占这一栏的八成多。"""
        pad = self.box.contentsMargins()
        most = int(room * .84) - pad.left() - pad.right()
        plain = QFontMetrics(self.text_lbl.font())
        wide = max([plain.horizontalAdvance(t) for t in self.text_lbl.text().split('\n')]
                   + [QFontMetrics(self.title_lbl.font()).horizontalAdvance(self.title_lbl.text())])
        self.text_lbl.setFixedWidth(max(60, min(most, wide + 6)))

    def apply_theme(self):
        c = colors()
        ink = c['pickink'] if self.mine else c['ink']
        for lbl in (self.title_lbl, self.text_lbl):
            lbl.setStyleSheet(f'color:{ink}; background:transparent; border:none')
        self.update()

    def paintEvent(self, _event):
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(self.rect()).adjusted(.5 if self.mine else self.STAR + .5, .5, -.5, -.5)
        path = skin.plate_path(box, 5)
        if self.mine:
            p.save()
            p.setClipPath(path)
            skin.paint_marble(p, box)
            p.restore()
            p.fillRect(QRectF(box.right() - 3, box.top() + 6, 3, box.height() - 12), QColor('#2a55e8'))
            return
        p.setPen(QPen(QColor(c['edge']), 1))
        p.setBrush(QColor(c['inset']))
        p.drawPath(path)
        p.fillRect(QRectF(box.left(), box.top() + 6, 3, box.height() - 12), QColor(c[self.tone]))
        p.setPen(QPen(QColor(c['gold']), 1))
        p.setBrush(QColor(c['panel']))
        p.drawEllipse(QRectF(1, 5, 25, 25))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c['gold']))
        skin.star(p, 13.5, 17.5, 9)


class WorkCard(Bubble):
    """正在做的那一次：每做一小步加一行，只留最近几行，全部过程在日志里。"""

    LINES = 8

    def __init__(self, title: str):
        super().__init__('', tone='blue', title=title)
        self.lines: list[str] = []
        self.count = 0
        self.began = time.monotonic()
        self.foot = label('', 12, ink='dim')
        self.box.addWidget(self.foot)
        self.tick()

    def add(self, text: str):
        if self.lines and self.lines[-1].endswith('  ' + text):
            return
        self.count += 1
        self.lines = [*self.lines, f'{time.strftime("%H:%M:%S")}  {text}'][-self.LINES:]
        more = self.count - len(self.lines)
        self.set_text('\n'.join(([f'……前面还有 {more} 行，见日志'] if more else []) + self.lines))

    def tick(self, word: str = '已经做了'):
        self.foot.setText(f'{word} {spent(time.monotonic() - self.began)}')

    def close_with(self, title: str, tone: str):
        self.title_lbl.setText(title)
        self.tone = tone
        self.tick('用时')
        self.update()


class Talk(QWidget):
    """一个任务的对话。"""

    KEEP = 40       # 最多留这么多句

    def __init__(self):
        super().__init__()
        self.area = scroll()
        layout(self).addWidget(self.area)
        self.body = layout(self.area.widget(), margins=(2, 8, 12, 8), gap=12)
        self.body.setAlignment(Qt.AlignTop)
        self.bubbles: list[Bubble] = []
        bar = self.area.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: bar.setValue(high))

    def put(self, bubble: Bubble) -> Bubble:
        self.bubbles.append(bubble)
        self.body.addWidget(bubble, 0, Qt.AlignRight if bubble.mine else Qt.AlignLeft)
        bubble.fit(self.room())
        if len(self.bubbles) > self.KEEP:
            old = self.bubbles.pop(0)
            self.body.removeWidget(old)
            old.deleteLater()
        return bubble

    def room(self) -> int:
        return max(240, self.area.viewport().width() - 14)

    def refit(self):
        for bubble in self.bubbles:
            bubble.fit(self.room())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refit()

    def showEvent(self, event):
        super().showEvent(event)
        self.refit()


class SoloPage(QWidget):
    def __init__(self, panel, dragon_page):
        super().__init__()
        self.panel = panel
        self.page = dragon_page
        self.controller = dragon_page.controller
        self.topics = {t.key: t for t in topics()}
        self.rows: dict[str, TopicRow] = {}
        self.talks: dict[str, Talk] = {}
        self.selected = ''
        self.job = ''                       # 正在单独做的步骤
        self.waiting = ''                   # 等游戏启动好再打开的帮手
        self.card: WorkCard | None = None
        self.said = None                    # 这一步的结果
        self.helping: dict[str, WorkCard] = {}
        self.done: set[str] = set()

        root = layout(self, True, (16, 14, 16, 14), 12)
        root.addWidget(self._build_list(), 26)
        root.addWidget(self._build_talk(), 45)
        root.addWidget(self._build_options(), 29)

        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self._tick)

        self.page.changed.connect(self.refresh)
        self.controller._started.connect(self._on_started)
        self.controller.event.connect(self._on_event)
        self.controller.finished.connect(self._on_finished)
        self.panel.helpers.said.connect(self._on_helper_note)
        self.select(next(iter(self.topics)))
        self.reload_done()

    # 搭界面 ----------------------------------------------------------------
    def _build_list(self) -> QWidget:
        box = skin.Frame()
        box.setMinimumWidth(206)
        root = layout(box, margins=(14, 14, 14, 14), gap=10)
        head = layout(None, True, (6, 0, 0, 0))
        self.list_heading = skin.Heading(t('solo.heading.list'), 'Affairs')
        head.addWidget(self.list_heading)
        head.addStretch()
        root.addLayout(head)
        area = scroll()
        root.addWidget(area, 1)
        column = layout(area.widget(), margins=(0, 0, 8, 0), gap=6)
        column.setAlignment(Qt.AlignTop)
        for key, topic in self.topics.items():
            self.rows[key] = TopicRow(topic, self)
            column.addWidget(self.rows[key])
        self.list_area = area
        return box

    def _build_talk(self) -> QWidget:
        box = skin.Frame()
        box.setMinimumWidth(320)
        root = layout(box, margins=(22, 14, 18, 16), gap=8)
        self.heads = QStackedWidget()
        self.heads.setFixedHeight(56)
        root.addWidget(self.heads)
        rule(root)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        for key, topic in self.topics.items():
            head = skin.Banner(topic.name, skin.english(key), 24)
            self.heads.addWidget(head)
            talk = self.talks[key] = Talk()
            self.stack.addWidget(talk)
            hello = topic.hint.rstrip('。') + '。'
            if topic.helper:
                hello += '\n开着以后会一直帮你，直到你点停止或按 F8。'
            else:
                hello += '\n点「开始」就单独做这一项。游戏没开我会先启动，已经开着就直接接手。'
            talk.put(Bubble(hello))

        self.composer = surface('inset')
        bar = layout(self.composer, True, (16, 12, 12, 12), 12)
        texts = layout(None, gap=3)
        texts.setAlignment(Qt.AlignVCenter)
        self.plan_lbl = label('', 13, True, elide=True)
        self.note_lbl = label('', 12, ink='dim', wrap=True)
        texts.addWidget(self.plan_lbl)
        texts.addWidget(self.note_lbl)
        bar.addLayout(texts, 1)
        self.go_btn = Button('go', t('common.start'), Icon.PLAY_SOLID, self.go, 46)
        self.go_btn.setFont(font(16, True))
        self.go_btn.setMinimumWidth(122)
        self.stop_btn = Button('go', t('common.stop_f8'), None, self.stop, 46)
        self.stop_btn.set_tone('red')
        self.stop_btn.setFont(font(15, True, serif=True))
        bar.addWidget(self.go_btn, 0, Qt.AlignVCenter)
        bar.addWidget(self.stop_btn, 0, Qt.AlignVCenter)
        root.addWidget(self.composer)
        return box

    def _build_options(self) -> QWidget:
        box = skin.Frame()
        box.setMinimumWidth(238)
        root = layout(box, margins=(18, 14, 10, 14), gap=10)
        self.options_head = QStackedWidget()
        self.options_head.setFixedHeight(38)
        head = layout(None, True, gap=8)
        self.options_heading = skin.Heading(t('solo.heading.options'), 'Options')
        head.addWidget(self.options_heading)
        head.addWidget(self.options_head, 1)
        root.addLayout(head)
        self.share_lbl = caption('')
        root.addWidget(self.share_lbl)
        rule(root)
        self.options = QStackedWidget()
        root.addWidget(self.options, 1)
        for key, topic in self.topics.items():
            if topic.helper:
                page, button = self._helper_form(HELP[key][3]), None
            else:
                page = TaskPanel(catalog.BY_ID[key], self.page._item(key), self.page, slim=True)
                self.page.mirrors[key] = page
                button = page.default_btn
            self.options.addWidget(page)
            holder = QWidget()
            row = layout(holder, True)
            row.addStretch()
            if button is not None:
                row.addWidget(button, 0, Qt.AlignVCenter)
            self.options_head.addWidget(holder)
        return box

    def _helper_form(self, options) -> QWidget:
        page = scroll()
        body = layout(page.widget(), margins=(0, 0, 10, 8))
        body.setAlignment(Qt.AlignTop)
        for n, (name, title, hint) in enumerate(options):
            row(body, title, hint, switch(self.panel, name, title), n == 0)
        if not options:
            body.addSpacing(10)
            body.addWidget(caption('这个帮手没有要调的设置。'))
        return page

    def open(self, key: str):
        """从别的页面跳过来；这里没有的任务就停在当前这一个。"""
        if key in self.topics:
            self.select(key)
        self.panel.open_page('tasks')

    # 选中和刷新 -------------------------------------------------------------
    def select(self, key: str):
        self.selected = key
        at = list(self.topics).index(key)
        for stack in (self.heads, self.stack, self.options, self.options_head):
            stack.setCurrentIndex(at)
        for k, row in self.rows.items():
            row.set_picked(k == key)
        self.share_lbl.setText(t('solo.share.helper') if self.topics[key].helper else t('solo.share.step'))
        self.list_area.ensureWidgetVisible(self.rows[key], 0, 6)
        self.refresh()

    def retranslate(self):
        self.list_heading.set_text(t('solo.heading.list'))
        self.options_heading.set_text(t('solo.heading.options'))
        self.stop_btn.setText(t('common.stop_f8'))
        for key, row_w in self.rows.items():
            topic = self.topics[key]
            shown = t(f'solo.helper.{key}.name', default=topic.name) if topic.helper else t(f'step.{key}.name', default=topic.name)
            row_w.name_lbl.setText(shown)
            row_w.setAccessibleName(shown)
        for i, (key, topic) in enumerate(self.topics.items()):
            banner = self.heads.widget(i)
            if banner is not None and hasattr(banner, 'set_text'):
                shown = t(f'solo.helper.{key}.name', default=topic.name) if topic.helper else t(f'step.{key}.name', default=topic.name)
                banner.set_text(shown)
        self.share_lbl.setText(t('solo.share.helper') if self.topics[self.selected].helper else t('solo.share.step'))
        self.refresh()

    def helper_on(self, key: str) -> bool:
        return key in self.panel.helpers.on

    def reload_done(self):
        try:
            progress = store.Progress(paths.STATE, self.page.cfg.reset_hour)
            self.done = {k for k, t in self.topics.items()
                         if not t.helper and _record_state(progress.get(k))[0] == Status.OK.value}
        except Exception:
            self.done = set()
        for key, row in self.rows.items():
            if key != self.job and not self.topics[key].helper:
                row.show_last(*(('今天做过了', 'mint') if key in self.done else (self.topics[key].hint, 'dim')))
        self.refresh()

    def refresh(self):
        key, topic = self.selected, self.topics[self.selected]
        for k in HELPERS:
            on = self.helper_on(k)
            self.rows[k].show_last('正在帮忙' if on else self.topics[k].hint, 'blue' if on else 'dim')
        busy = self.controller.active
        mine = busy and key in (self.job, self.waiting)
        stopping = self.page.start_btn.text() == t('common.stopping')
        self.stop_btn.setVisible(mine)
        self.stop_btn.setEnabled(mine and not stopping)
        if topic.helper:
            on = self.helper_on(key)
            self.plan_lbl.setText(t('solo.status.helping') if on else t('solo.status.idle'))
            self.note_lbl.setText(t('solo.note.helper'))
            if mine:
                self._button(t('common.starting'), None, 'dark', False)
            elif busy:
                self._busy_elsewhere()
            elif on:
                self._button(t('common.stop'), Icon.PAUSE_BOLD, 'red', True)
            else:
                self._button(t('common.start'), Icon.PLAY_SOLID, 'main', True)
            return
        self.plan_lbl.setText(self.page.summary_of(key))
        spends = catalog.BY_ID[key].spends
        spend_key = {'energy': 'dragon.spend.energy', 'idle': 'dragon.spend.idle', 'gift': 'dragon.spend.gift'}.get(spends, '')
        cost = t('solo.note.spends', resource=t(spend_key)) if spend_key else ''
        again = t('solo.note.done_again') if key in self.done else ''
        self.note_lbl.setText((again + cost) or t('solo.note.stay'))
        if mine:
            paused = self.controller.paused
            self._button(t('common.stopping') if stopping else t('common.resume') if paused else t('common.pause'),
                         Icon.PLAY_SOLID if paused else Icon.PAUSE_BOLD, 'green' if paused else 'dark', not stopping)
        elif busy:
            self._busy_elsewhere()
        else:
            self._button(t('common.run_again') if key in self.done else t('common.start'), Icon.PLAY_SOLID, 'main', True)

    def _busy_elsewhere(self):
        name = tr_text(self.topics[self.job or self.waiting].name) if self.job or self.waiting else t('nav.dragon')
        self.note_lbl.setText(t('solo.note.busy', name=name))
        self._button(t('common.start'), Icon.PLAY_SOLID, 'main', False)

    def _button(self, text: str, symbol, tone: str, on: bool):
        self.go_btn.setText(text)
        self.go_btn.symbol = symbol
        self.go_btn.set_tone(tone)
        self.go_btn.setEnabled(on)
        self.go_btn.setAccessibleName(f'{text} {self.topics[self.selected].name}')

    # 开始和停止 -------------------------------------------------------------
    def go(self):
        key = self.selected
        if self.controller.active:
            if key == self.job:
                self.page._toggle_pause()
            return
        if not self.topics[key].helper:
            if why := self.page.run_one(key):
                self._say(key, why, tone='danger')
        elif self.helper_on(key):
            self.stop_helper(key)
        else:
            self.start_helper(key)
        self.refresh()

    def stop(self):
        self.page._on_stop_clicked()
        self.refresh()

    def _say(self, key: str, text: str, **kw) -> Bubble:
        return self.talks[key].put(Bubble(text, **kw))

    def _on_started(self, _cfg, options):
        """不管从哪里开始的单项（这里点的，或者一条龙页的「只重做这一项」）都记到它的对话里。"""
        steps = [s for s in (options.only if options else ()) if s != 'launch']
        key = steps[0] if len(steps) == 1 and self.page.one == steps[0] and steps[0] in self.topics else ''
        self.job = key
        talk = key or self.waiting
        if not talk:
            self.refresh()
            return
        self.said = None
        name = self.topics[talk].name
        if key:
            self._say(key, self.page.summary_of(key), mine=True, title=('再做一次' if key in self.done else '开始') + name)
        else:
            self._say(talk, f'开始{name}', mine=True)
        self._say(talk, '游戏已经开着，直接接手。' if game_open() else '没看到游戏开着，我先启动游戏，进了大世界就开始。')
        self.card = self.talks[talk].put(WorkCard(f'正在做 · {name}' if key else '正在启动游戏'))
        self.rows[talk].show_last('正在做', 'blue')
        self.clock.start()
        self.refresh()

    def _on_event(self, e):
        if self.card is None:
            return
        if e.kind == 'step_start':
            self.card.add(f'{catalog.BY_ID[e.step].name} · 开始')
        elif e.kind == 'note' and e.text:
            self.card.add(e.text)
        elif e.kind == 'step_end' and e.result is not None:
            if e.step == (self.job or 'launch') or e.result.status != Status.OK:
                self.said = e.result
            if e.step == 'launch' and e.result.status == Status.OK:
                self.card.add(e.result.message or '已进入大世界')
        self.card.fit(self.talks[self.job or self.waiting].room())

    def _on_finished(self, outcome):
        key, helper, card = self.job, self.waiting, self.card
        self.job = self.waiting = ''
        self.card = None
        if not self.helping:
            self.clock.stop()
        if card is None:
            self.reload_done()
            return
        result = self.said
        use_outcome = (result is None or outcome.status == Status.STOPPED
                       or outcome.status == Status.FAILED and result.status == Status.OK)
        status = outcome.status if use_outcome else result.status
        word, tone = RESULTS.get(status, RESULTS[Status.FAILED])
        message = outcome.message if use_outcome else result.message
        talk = key or helper
        if helper and status == Status.OK:
            card.close_with('游戏准备好了', 'mint')
            self._switch_on(helper)
        else:
            card.close_with(f'{word} · {self.topics[talk].name}', tone)
            tail = '\n再点一次「开始」就重新来；详细过程在日志里。' if status == Status.FAILED else ''
            self._say(talk, (message or word) + tail, tone=tone, title=word)
        self.reload_done()
        if key:
            self.rows[key].show_last(f'{time.strftime("%H:%M")} {word}', tone)

    def _tick(self):
        if self.card is not None:
            self.card.tick()
        for card in self.helping.values():
            card.tick()

    # 一直开着的帮手 ----------------------------------------------------------
    def start_helper(self, key: str):
        if game_open():
            self._say(key, f'开始{self.topics[key].name}', mine=True)
            self._switch_on(key)
            return
        self.waiting = key
        if self.page.run_one('launch'):
            self.waiting = ''
            self._say(key, self.page.last_run_label.text(), tone='danger')

    def _switch_on(self, key: str):
        self.helping[key] = self.talks[key].put(WorkCard(f'正在帮忙 · {self.topics[key].name}'))
        self.clock.start()
        self.panel.helpers.start(key)

    def stop_helper(self, key: str):
        self.panel.helpers.stop(key)

    def _on_helper_note(self, text: str):
        for key, card in self.helping.items():
            if self.helper_on(key):
                card.add(text)
                card.fit(self.talks[key].room())

    def power_title(self) -> str:
        """侧边栏最下面那块牌子上写什么；空的就藏起来。"""
        on = [k for k in HELPERS if self.helper_on(k)]
        if not on:
            return ''
        key = on[0]
        name = t(f'solo.helper.{key}.name', default=self.topics[key].name)
        return t('solo.power.stop_helper', name=name)

    def follow_helpers(self):
        """帮手可能是按 F8 停的，也可能是它自己停的，在这里收尾。"""
        for key in [k for k in self.helping if not self.helper_on(k)]:
            self.helping.pop(key).close_with(f'已停下 · {self.topics[key].name}', 'gold')
        if not self.helping and self.card is None:
            self.clock.stop()
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.reload_done()      # 可能已经过了每天的刷新时间

    def apply_theme(self):
        for row in self.rows.values():
            row.apply_theme()
        for talk in self.talks.values():
            for bubble in talk.bubbles:
                bubble.apply_theme()
