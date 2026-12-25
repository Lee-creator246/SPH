"""旅馆房间里看得到的字：第几间、现在要做什么、有哪些门、准星旁边有什么可以按。

房门、任务、按键的叫法对照了 MurasakiYou/silver-palace-bureau 的 automation/tasks/hilbert_zh.py
（MIT，Copyright (c) 2026 Murasaki）。远处的门字太小读不出，再找战斗门上交叉双剑的图标，图是从自己的录像里截的。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np

from ..reading import Box, Page, closeup, number
from ..walking import picture

FLOOR: Box = (19, 95, 106, 128)
TASK: Box = (20, 150, 420, 300)             # 左上角的任务
SKY: Box = (28, 0, 1252, 400)               # 门牌飘在这一带
HUD: Box = (0, 0, 330, 310)
ROWS: Box = (640, 325, 880, 475)            # 准星右边可以按 F 的几行
BELOW = 24                                  # 字比图标低这么多。下面说的高度都按图标算
SWORDS, SURE = (13, 15, 17, 19, 22, 25, 28, 32, 37), .8      # 图标多宽；真的门 0.85 以上，没有门的画面最高 0.75
FIGHTS = ('normal', 'hard')
NAMES = {'normal': '普通战斗', 'hard': '困难战斗', 'final': '首领战斗', 'supply': '补给商店', 'event': '随机事件'}
ACTIONS = ('开启战斗', '开始战斗', '开启事件', '领取奖励', '购买', '恢复生命值', '退房离店', '住宿激励', '印象唤醒')


@dataclass(frozen=True)
class Door:
    kind: str                               # normal hard final supply event
    x: int
    y: int                                  # 图标的高度，越小离门越近


def floor(page: Page) -> tuple[int, int] | None:
    """第几间、一共几间。"""
    got = number(page, FLOOR, r'(?:^|\D)(\d{1,2})/(8|12)(?!\d)')
    return got if got and 1 <= got[0] <= got[1] else None


def task(page: Page) -> str:
    """现在要做什么：fight 正在打，door 选门，start 去开战，event 随机事件，supply 补给房，leave 退房。看不清是空串。"""
    text = ''.join(w.text for w in closeup(page, TASK, 1.5).all('.'))
    for what, pattern in (('leave', '算本局|交互后结算|额外挑战'), ('door', '选择?一?扇门|下一?个?房间'), ('start', '开[启肩]战斗'),
                          ('event', '随机事件'), ('supply', '恢复状态|进行交易'), ('fight', '击败|存活')):
        if re.search(pattern, text):
            return what
    return ''


def kind_of(text: str) -> str:
    """门牌上的字是哪一种门。读错一个字也认得，比如「卜给商店」。认不出返回空串。"""
    text = re.sub('[^\u4e00-\u9fff]', '', text)
    if not 2 <= len(text) <= 7 or re.search('开启|开始|结束|退出|击败|限时|交互|住宿|激励|无限|无尽', text):
        return ''
    if text == '补给' or text.endswith('商店') or sum(c in text for c in '补给商店') >= 3:
        return 'supply'
    if sum(c in text for c in '随机事件') >= 3:
        return 'event'
    if '战斗' not in text:
        return ''
    return 'final' if re.search('首领|领战斗|首额', text) else 'normal' if text in ('战斗', '普通战斗') else 'hard'


_swords: list[np.ndarray] = []


def swords(page: Page, box: Box = SKY) -> list[Door]:
    """按图标找战斗门。红的是普通，蓝的是困难。"""
    if not _swords:
        whole = cv2.cvtColor(picture('hotel_battle'), cv2.COLOR_BGR2GRAY)
        _swords.extend(cv2.resize(whole, (w, round(w * whole.shape[0] / whole.shape[1])), interpolation=cv2.INTER_AREA) for w in SWORDS)
    x0, y0, x1, y1 = box
    view = page.image[y0:y1, x0:x1]
    gray, hits = cv2.cvtColor(view, cv2.COLOR_BGR2GRAY), []
    for shape in _swords:
        h, w = shape.shape
        if gray.shape[0] < h or gray.shape[1] < w:
            continue
        score = cv2.matchTemplate(gray, shape, cv2.TM_CCOEFF_NORMED)
        for y, x in np.argwhere(score >= SURE).tolist():
            hits.append((float(score[y, x]), x, y, w, h))
    found: list[Door] = []
    for _, x, y, w, h in sorted(hits, reverse=True):
        spot = x0 + x + w // 2, y0 + y + h // 2
        if any(abs(spot[0] - d.x) < 30 and abs(spot[1] - d.y) < 30 for d in found):
            continue
        core = page.image[max(0, spot[1] - 9):spot[1] + 9, max(0, spot[0] - 9):spot[0] + 9].astype(int)
        blue = np.percentile(core[..., 0] - core[..., 2], 90) > 20      # 红的最多 3，蓝的至少 38；取平均会被暖色的墙带偏
        found.append(Door('hard' if blue else 'normal', *spot))
    return found


def doors(page: Page, box: Box = SKY) -> list[Door]:
    """画面里所有的门：先读门牌，读不到的再看图标。"""
    words = closeup(page, box, 1.).words
    found = []
    for word in words:
        kind = kind_of(word.text)
        if kind and not (kind == 'event' and word.inside(TASK)):         # 左上角的任务里也会写「随机事件」
            found.append(Door(kind, word.x, max(0, word.y - BELOW)))
    for door in swords(page, box):
        if any(abs(door.x - d.x) < 45 and abs(door.y - d.y) < 45 for d in found):
            continue                        # 读得出字就以字为准：紫色的钩索标记压在图标上会像蓝的
        near = closeup(page, (max(0, door.x - 70), door.y, min(1280, door.x + 70), door.y + 50), 3.).words
        found.append(Door(next(filter(None, (kind_of(w.text) for w in near)), door.kind), door.x, door.y))
    return found


def choose(seen: list[Door], here: int, total: int, loose: bool = False) -> Door | None:
    """挑一扇：第 3、9 间走补给，倒数第二间走首领，其余先打普通、再打困难。loose 是转了一圈都没有时，什么门都行（4/10 房不选店主牌）。"""
    wanted = 'supply' if here in (3, 9) else 'final' if here + 1 == total else ''
    fallback = [d for d in seen if not (here in (4, 10) and d.kind == 'supply')] if loose else []
    pool = [d for d in seen if d.kind == wanted] or [d for d in seen if d.kind in FIGHTS] or fallback
    return min(pool, key=lambda d: (d.kind != 'normal', abs(d.x - 600)), default=None)


def hook(page: Page) -> bool:
    """有能用的钩索：上面写着「F 钩索」。旁边有别的可以按时不算，免得按错。"""
    return closeup(page, (290, 0, 1060, 440), 1.).has('^F?钩索$') and not rows(page)


def rows(page: Page) -> list[tuple[str, int]]:
    """准星右边可以按的几行：(文字, 高度)，从上到下。"""
    found = []
    for word in closeup(page, ROWS, 1.6).all('.'):
        text = re.sub(r'^[|丨F\[\]【】]+', '', word.text)
        if text in ACTIONS:
            found.append((text, word.y))
        elif re.fullmatch('[住在]?[宿估]激励', text):
            found.append(('住宿激励', word.y))
    return found


def has_incentive(page: Page) -> bool:
    """当前房间有没有可领的住宿激励：任务区提示消耗精力换取奖励，或准星旁边已经出现「住宿激励」。"""
    text = ''.join(w.text for w in closeup(page, TASK, 1.5).all('.'))
    return bool(re.search('消耗[精错]力换取奖励', text)) or any(name == '住宿激励' for name, _ in rows(page))


def lit(page: Page, y: int) -> bool:
    """这一行是不是选中的：选中的上下都有亮边。"""
    def edges(y: int) -> bool:
        band = page.image[y - 19:y + 20, 700:800].max(axis=2)
        return bool(min(band[:9].max(axis=0).mean(), band[-9:].max(axis=0).mean()) > 165)
    return any(edges(y + k) for k in (0, 1, 2))         # 识字给的高度常偏上一两个像素
