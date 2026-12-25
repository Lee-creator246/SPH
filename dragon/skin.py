"""白银之城风格的外观：钴蓝、墨黑、银白大理石、淡金，加花体英文和细长数字。

对照游戏里的「历练」「城中动向」「红藤秘弈」几个页面配的。图案全部用代码画，没有用游戏里的图片；
英文字体在 fonts 目录，都是可以随程序分发的开源字体。每个页面都从这里取配色。
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF, QLinearGradient, QPainter, QPainterPath,
                           QPainterPathStroker, QPen, QPixmap, QPolygonF, QRadialGradient)
from PySide6.QtWidgets import QAbstractButton, QFrame, QStackedWidget, QWidget
from qfluentwidgets import isDarkTheme

ACCENT = '#2c5cf0'      # 开关、勾选、下拉框的强调色
SERIF = ('Noto Serif SC', 'Source Han Serif SC', '思源宋体', 'STZhongsong', '华文中宋', 'SimSun')
SANS = ('Microsoft YaHei UI', 'Microsoft YaHei')

DARK = dict(base='#04060d', panel='#0a1026',
            inset='#0b1330', chip='#152660', edge='#2f4b9c', ink='#f7f4ec', dim='#aebbe2',
            hover='#17307e', selected='#2149c4', border='#7aa0ff', blue='#8fb4ff',
            mint='#86ecd2', gold='#f3d98f',
            gray='#8793b5', danger='#ff7583',
            glass='rgba(7,11,28,214)', row='#1d3b8f', row2='#4a78e6', off='#111b3d', off2='#1c2c62',
            pick='#ffffff', pick2='#c9d5f2', pickink='#0b1330', pickdim='#3b4a78', goink='#0b1330',
            script='#6f97ff')
LIGHT = dict(base='#e9edf7', panel='#ffffff',
             inset='#f3f6fe', chip='#e3eafc', edge='#b4c4ee', ink='#0b1330', dim='#4a587f',
             hover='#dbe5fd', selected='#c9d9ff', border='#4a78e6', blue='#1c46c0',
            mint='#04705f', gold='#8a6206',
            gray='#6a7694', danger='#bf1230',
             glass='rgba(255,255,255,222)', row='#ffffff', row2='#c3d3fa', off='#f1f3f9', off2='#dfe4f0',
             pick='#0e2a86', pick2='#2f63ee', pickink='#ffffff', pickdim='#cbd9ff', goink='#ffffff',
             script='#4a78e6')

# 英文名只是装饰，有官方叫法的照游戏英文版写；清单里新加的步骤没有写也能用，会显示游戏名
ENGLISH = {'launch': 'Enter the City', 'survey': 'Inventory', 'training': 'Vitality', 'estate': 'City Property',
           'coffee': 'Coffeehouse', 'vine': 'Scarlet Gambit', 'gift': 'Acquaintances', 'rewards': 'Daily Records',
           # 下面是「单项任务」页的
           'hotel': "Hilbert's Hotel",
           'auto_combat': 'Combat', 'talk': 'Dialogue', 'quest': 'Tracking'}


def english(step_id: str) -> str:
    return ENGLISH.get(step_id, 'Silver Palace')


def colors():
    return DARK if isDarkTheme() else LIGHT


def _rule(who: str, back='', text='', line='', **more) -> str:
    """样式表的一条。line 写颜色就是 1 像素的边框，写 none 是没有边框。"""
    parts = {'background': back, 'color': text, 'border': line and (line if line == 'none' else f'1px solid {line}'), **more}
    return who + ' {' + '; '.join(f'{k.replace("_", "-")}: {v}' for k, v in parts.items() if v) + '}'


def stylesheet(c) -> str:
    """整个窗口的样式表：底板、文字颜色、按钮。画出来的牌子和卡片不在这里。"""
    clear = 'transparent'
    rules = [
        _rule('#shell', c['base']), _rule('#content', clear, line='none'), _rule('#divider', c['edge']),
        _rule('#panel', c['glass'], line=c['edge']), _rule('#inset', c['inset'], line=c['edge']),
        *(_rule(who, clear, line='none') for who in ('#clear', '#scroll', '#scroll > QWidget > QWidget')),
        _rule('QLabel[ink]', clear, c['ink'], 'none'),
        *(_rule(f'QLabel[ink="{name}"]', text=c[name]) for name in ('dim', 'gold', 'mint', 'blue', 'danger')),
        # 侧边栏深浅主题都是夜景，字不跟着变
        _rule('QLabel[ink="night"]', text='#f2efe6'), _rule('QLabel[ink="nightdim"]', text='#aab6d6'),
        _rule('QLabel[ink="chip"]', c['chip'], c['dim'], c['edge'], border_radius='2px', padding='1px 9px'),
        _rule('QPushButton[kind]', clear, c['ink'], clear, border_radius='2px', padding='0px'),
        _rule('QPushButton[kind="fold"]:hover', 'rgba(120, 146, 214, 60)', border_radius='6px'),
    ]
    for kind, pad in (('small', '0px'), ('secondary', '0px 13px')):
        who = f'QPushButton[kind="{kind}"]'
        rules += [_rule(who, c['chip'], line=c['edge'], padding=pad), _rule(who + ':disabled', text=c['dim']),
                  _rule(who + ':hover', c['selected'], line=c['border'])]
    # 牌子的底是 paint_plate 画的，这里只管字
    for kind in ('go', 'power'):
        who = f'QPushButton[kind="{kind}"]'
        rules += [_rule(who, clear, c['goink'] if kind == 'go' else '#ffffff', 'none', padding='0px 22px', font_weight='600'),
                  *(_rule(f'{who}[tone="{tone}"]', text='#ffffff') for tone in ('dark', 'red', 'green')),
                  _rule(who + ':disabled', text=c['dim'])]
    return '\n'.join(rules)


def font(size, bold=False, serif=None):
    """16 号以上的粗体算标题，用宋体；serif 可以强制指定。

    全程序统一：页面、卡片、任务的名字用宋体，设置项的名字和说明用黑体。
    """
    f = QFont()
    title = (bold and size >= 16) if serif is None else serif
    f.setFamilies([*SERIF, *SANS] if title else list(SANS))
    f.setPixelSize(size)
    if bold:
        f.setWeight(QFont.Bold if title else QFont.DemiBold)
    return f


FONTS = Path(__file__).resolve().parent / 'fonts'
#        文件名                             装不上时用的系统字体
LATIN = {'script': ('HerrVonMuellerhoff-Regular.ttf', 'Segoe Script'),
         'number': ('BodoniModa.ttf', 'Georgia'),
         'caps': ('Cinzel.ttf', 'Georgia')}


@lru_cache(maxsize=None)
def _family(kind: str) -> str:
    file, fallback = LATIN[kind]
    found = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(FONTS / file)))
    return found[0] if found else fallback


def latin(kind: str, size: int) -> QFont:
    """装饰英文：script 花体，number 细长数字，caps 小号大写字母。"""
    f = QFont(_family(kind))
    f.setPixelSize(size)
    if kind == 'number':
        f.setStretch(62)
    elif kind == 'caps':
        f.setLetterSpacing(QFont.AbsoluteSpacing, size * .24)
        f.setWeight(QFont.DemiBold)
    return f


# 画图小件 --------------------------------------------------------------------
def fit_script(text: str, size: int, room: float) -> QFont | None:
    """放得下的花体字号。地方太小就不画，不让装饰压住正文。"""
    wide = QFontMetricsF(latin('script', size)).horizontalAdvance(text)
    size = int(size * min(1, room / wide))
    return latin('script', size) if size >= 22 else None


def diamond(p: QPainter, x: float, y: float, r: float):
    p.drawPolygon(QPolygonF([QPointF(x, y - r), QPointF(x + r, y), QPointF(x, y + r), QPointF(x - r, y)]))


def star(p: QPainter, x: float, y: float, r: float):
    """四角星，游戏标题旁的那种。"""
    path = QPainterPath(QPointF(x, y - r))
    k = r * .16
    for tip, inner in (((x + r, y), (x + k, y - k)), ((x, y + r), (x + k, y + k)),
                       ((x - r, y), (x - k, y + k)), ((x, y - r), (x - k, y - k))):
        path.quadTo(QPointF(*inner), QPointF(*tip))
    p.drawPath(path)


def petals(p: QPainter, x: float, y: float, r: float):
    """四瓣花，游戏里签条顶上和卡片边上的那种。"""
    for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
        cx, cy = x + dx * r * .56, y + dy * r * .56
        path = QPainterPath(QPointF(x, y))
        side = r * .42
        path.quadTo(QPointF(cx + dy * side, cy + dx * side), QPointF(x + dx * r, y + dy * r))
        path.quadTo(QPointF(cx - dy * side, cy - dx * side), QPointF(x, y))
        p.drawPath(path)


def squares(p: QPainter, x: float, y: float, color, size: float = 7):
    """错开的小方框，游戏标题边上常见。"""
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(color), 1.4))
    p.drawRect(QRectF(x, y, size, size))
    p.drawRect(QRectF(x + size * 1.35, y + size * .85, size * .7, size * .7))
    p.fillRect(QRectF(x - size * .55, y + size * 1.2, size * .5, size * .5), QColor(color))


def vine(p: QPainter, x: float, y: float, k: float, flip: int = 1):
    """一枝卷草，做角落的底纹。"""
    path = QPainterPath(QPointF(x, y))
    for dx, dy, turn in ((34, -20, 1), (62, -52, -1), (104, -60, 1)):
        path.moveTo(x, y)
        ex, ey = x + dx * k * flip, y + dy * k
        path.cubicTo(QPointF(x + dx * .5 * k * flip, y + turn * 6 * k), QPointF(ex, ey + 26 * k), QPointF(ex, ey))
        path.cubicTo(QPointF(ex, ey - 12 * k), QPointF(ex - 16 * k * flip, ey - 12 * k), QPointF(ex - 14 * k * flip, ey))
        path.cubicTo(QPointF(ex - 12 * k * flip, ey + 6 * k), QPointF(ex - 5 * k * flip, ey + 5 * k),
                     QPointF(ex - 6 * k * flip, ey))
    p.drawPath(path)


def plate_path(box: QRectF, r: float) -> QPainterPath:
    """四角向内凹的牌子。"""
    x, y, x2, y2, d = box.left(), box.top(), box.right(), box.bottom(), r * 2
    path = QPainterPath(QPointF(x + r, y))
    path.lineTo(x2 - r, y)
    path.arcTo(QRectF(x2 - r, y - r, d, d), 180, 90)
    path.lineTo(x2, y2 - r)
    path.arcTo(QRectF(x2 - r, y2 - r, d, d), 90, 90)
    path.lineTo(x + r, y2)
    path.arcTo(QRectF(x - r, y2 - r, d, d), 0, 90)
    path.lineTo(x, y + r)
    path.arcTo(QRectF(x - r, y - r, d, d), 270, 90)
    path.closeSubpath()
    return path


def _blend(box: QRectF, stops, vertical=False) -> QLinearGradient:
    g = QLinearGradient(box.topLeft(), box.bottomLeft() if vertical else box.topRight())
    for at, color in stops:
        g.setColorAt(at, QColor(color))
    return g


#        底色从左到右                                          描边
TONES = {
    'main': (((0, '#b9c6e6'), (.3, '#ffffff'), (.7, '#eef2fc'), (1, '#b3c2e6')), '#ffffff'),
    'main-light': (((0, '#12349c'), (.5, '#2f63ee'), (1, '#12349c')), '#0b1330'),
    'dark': (((0, '#0a1230'), (.5, '#04060d'), (1, '#0a1230')), '#e8d4a0'),
    'red': (((0, '#74081f'), (.5, '#c81a3e'), (1, '#74081f')), '#ffb3bd'),
    'green': (((0, '#0a5a50'), (.5, '#159a84'), (1, '#0a5a50')), '#b4f5e4'),
}


def paint_plate(p: QPainter, rect, tone: str, *, hover=False, down=False, enabled=True):
    p.setRenderHint(QPainter.Antialiasing)
    box = QRectF(rect).adjusted(.5, .5, -.5, -.5)
    radius = 6 if box.height() >= 44 else 4
    path = plate_path(box, radius)
    stops, line = TONES['main-light' if tone == 'main' and not isDarkTheme() else tone]
    if not enabled:
        c = colors()
        p.setPen(QPen(QColor(c['edge']), 1))
        p.setBrush(QColor(c['chip']))
        p.drawPath(path)
        return
    p.setPen(QPen(QColor(line), 1))
    p.setBrush(_blend(box, stops))
    p.drawPath(path)
    if hover or down:
        p.fillPath(path, QColor(0, 0, 0, 38) if down else QColor(255, 255, 255, 70 if tone == 'main' else 34))
    p.setPen(Qt.NoPen)
    if tone == 'main':      # 牌子下沿压一道钴蓝，像游戏里的「挑战」
        p.save()
        p.setClipPath(path)
        p.fillRect(QRectF(box.left(), box.bottom() - box.height() * .13, box.width(), box.height()),
                   QColor('#2a55e8' if isDarkTheme() else '#0b1330'))
        p.restore()
    mark = QColor('#2a55e8' if tone == 'main' and isDarkTheme() else line)
    p.setBrush(mark)
    for x in (box.left() + 10, box.right() - 10):
        diamond(p, x, box.center().y(), 2.6)


# (离左边多远, 宽, 高, 样式)，按 1000 宽写，画的时候按比例铺开
CITY = ((0, 60, 20, 'roof'), (52, 26, 44, 'spire'), (78, 70, 24, 'roof'), (140, 16, 58, 'spire'),
        (154, 46, 30, 'twin'), (205, 80, 18, 'roof'), (270, 22, 38, 'spire'), (300, 64, 26, 'roof'),
        (352, 30, 50, 'dome'), (390, 90, 20, 'roof'), (470, 20, 66, 'spire'), (488, 54, 34, 'twin'),
        (550, 76, 22, 'roof'), (610, 28, 46, 'dome'), (646, 60, 26, 'roof'), (700, 18, 72, 'spire'),
        (716, 60, 36, 'twin'), (782, 70, 22, 'roof'), (836, 24, 52, 'spire'), (866, 58, 28, 'roof'),
        (915, 32, 44, 'dome'), (950, 60, 24, 'roof'))


def skyline(base: float, width: float, grow: float) -> QPainterPath:
    city = QPainterPath()
    city.setFillRule(Qt.WindingFill)
    k = width / 1000
    city.addRect(QRectF(0, base - 18 * grow, width, 18 * grow))     # 墙根，免得楼与楼之间漏出亮缝
    for x, w, h, kind in CITY:
        x, w, h = x * k, max(8.0, w * k), h * grow
        top = base - h
        if kind == 'spire':
            city.addRect(QRectF(x, top + h * .45, w, h * .55))
            city.addPolygon(QPolygonF([QPointF(x - 1, top + h * .45), QPointF(x + w / 2, top),
                                       QPointF(x + w + 1, top + h * .45)]))
        elif kind == 'twin':
            city.addRect(QRectF(x, top + h * .35, w, h * .65))
            for tx in (x, x + w * .78):
                tw = w * .22
                city.addPolygon(QPolygonF([QPointF(tx, top + h * .36), QPointF(tx + tw / 2, top - h * .1),
                                           QPointF(tx + tw, top + h * .36)]))
        elif kind == 'dome':
            city.addRect(QRectF(x, top + h * .4, w, h * .6))
            city.addEllipse(QRectF(x, top + h * .12, w, h * .56))
            city.addRect(QRectF(x + w / 2 - .7, top - h * .08, 1.4, h * .3))
        else:
            city.addRect(QRectF(x, top + h * .4, w, h * .6))
            city.addPolygon(QPolygonF([QPointF(x - 2, top + h * .42), QPointF(x + w * .2, top),
                                       QPointF(x + w * .8, top), QPointF(x + w + 2, top + h * .42)]))
    return city


def ribbon(points, wide: float) -> QPainterPath:
    """两头尖、中间粗的一笔。points 是起点加若干段三次曲线。"""
    line = QPainterPath(QPointF(*points[0]))
    for i in range(1, len(points), 3):
        line.cubicTo(*(QPointF(*points[k]) for k in (i, i + 1, i + 2)))
    left, right = [], []
    for i in range(61):
        t = i / 60
        at, turn = line.pointAtPercent(t), math.radians(line.angleAtPercent(t))
        half = (.6 + (wide - .6) * math.sin(math.pi * t) ** 1.3) / 2
        side = QPointF(math.sin(turn) * half, math.cos(turn) * half)
        left.append(at + side)
        right.append(at - side)
    path = QPainterPath()
    path.addPolygon(QPolygonF(left + right[::-1]))
    return path


def rose(cx: float, cy: float, r: float) -> QPainterPath:
    """一笔卷成的玫瑰：从花心往外越来越宽，最后收尖。"""
    left, right = [], []
    for i in range(151):
        t = i / 150
        turn, far = t * math.pi * 4.6 - .9, r * (.1 + .9 * t ** 1.15)
        half = r * (.09 + .3 * t) * (1 - max(0, (t - .86) / .14) * .95) * (.62 + .38 * math.sin(turn * 2.5) ** 2) / 2
        for line, d in ((left, far + half), (right, far - half)):
            line.append(QPointF(cx + math.cos(turn) * d * .95, cy + math.sin(turn) * d))
    path = QPainterPath()
    path.addPolygon(QPolygonF(left + right[::-1]))
    return path


@lru_cache(maxsize=None)
def wordmark() -> tuple[QPainterPath, ...]:
    """SILVER PALACE 艺术字：粗衬线大写字母，中间一朵玫瑰，几处飞起的笔画。

    只学游戏标题的写法，笔画是自己画的，没有描它的图。分成多块返回，因为叠在一起时
    方向相反的笔画会互相挖空，要一块一块填色。
    """
    f = QFont(_family('caps'))
    f.setPixelSize(140)
    f.setWeight(QFont.ExtraBold)
    bold = QPainterPathStroker()
    bold.setWidth(4.6)
    bold.setJoinStyle(Qt.MiterJoin)
    parts, spots, x = [], [], 0.0

    def put(word):
        nonlocal x
        for ch in word:
            glyph = QPainterPath()
            glyph.addText(QPointF(0, 0), f, ch)
            box = glyph.boundingRect()
            glyph.translate(x - box.left(), 0)
            parts.append(glyph.united(bold.createStroke(glyph)))
            spots.append((x, x + box.width()))
            x += box.width() + (9 if ch in 'SI' else 3)

    put('SILVER')
    mid, x = x + 48, x + 106
    put('PALACE')
    s, r, e = spots[0][0], spots[5][1], spots[11][1]
    parts.append(ribbon([(s + 38, -92), (s + 52, -128), (s + 92, -116), (s + 122, -134),
                         (s + 134, -141), (s + 148, -138), (s + 152, -128)], 14))       # S 头上飞起的一笔
    parts.append(ribbon([(s + 8, -14), (s - 14, -18), (s - 26, -42), (s - 12, -60),
                         (s - 6, -66), (s + 4, -62), (s + 2, -54)], 12))                # S 左边的回钩
    parts.append(ribbon([(r - 24, -26), (r + 2, 18), (r + 70, 22), (r + 88, -24)], 15))  # R 的腿托住玫瑰
    parts.append(rose(mid, -54, 50))
    parts.append(ribbon([(mid - 18, -88), (mid - 10, -120), (mid + 14, -124), (mid + 6, -152)], 14))
    parts.append(ribbon([(mid + 20, -92), (mid + 52, -116), (mid + 78, -92), (mid + 104, -116)], 14))
    for a, b in (spots[7], spots[9]):       # 两个 A 的横笔甩到下一个字母
        parts.append(ribbon([(a + 16, -34), (a + 42, -54), (b - 14, -38), (b + 16, -4)], 9))
    parts.append(ribbon([(e - 16, -88), (e + 22, -92), (e + 18, -146), (e - 26, -136),
                         (e - 40, -132), (e - 38, -120), (e - 28, -120)], 14))          # 末尾 E 往回绕
    return tuple(parts)


def paint_wordmark(p: QPainter, box: QRectF, top: str, bottom: str):
    """把艺术字按比例放进 box，居中，从上到下由 top 渐变到 bottom。"""
    full = QRectF()
    for part in wordmark():
        full = full.united(part.boundingRect())
    k = min(box.width() / full.width(), box.height() / full.height())
    p.save()
    p.translate(box.center())
    p.scale(k, k)
    p.translate(-full.center())
    p.setPen(Qt.NoPen)
    p.setBrush(_blend(full, ((0, top), (.35, top), (1, bottom)), True))
    for part in wordmark():
        p.drawPath(part)
    p.restore()


class Painted:
    """背景画一次就存成图，大小或主题变了才重画。"""
    _cache = None
    _key = None

    def backdrop(self) -> QPixmap:
        key = (self.width(), self.height(), isDarkTheme(), self.devicePixelRatioF())
        if self._key != key:
            ratio = self.devicePixelRatioF()
            pix = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
            pix.setDevicePixelRatio(ratio)
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            self.draw(p, float(self.width()), float(self.height()))
            p.end()
            self._cache, self._key = pix, key
        return self._cache


class NightWall(Painted, QWidget):
    """侧边栏：从墨黑到钴蓝的夜空，底部是城市剪影。深色、浅色主题都用夜景。"""

    def draw(self, p, w, h):
        p.fillRect(QRectF(0, 0, w, h), _blend(QRectF(0, 0, w, h), (
            (0, '#04060d'), (.35, '#07103a'), (.75, '#143cc0'), (1, '#4f7cf2')), True))
        # 从塔尖打上去的一束光
        beam = QPolygonF([QPointF(w * .46, h), QPointF(w * .54, h), QPointF(w * .98, h * .3), QPointF(w * .5, h * .3)])
        light = QLinearGradient(0, h, 0, h * .3)
        light.setColorAt(0, QColor(190, 212, 255, 120))
        light.setColorAt(1, QColor(190, 212, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(light)
        p.drawPolygon(beam)
        p.setBrush(QColor(255, 255, 255, 150))
        for i in range(16):
            star(p, (i * 71 + 23) % w, h * .16 + (i * 97 + 11) % (h * .5), 1.6 + i % 3 * .7)
        p.setBrush(QColor(12, 34, 120, 190))
        p.drawPath(skyline(h, 620, 3.4).translated(-250, 0))
        p.setBrush(QColor(4, 7, 20, 240))
        p.drawPath(skyline(h, 560, 1.9).translated(-60, 0))
        if w > 100:
            paint_wordmark(p, QRectF(12, 42, w - 24, 34), '#ffffff', '#9db8ff')
            tail = latin('caps', 10)
            tail.setLetterSpacing(QFont.AbsoluteSpacing, 6)
            half = QFontMetricsF(tail).horizontalAdvance('HELPER') / 2
            p.setFont(tail)
            p.setPen(QColor('#f3d98f'))
            p.drawText(QPointF(w / 2 - half + 3, 93), 'HELPER')
            for side in (-1, 1):
                p.fillRect(QRectF(w / 2 + side * (half + 26) - 14, 89, 28, 1), QColor(243, 217, 143, 150))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self.backdrop())
        p.fillRect(self.width() - 1, 0, 1, self.height(), QColor(243, 217, 143, 150))


class Stage(Painted, QStackedWidget):
    """每个页面后面的大背景：钴蓝天幕、城市剪影、棋盘和一行花体字。"""

    def draw(self, p, w, h):
        dark = isDarkTheme()
        box = QRectF(0, 0, w, h)
        p.fillRect(box, _blend(box, ((0, '#04060d'), (.4, '#081340'), (.82, '#1a46cc'), (1, '#6c93f5')) if dark else (
            (0, '#f7f9ff'), (.5, '#e4ebfd'), (1, '#a9c0fb')), True))
        glow = QRadialGradient(QPointF(w * .5, h * .96), w * .5)
        glow.setColorAt(0, QColor(205, 220, 255, 120 if dark else 200))
        glow.setColorAt(1, QColor(205, 220, 255, 0))
        p.fillRect(box, glow)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(14, 40, 140, 170) if dark else QColor(118, 148, 226, 90))
        p.drawPath(skyline(h, w * 1.2, 4.2).translated(-w * .1, 0))
        p.setBrush(QColor(4, 7, 22, 225) if dark else QColor(62, 92, 176, 110))
        p.drawPath(skyline(h, w, 2.4))
        p.setPen(QPen(QColor(122, 160, 255, 70 if dark else 110), 1.2))
        p.setBrush(Qt.NoBrush)
        vine(p, w, 150, 1.5, -1)    # 左边是页面标题，不放花纹

    def paintEvent(self, _event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self.backdrop())


def paint_marble(p: QPainter, box: QRectF):
    """选中用的银白大理石条（浅色主题是钴蓝），两头各有一个蓝方块。"""
    c = colors()
    p.setPen(Qt.NoPen)
    p.fillRect(box, _blend(box, ((0, c['pick2']), (.25, c['pick']), (.7, c['pick']), (1, c['pick2'])) if isDarkTheme()
                          else ((0, c['pick']), (1, c['pick2']))))
    p.save()
    p.setClipRect(box)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(110, 132, 188, 70) if isDarkTheme() else QColor(255, 255, 255, 46), 1.1))
    for at in (.38, .56, .81):      # 石纹
        x = box.left() + box.width() * at
        vein = QPainterPath(QPointF(x, box.top()))
        vein.cubicTo(QPointF(x + 16, box.top() + box.height() * .3), QPointF(x - 14, box.top() + box.height() * .6),
                     QPointF(x + 22, box.bottom()))
        p.drawPath(vein)
    p.restore()


def paint_nav(p: QPainter, rect, *, on: bool, hover: bool, focus: bool = False):
    """侧边栏的一行：选中的是银白大理石签条，顶上一朵蓝花，两头蓝菱形。"""
    p.setRenderHint(QPainter.Antialiasing)
    box = QRectF(rect).adjusted(5, 4, -5, -4)
    if on:
        p.fillRect(box, _blend(box, ((0, '#b9c8ee'), (.3, '#ffffff'), (.72, '#f3f6ff'), (1, '#b3c4ee'))))
        p.fillRect(QRectF(box.left(), box.bottom() - 3, box.width(), 3), QColor('#2a55e8'))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#2a55e8'))
        for x in (box.left(), box.right()):
            diamond(p, x, box.center().y(), 5)
        if box.width() > 80:    # 收起时只剩图标，花会压在上面
            petals(p, box.right() - 17, box.center().y() - 1, 9)
    elif hover:
        p.fillRect(box, QColor(122, 160, 255, 70))
    if focus:
        p.setPen(QPen(QColor('#f3d98f'), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(box)


def paint_row(p: QPainter, rect, *, picked: bool, on: bool, hover: bool, side):
    """任务编排里的一项：钴蓝卡片，右边一道银边和半朵花。"""
    c = colors()
    p.setRenderHint(QPainter.Antialiasing)
    box = QRectF(rect)
    if picked:
        paint_marble(p, box)
    else:
        a, b = ('row', 'row2') if on else ('off', 'off2')
        p.fillRect(box, _blend(box, ((0, c[a]), (.45, c[a]), (1, c[b]))))
        if hover:
            p.fillRect(box, QColor(140, 175, 255, 46))
    p.save()
    p.setClipRect(box)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#2a55e8') if picked and isDarkTheme() else QColor(255, 255, 255, 150 if on or picked else 60))
    petals(p, box.right() - 3, box.center().y(), 12)
    p.restore()
    p.fillRect(QRectF(box.right() - 3, box.top(), 3, box.height()), QColor(214, 224, 246, 235 if on or picked else 90))
    p.fillRect(QRectF(box.left(), box.top(), 4, box.height()), QColor(side))
    p.fillRect(QRectF(box.left(), box.top(), box.width(), 1), QColor(200, 216, 255, 110 if on else 40))


class Banner(QWidget):
    """大标题：中文宋体后面接一行花体英文，旁边几个小方框。"""

    def __init__(self, text: str, latin_text: str, size: int = 28):
        super().__init__()
        self.text, self.latin_text, self.size_ = text, latin_text, size
        self.setAccessibleName(text)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedHeight(int(size * 2.35))     # 花体的 g、f、J 尾巴很长，矮了会被切平
        self.setMinimumWidth(int(QFontMetricsF(font(size, True)).horizontalAdvance(text)) + 24)

    def set_text(self, text: str):
        self.text = text
        self.setAccessibleName(text)
        self.setMinimumWidth(int(QFontMetricsF(font(self.size_, True)).horizontalAdvance(text)) + 24)
        self.update()

    def sizeHint(self):
        wide = QFontMetricsF(latin('script', int(self.size_ * 1.95))).horizontalAdvance(self.latin_text)
        size = self.minimumSize()
        size.setWidth(int(size.width() + wide) + 26)
        return size

    def paintEvent(self, _event):
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n, base = self.size_, self.size_ * 1.45
        wide = QFontMetricsF(font(n, True)).horizontalAdvance(self.text)
        script = fit_script(self.latin_text, int(n * 1.95), self.width() - wide - 28)
        if script:
            if self.latin_text == 'Journal':    # 只有它上下都长，比标题控件还高一点
                script.setPixelSize(int(script.pixelSize() * .95))
            words = QPainterPath()
            words.addText(QPointF(wide + 8, base + n * .2), script, self.latin_text)
            # J、g 这类字尾巴特别长，超出控件就整行往上提，免得被切平
            words.translate(0, min(0, self.height() - 1 - words.boundingRect().bottom()))
            p.fillPath(words, QColor(c['script']))
        squares(p, 0, 2, c['script'], n * .24)
        p.setPen(QColor(c['ink']))
        p.setFont(font(n, True))
        p.drawText(QPointF(1, base), self.text)
        p.fillRect(QRectF(1, base + n * .34, wide * .55, 2), QColor(c['gold']))


class Heading(QWidget):
    """面板小标题：中文下面一行小号大写英文。"""

    def __init__(self, text: str, latin_text: str, size: int = 18):
        super().__init__()
        self.text, self.latin_text, self.size_ = text, latin_text.upper(), size
        self.setAccessibleName(text)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        wide = max(QFontMetricsF(font(size, True)).horizontalAdvance(text) + 14,
                   QFontMetricsF(latin('caps', 8)).horizontalAdvance(self.latin_text))
        self.setFixedSize(int(wide) + 6, int(size * 1.35) + 12)

    def set_text(self, text: str):
        self.text = text
        self.setAccessibleName(text)
        wide = max(QFontMetricsF(font(self.size_, True)).horizontalAdvance(text) + 14,
                   QFontMetricsF(latin('caps', 8)).horizontalAdvance(self.latin_text))
        self.setFixedSize(int(wide) + 6, int(self.size_ * 1.35) + 12)
        self.update()

    def paintEvent(self, _event):
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c['gold']))
        diamond(p, 4, self.size_ * .72, 4)
        p.setPen(QColor(c['ink']))
        p.setFont(font(self.size_, True))
        p.drawText(QPointF(14, self.size_ * 1.08), self.text)
        p.setPen(QColor(c['script']))
        p.setFont(latin('caps', 8))
        p.drawText(QPointF(1, self.height() - 3), self.latin_text)


class Tally(QWidget):
    """今日进度的大数字牌：钴蓝底、四角星、细长数字，像游戏里的活跃度。"""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(92)
        self.done, self.total = 0, 0

    def show_count(self, done: int, total: int):
        self.done, self.total = done, total
        self.setAccessibleName(f'今日进度 {done} / {total}')
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        box = QRectF(0, 0, w, h)
        p.fillRect(box, _blend(box, ((0, '#0a1f74'), (.55, '#2350de'), (1, '#0a1f74'))))
        p.save()
        p.setClipRect(box)
        p.setPen(QPen(QColor(170, 198, 255, 90), 1.2))
        vine(p, w - 4, h + 6, .95, -1)
        p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#ffffff'))
        star(p, 38, h / 2, 26)
        p.setBrush(QColor('#2350de'))
        diamond(p, 38, h / 2, 6)
        p.setPen(QColor('#ffffff'))
        # 按字形的实际右边界排：高分屏上字宽的估算会偏小，斜线会压到数字
        big = QPainterPath()
        big.addText(QPointF(76, h - 20), latin('number', 76), str(self.done))
        p.fillPath(big, QColor('#ffffff'))
        x = big.boundingRect().right() + 8
        p.setPen(QColor('#d5e1ff'))
        p.setFont(latin('number', 40))
        p.drawText(QPointF(x + 18, h - 20), str(self.total))
        script = fit_script('Progress', 38, w - x - 18)
        if script:      # 大数字右边、总数上面的空处
            p.setPen(QColor(178, 204, 255, 200))
            p.setFont(script)
            p.drawText(QRectF(x, 4, w - x - 12, 34), Qt.AlignRight | Qt.AlignVCenter, 'Progress')
        p.setPen(QPen(QColor('#f3d98f'), 1.6))
        p.drawLine(QPointF(x, h - 18), QPointF(x + 13, h - 50))
        p.setPen(Qt.NoPen)
        p.fillRect(QRectF(0, 0, w, 1), QColor(214, 226, 255, 200))
        p.fillRect(QRectF(0, h - 3, w, 3), QColor('#f3d98f'))


class Frame(QFrame):
    """带角花的面板：四角金线，右下角一枝卷草，上沿一朵蓝花。"""

    def __init__(self):
        super().__init__()
        self.setObjectName('panel')

    def paintEvent(self, event):
        super().paintEvent(event)
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h, n = self.width() - .5, self.height() - .5, 30
        p.setPen(QPen(QColor(90, 128, 236, 60), 1.2))
        vine(p, w - 6, h - 6, 1.25, -1)
        gold = QColor(c['gold'])
        p.setPen(QPen(gold, 1.6))
        for x, y, dx, dy in ((.8, .8, 1, 1), (w - .3, .8, -1, 1), (.8, h - .3, 1, -1), (w - .3, h - .3, -1, -1)):
            p.drawLine(QPointF(x, y), QPointF(x + n * dx, y))
            p.drawLine(QPointF(x, y), QPointF(x, y + n * dy))
        p.setPen(Qt.NoPen)
        p.setBrush(gold)
        for x in (7, w - 6.5):
            for y in (7, h - 6.5):
                diamond(p, x, y, 2.8)
        p.setBrush(QColor(c['script']))
        petals(p, w / 2, 9, 8)


def paint_tick(p: QPainter, x: float, y: float, on: bool, *, enabled=True, picked=False, focus=False, hover=False):
    """勾选框，占 26×26。"""
    c = colors()
    p.setRenderHint(QPainter.Antialiasing)
    p.save()
    p.translate(x, y)
    if not enabled:
        p.setOpacity(.45)
    edge = QColor(c['pickink'] if picked else c['gold'] if hover else c['dim'])
    if on:
        fill = QColor(c['pickink'] if picked else c['gold'])
        mark = QColor(c['pick'] if picked else c['panel'])
    else:
        fill, mark = QColor(0, 0, 0, 0), None
    p.setPen(QPen(fill if on else edge, 1.4))
    p.setBrush(fill)
    p.drawPath(plate_path(QRectF(4.5, 4.5, 17, 17), 2.5))
    if mark is not None:
        p.setPen(QPen(mark, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(8.6, 13.2), QPointF(11.8, 16.4), QPointF(17.6, 9.6)]))
    if focus:
        p.setPen(QPen(QColor(c['blue']), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(1.5, 1.5, 23, 23))
    p.restore()


def paint_lever(p: QPainter, rect, at: float, on: bool, enabled: bool, hover: bool):
    """开关：一条凹角的槽，里面一颗菱形滑到右边就是开。at 是控件自带的滑动位置（5 到 25）。"""
    c = colors()
    p.setRenderHint(QPainter.Antialiasing)
    if not enabled:
        p.setOpacity(.42)
    box = QRectF(rect).adjusted(1, 2, -1, -2)
    path = plate_path(box, 4)
    p.setPen(QPen(QColor(c['gold'] if on else c['border'] if hover else c['edge']), 1.2))
    p.setBrush(_blend(box, ((0, '#12349c'), (1, '#2f63ee'))) if on else QColor(c['inset']))
    p.drawPath(path)
    x, y = box.left() + 10 + (at - 5) / 20 * (box.width() - 20), box.center().y()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#ffffff') if on else QColor(c['dim']))
    diamond(p, x, y, 7)
    if on:
        p.setBrush(QColor('#2350de'))
        diamond(p, x, y, 2.6)


def control_sheets(name: str) -> tuple[str, str]:
    """下拉框、数字框换成直角钴蓝边，去掉现成控件的灰底圆角。返回 (浅色, 深色)。"""
    def sheet(c):
        return (f'{name} {{background:{c["inset"]}; border:1px solid {c["edge"]}; border-radius:0px; color:{c["ink"]}}}'
                f'{name}:hover {{background:{c["chip"]}; border:1px solid {c["border"]}}}'
                f'{name}:pressed, {name}:focus {{background:{c["chip"]}; border:1px solid {c["gold"]}}}'
                f'{name}:disabled {{color:{c["gray"]}; background:transparent; border:1px solid {c["edge"]}}}')
    return sheet(LIGHT), sheet(DARK)


def menu_sheets() -> tuple[str, str]:
    def sheet(c):
        return (f'MenuActionListWidget#comboListWidget {{background:{c["panel"]}; border:1px solid {c["border"]}; border-radius:0px}}'
                f'MenuActionListWidget#comboListWidget::item {{color:{c["ink"]}; border-radius:0px}}'
                f'MenuActionListWidget#comboListWidget::item:hover, MenuActionListWidget#comboListWidget::item:selected {{background:{c["selected"]}}}')
    return sheet(LIGHT), sheet(DARK)


class Tick(QAbstractButton):
    """任务前面的勾选框。选中的任务底色是银白的，现成控件在上面看不清，所以自己画。"""

    def __init__(self, checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.PointingHandCursor)
        self.picked = False

    def paintEvent(self, _event):
        paint_tick(QPainter(self), 0, 0, self.isChecked(), enabled=self.isEnabled(), picked=self.picked,
                   focus=self.hasFocus())


class Cross(QAbstractButton):
    """卡片右边的小叉：移出清单。平时很淡，鼠标放上去才亮。"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(22, 26)
        self.setCursor(Qt.PointingHandCursor)
        self.picked = False

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, _event):
        if not self.isEnabled():
            return
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lit = self.underMouse() or self.hasFocus()
        ink = QColor(c['danger'] if lit and not self.picked else '#bf1230' if lit else c['pickink' if self.picked else 'ink'])
        ink.setAlpha(255 if lit else 120)
        p.setPen(QPen(ink, 2 if lit else 1.6, Qt.SolidLine, Qt.RoundCap))
        x, y, r = 10, self.height() / 2, 4.6
        p.drawLine(QPointF(x - r, y - r), QPointF(x + r, y + r))
        p.drawLine(QPointF(x - r, y + r), QPointF(x + r, y - r))


class Ladder(QWidget):
    """今日进度：一条横线上每个任务一颗菱形，做完的填实。"""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(22)
        self.states: list[str] = []

    def show_states(self, states):
        self.states = list(states)
        self.update()

    def paintEvent(self, _event):
        n = len(self.states)
        if not n:
            return
        c = colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        y, left, right = self.height() / 2, 9.0, self.width() - 9.0
        p.setPen(QPen(QColor(c['edge']), 2))
        p.drawLine(QPointF(left, y), QPointF(right, y))
        gap = (right - left) / max(1, n - 1)
        for i, state in enumerate(self.states):
            x = left + gap * i if n > 1 else self.width() / 2
            color = QColor(c[{'ok': 'ink', 'running': 'blue', 'failed': 'danger', 'warn': 'gold'}.get(state, 'edge')])
            p.setPen(QPen(color if state != 'wait' else QColor(c['dim']), 1.4))
            p.setBrush(QColor(c['panel']) if state in ('wait', 'skip') else color)
            diamond(p, x, y, 9 if state == 'running' else 6.5)
