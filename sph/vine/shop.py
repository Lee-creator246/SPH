"""红藤秘弈 · 桌边服务：买什么、卖什么、要不要换一批。

估算每件商品能让常见手牌平均多得多少分，按“多得的分 ÷ 价格”挑；没有值得买的、线索又多时，
花几条线索换一批。知情者格子满了就看换掉哪一张最划算，卖价是买价的一半（向下取整）。
模拟和胜率见 play.py；提高主要来自选购。
思路参考 silverpalace-auto（MIT，Gloaming02）“看附加效果、钱多时换货、按名字和说明核对”的做法，
说明文字 effects.json 取自它的 ref_desc.json；估分和选购是自己写的。
"""
import difflib
import json
import random
import re
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import permutations
from pathlib import Path

from .play import Round, high_first, proposals
from .score import BASE, DECK, LAGERS, SUIT_CARDS, Knower, evaluate

# 会买的知情者：计分方式都写在 score.py 里。会改手牌张数或出牌次数、有随机效果的一律不买，
# 例如守财奴、特权、幸运之冠、偏爱之冠、强盗、投机者。
KNOWN = frozenset(SUIT_CARDS) | {
    '三位之冠', '承继之冠', '血亲之冠', '节俭', '偶数至上', '同谋', '储君之冠', '安可', '公信之冠', '穷途之冠', '镜中之冠',
    '偶合之冠', '节律之冠', '双射之冠', '饱和集', '首秀', '众者之冠', '流淌之冠', '双子之冠', '默契之冠', '互斥集',
    '孪生之冠', '同乐之冠', '二进之冠', '亲与爱', '顺与从', '加冕', '最后一战', '上流阶层',
    '奇数至上', '奇巧之冠', '弃子之冠', '孤行之冠', '稳定结构', '高等教育', '同盟', '跳跃', '苦修'}

LAGER_FLOOR = .015   # 拉格至少让平均得分提高 1.5% 才买
CARD_FLOOR = .10     # 知情者占一个位置，至少提高 10% 才买
ROLL_FROM = 23       # 线索不少于这么多才换货，换完还够下一回合的利息
ROLLS = 3            # 每次桌边服务最多换几批
MAX_PRICE = 18
# 越打越强的卡：剩下每回合平均还会攒多少（传闻、可信度、倍数），只按一半的回合算
GROWTH = {'双射之冠': (0, 9.6, 0), '饱和集': (0, 2, 0), '节律之冠': (4.5, 0, 0), '孤行之冠': (0, 6, 0),
          '稳定结构': (0, 2, 0), '苦修': (0, 0, .15)}
KEEP = frozenset(('双射之冠', '饱和集', '节律之冠', '孤行之冠', '稳定结构', '苦修'))    # 攒了加成的不卖


def edition(desc):
    """知情者说明末尾的附加效果：(传闻, 可信度, 可信度倍数)。

    录像里的写法：「恐惧：传闻+50」「狡猾：可信度+10」，愉悦是 ×1.5 可信度。OCR 常把恐惧读成恐俱、
    狡猾读成披猾，所以只认冒号后面的固定格式，而且必须在说明的最后。
    """
    text = re.sub(r'\s+', '', desc).replace('传间', '传闻')
    text = re.sub(r'宿命[:：].{0,12}$', '', text)     # 两种都有时，「宿命：无法卖出或摧毁」写在最后
    chips = 50 if re.search(r'[:：]传闻\+50$', text) else 0
    mult = 10 if re.search(r'[:：]可信度\+10$', text) else 0
    times = 1.5 if re.search(r'[:：][xX×]1\.5可信度$', text) else 1.
    return chips, mult, times


@lru_cache(maxsize=1)
def sample_hands():
    """固定的 40 手牌，每手 10 张（比手牌多两张，近似弃牌换来的选择）。"""
    rng = random.Random(20261217)
    return tuple(tuple(rng.sample(DECK, 10)) for _ in range(40))


def strength(table, left=0):
    """常见手牌能打出多少分，算上剩下 left 回合会攒的加成；每三手里有一手当作最后一次出牌。

    开方后再平均，免得被极少数大牌带偏。
    """
    knowers = []
    for k in table.knowers:
        a, b, c = GROWTH.get(k.name, (0, 0, 0))
        n = max(0, left) / 2
        knowers.append(replace(k, chips=k.chips + a * n, mult=k.mult + b * n, trained=k.trained + c * n))
    table = replace(table, knowers=tuple(knowers), discards=2)
    total = 0
    for i, hand in enumerate(sample_hands()):
        now = Round(sorted(hand, key=high_first), table, 1, 1 if i % 3 == 0 else 2, 2)
        total += max(evaluate(p, now.table).score for p in proposals(now.cards, now)) ** .5
    return total / len(sample_hands())


def core(text):
    """说明里只留效果本身：统一全角半角、去空格，改掉常见错字，切掉附加效果和宿命。"""
    text = unicodedata.normalize('NFKC', re.sub(r'\s', '', text or '')).replace('传间', '传闻').replace('*', 'x')
    return re.split('(?:宿命|恐[惧俱]|[狡披][猾]|[愉怵]悦|狂热|镀银):', text)[0]


@lru_cache(maxsize=1)
def descriptions():
    path = Path(__file__).with_name('effects.json')
    return {name: core(text) for name, text in json.loads(path.read_text(encoding='utf-8')).items()}


def distance(a, b):
    """改几个字能从 a 变成 b。"""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def identify(title, desc, names=None):
    """这张卡是谁。名字认错一两个字时看说明：说明要像它，而且明显比其他名字相近的卡更像。认不准返回 None。"""
    names = names or KNOWN | set(LAGERS)
    title = re.sub('[^一-鿿]', '', title)
    title = {'承维之冠': '承继之冠', '李生之冠': '孪生之冠', '烟中拉格': '烟熏拉格'}.get(title, title)
    if len(title) < 2:
        return None
    # 全部卡名里名字相近的都要比，免得把不会买的卡认成会买的
    near = [n for n in {*descriptions(), *names} if distance(title, n) <= (1 if min(len(n), len(title)) < 3 else 2)]
    text, refs = core(desc), descriptions()
    scores = sorted(((difflib.SequenceMatcher(None, refs[n], text, autojunk=False).ratio(), n)
                     for n in near if n in refs), reverse=True) if text else []
    if scores and scores[0][0] >= .92 and (len(scores) < 2 or scores[0][0] - scores[1][0] >= .06):
        found = scores[0][1]
    else:
        found = title       # 说明没读全时，只认一字不差的名字
    return found if found in names else None


@dataclass(frozen=True)
class Deal:
    """一笔买卖。sell 是要先卖掉的格子（从 0 数），不用卖就是 None。"""
    item: tuple
    gain: float
    worth: float
    sell: int | None = None


def refund(knower):
    """能卖多少条线索；不能卖或买价不清楚就返回 None。"""
    if knower.fated or not knower.name or knower.name in KEEP or not 1 <= knower.paid <= MAX_PRICE:
        return None
    return knower.paid // 2


def knower(name, price, desc):
    chips, mult, times = edition(desc)
    if name == '孤行之冠':
        mult += 5       # 说明里写着“当前可信度+5”，买来就有
    return Knower(name, chips, mult, times, paid=price, fated='宿命' in desc or '无法卖出' in desc)


# 说明里的“当前…”由 score.evaluate 自己算，不能再加一遍
COMPUTED = frozenset(('同谋', '节俭', '公信之冠'))
# 会攒加成的卡：从多少开始、每次加多少。读到的数对不上，就是读错了
STEP = {'双射之冠': (0, 8), '饱和集': (0, 4), '节律之冠': (0, 15), '孤行之冠': (5, 4), '稳定结构': (0, 10),
        '苦修': (1, .3)}


def current(desc):
    """说明里的“当前传闻+45”“当前可信度x1.3”：(哪一种, 数值)，没写返回 None。"""
    text = unicodedata.normalize('NFKC', re.sub(r'\s', '', desc)).replace('传间', '传闻')
    found = re.search(r'当前(传闻|可信度)([+xX×*])(\d+(?:\.\d+)?)', text)
    if found:
        value = float(found[3])
        return '倍数' if found[2] != '+' else found[1], int(value) if value == int(value) else value


def held(title, desc, price):
    """按点开的说明还原手里的一名知情者；认不准、攒的加成没读到或对不上，返回 None。"""
    name = identify(title, desc, frozenset(descriptions()) | KNOWN)
    if name is None:
        return None
    chips, mult, times = edition(desc)
    trained, now = 1., current(desc)
    if '当前' in descriptions().get(name, '') and now is None:
        return None
    if now and name not in COMPUTED:
        kind, value = now
        start, step = STEP.get(name, (0, 0))
        if step and (value < start or abs((value - start) / step - round((value - start) / step)) > .01):
            return None
        if kind == '倍数':
            if not 1 <= value <= 9:
                return None
            trained = float(value)
        elif kind == '传闻':
            chips += value
        else:
            mult += value
    # 不在 KNOWN 里的卡我们不会估分，买价留 0，免得被当成没用的卡卖掉
    paid = price * 2 if price and name in KNOWN else 0
    return Knower(name, chips, mult, times, trained, paid, '宿命' in desc or '无法卖出' in desc)


def describe(k):
    """日志里写一名知情者：名字和附加的加成。"""
    extra = [f'传闻+{k.chips}'] * bool(k.chips) + [f'可信度+{k.mult}'] * bool(k.mult)
    extra += [f'可信度x{round(k.times * k.trained, 2)}'] * (k.times * k.trained != 1) + ['宿命'] * k.fated
    return k.name + (f'（{"，".join(extra)}）' if extra else '')


ORDER_FLOOR = .015   # 换顺序至少让平均得分提高 1.5% 才拖


def moves(order):
    """把现在的顺序变成 order 要拖哪几下：[(从第几格, 到第几格), …]，按先后执行。"""
    now, out = list(range(len(order))), []
    while now != list(order):
        # 每次挑一下，让剩下要动的最少
        options = []
        for a in range(len(now)):
            for b in range(len(now)):
                if a != b:
                    after = now[:]
                    after.insert(b, after.pop(a))
                    options.append((len(now) - _kept([order.index(i) for i in after]), abs(a - b), a, b, after))
        *_, a, b, now = min(options)
        out.append((a, b))
    return out


def _kept(row):
    """最长的递增部分有多长，也就是不用动的有几张。"""
    best = []
    for i, x in enumerate(row):
        best.append(1 + max((best[j] for j in range(i) if row[j] < x), default=0))
    return max(best, default=0)


def best_order(table, left=0):
    """知情者从上到下依次计分，先加后乘才划算。返回 (新顺序的下标, 预计提升)，不值得动就返回 None。"""
    n = len(table.knowers)
    if not 2 <= n <= 6:
        return None
    worth = {order: strength(replace(table, knowers=tuple(table.knowers[i] for i in order)), left)
             for order in permutations(range(n))}
    now, top = worth[tuple(range(n))], max(worth.values())
    if top / now - 1 < ORDER_FLOOR:
        return None
    # 差不多好的顺序里，挑拖得最少的
    order = max((o for o in worth if worth[o] >= top * .999), key=_kept)
    return order, worth[order] / now - 1


def deal(items, cash, table, room, left, swap=False):
    """挑最划算的一笔；都不值得就返回 None。room 是知情者空位，读不准时传 None（这时只买拉格）。"""
    if not cash:
        return None
    now, top = strength(table, left), None
    for item in items:
        name, price, x, y, desc = item
        name = identify(name, desc)
        if name is None or not 0 < price <= MAX_PRICE:
            continue
        options = []
        if name in LAGERS:
            hand, chips, mult = LAGERS[name]
            a, b = table.levels.get(hand, BASE[hand])
            options.append((None, price, LAGER_FLOOR, replace(
                table, levels={**table.levels, hand: (a + chips, b + mult)}, upgrades=table.upgrades + 1)))
        elif name not in table.names:
            new = knower(name, price, desc)
            if room:
                options.append((None, price, CARD_FLOOR, replace(table, knowers=(*table.knowers, new))))
            elif room == 0 and swap:
                for i, old in enumerate(table.knowers):
                    back = refund(old)
                    if back is not None:
                        kept = table.knowers[:i] + table.knowers[i + 1:]
                        options.append((i, price - back, CARD_FLOOR, replace(table, knowers=(*kept, new))))
        for sell, cost, floor, after in options:
            if cost > cash:
                continue
            gain = strength(after, left) / now - 1
            worth = gain / max(1, cost) ** .5
            if gain >= floor and (top is None or worth > top.worth):
                top = Deal((name, price, x, y, desc), gain, worth, sell)
    return top


def should_reroll(cash, price, rolls):
    return price is not None and cash is not None and rolls < ROLLS and cash >= max(ROLL_FROM, price)
