"""红藤秘弈 · 计分：一手牌打出去能得多少分。

每名知情者的附加效果（恐惧、狡猾、愉悦）在它自己那一格结算，从上到下依次算；越打越强的卡把已攒的加成记在自己身上。
2026-12-18 实机第 9 回合的三手对子（2000、1700、1720 分）和 silverpalace-auto 作者录到的 10 手都对得上。

规则整理自游戏内说明，写法参考 silverpalace-auto（MIT，Gloaming02）的 advise.py。
牌用“点数+花色”两个字表示：花色 Y 月、B 雪、R 蔷薇、G 羽毛；盖过印记的牌后面多一个字母：q 重啸（+4 可信度），
g 献身（x2 可信度）。
"""
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import cached_property

RANKS = '23456789TJQKA'
SUITS = 'YBRG'
DECK = tuple(rank + suit for rank in RANKS for suit in SUITS)
DECK_NO_FACE = tuple(rank + suit for rank in '23456789TA' for suit in SUITS)
DECK_MOON_FEATHER = tuple(rank + suit for _ in range(2) for rank in RANKS for suit in 'YG')
VALUES = {rank: number for number, rank in enumerate(RANKS, 2)}
POINTS = {rank: 11 if rank == 'A' else min(number, 10) for rank, number in VALUES.items()}
# 每种牌型一级时的传闻、可信度（游戏里的牌型表）
BASE = {'散证': (10, 1), '成对': (30, 2), '双发': (40, 2), '三方': (40, 3), '连环': (40, 4), '同族': (50, 6),
        '三二互证': (60, 6), '四家族': (80, 8), '族中秘闻': (100, 10)}

PAIRS = frozenset(('成对', '双发', '三方', '三二互证', '四家族'))
RUNS = frozenset(('连环', '族中秘闻'))
FLUSHES = frozenset(('同族', '族中秘闻'))
TWINS = frozenset(('双发', '三二互证'))
TRIPLES = frozenset(('三方', '三二互证', '四家族'))
SUIT_CARDS = {'金月之冠': 'Y', '霜雪之冠': 'B', '血蔷之冠': 'R', '长风之冠': 'G'}
PER_CARD = frozenset(('储君之冠', '偶合之冠', '首秀', '上流阶层', '加冕', '奇巧之冠', *SUIT_CARDS))
FACE_KNOWERS = frozenset(('首秀', '上流阶层', '加冕', '安可'))
EVEN, ODD, FACE = '2468T', '3579A', 'JQK'
# 拉格：提升哪种牌型，加多少传闻、多少可信度（游戏内说明，2026-12-17 录像）
LAGERS = {'完美拉格': ('族中秘闻', 40, 5), '四彩拉格': ('四家族', 40, 4), '烟熏拉格': ('三二互证', 25, 3),
          '同心拉格': ('同族', 15, 3), '五月拉格': ('连环', 30, 3), '三花拉格': ('三方', 20, 2),
          '双料拉格': ('双发', 20, 2), '琥珀拉格': ('成对', 15, 2), '孤独拉格': ('散证', 10, 2)}
STEP = {hand: chips for hand, chips, _ in LAGERS.values()}


@dataclass(frozen=True)
class DeckProfile:
    """对手专属牌堆模型。"""
    key: str
    rival_id: int | None
    deck: tuple[str, ...]
    avoid_knowers: frozenset[str] = frozenset()
    pair_freq_mult: float = 1.0
    flush_freq_mult: float = 1.0


DECK_PROFILES: dict[str, DeckProfile] = {
    'standard': DeckProfile('standard', None, DECK),
    'lauren': DeckProfile('lauren', 3, DECK_NO_FACE, FACE_KNOWERS, pair_freq_mult=1.15),
    'kurati': DeckProfile('kurati', 6, DECK_MOON_FEATHER, frozenset(('霜雪之冠', '血蔷之冠', '同盟')),
                          flush_freq_mult=1.40),
}


def deck_profile(rival_id: int | None = None, text: str = '') -> DeckProfile:
    """按对手编号或关卡说明识别专属牌堆；无法确认时回退标准 52 张牌堆。"""
    if rival_id == 3 or any(token in text for token in ('劳伦', '没有人物传闻', '无人物传闻', '不含人物')):
        return DECK_PROFILES['lauren']
    if rival_id == 6 or '库拉蒂' in text or ('月牙' in text and '羽毛' in text and '26' in text):
        return DECK_PROFILES['kurati']
    return DECK_PROFILES['standard']


SCORED_KNOWERS = frozenset(PER_CARD) | frozenset((
    '穷途之冠', '节俭', '同谋', '双子之冠', '双射之冠', '孪生之冠', '默契之冠', '镜中之冠',
    '三位之冠', '众者之冠', '二进之冠', '同乐之冠', '血亲之冠', '亲与爱', '顺与从', '流淌之冠',
    '承继之冠', '节律之冠', '最后一战', '饱和集', '弃子之冠', '孤行之冠', '稳定结构', '互斥集',
    '公信之冠', '高等教育', '同盟', '跳跃', '辐射', '奇数至上', '偶数至上', '安可', '苦修',
))


@dataclass(frozen=True)
class Knower:
    """一名知情者。chips、mult、times 是附加效果加上已经攒下的加成。"""
    name: str = ''          # 认不出是谁时留空：不算效果，只占一格（「同谋」要数人头）
    chips: int = 0
    mult: int = 0
    times: float = 1.
    trained: float = 1.     # 苦修自己攒的倍数
    paid: int = 0
    fated: bool = False     # 宿命：不能卖


@dataclass(frozen=True)
class Table:
    """算分要知道的牌局情况。"""
    knowers: tuple = ()
    levels: dict = field(default_factory=dict)
    upgrades: int = 0
    discards: int = 0
    last_play: bool = False
    deck_key: str = 'standard'

    @cached_property
    def names(self):
        return frozenset(k.name for k in self.knowers)

    @cached_property
    def profile(self) -> DeckProfile:
        return DECK_PROFILES.get(self.deck_key, DECK_PROFILES['standard'])

    @cached_property
    def deck(self) -> tuple[str, ...]:
        return self.profile.deck


@dataclass(frozen=True)
class Result:
    name: str
    used: tuple     # 计分的牌
    score: int


def classify(cards, names=frozenset()):
    count = Counter(c[0] for c in cards)
    top = sorted(count.values(), reverse=True)
    if top[0] >= 4:
        return '四家族', count
    if top == [3, 2]:
        return '三二互证', count
    if len(cards) == 5:
        suits = {c[1] for c in cards}
        flush = len(suits) == 1 or '同盟' in names and (suits <= set('YR') or suits <= set('BG'))
        run = False
        if len(count) == 5:
            v = sorted(VALUES[c[0]] for c in cards)
            run = v[4] - v[0] == 4 or v == [2, 3, 4, 5, 14]
            if not run and '跳跃' in names:
                run = all(b - a <= 2 for a, b in zip(v, v[1:]))
        if flush or run:
            return ('族中秘闻' if flush and run else '同族' if flush else '连环'), count
    if top[0] == 3:
        return '三方', count
    if top[:2] == [2, 2]:
        return '双发', count
    return ('成对' if top[0] == 2 else '散证'), count


def evaluate(cards, table):
    """cards 按画面从左到右；知情者按画面从上到下。"""
    names = table.names
    name, count = classify(cards, names)
    chips, mult = table.levels.get(name, BASE[name])
    if '辐射' in names or name in ('三二互证', '同族', '连环', '族中秘闻'):
        used = tuple(cards)
    elif name == '散证':
        used = (max(cards, key=lambda c: VALUES[c[0]]),)
    else:
        used = tuple(c for c in cards if count[c[0]] > 1)
    per = [k.name for k in table.knowers if k.name in PER_CARD]
    for c in used:
        rank, suit, mark = c[0], c[1], c[2:]
        again = (('奇数至上' in names and rank in ODD) + ('偶数至上' in names and rank in EVEN)
                 + ('安可' in names and rank in FACE))
        for turn in range(1 + again):
            chips += POINTS[rank]
            for effect in per:
                if effect == '储君之冠':
                    # 按“未强化的牌”计数，额外触发不重复算（上游 v0.2.4 修正）
                    if not mark and not turn:
                        chips += 3
                        mult += 2
                elif effect == '偶合之冠':
                    mult += 4 * (rank in EVEN)
                elif effect == '首秀':
                    mult += 6 * (rank in FACE)
                elif effect == '上流阶层':
                    chips += 30 * (rank in FACE)
                elif effect == '奇巧之冠':
                    chips += 31 * (rank in ODD)
                elif effect == '加冕':
                    mult *= 2 if rank in 'KQ' else 1
                else:
                    mult += 3 * (SUIT_CARDS[effect] == suit)
            if mark == 'q':
                mult += 4
            elif mark == 'g':
                mult *= 2
    idle = len(cards) - len(used)
    pair = name in PAIRS or name in FLUSHES and len(count) < len(cards)
    for k in table.knowers:
        n = k.name
        if not n or n in PER_CARD:
            pass
        elif n == '穷途之冠':
            mult += 15 * (table.discards >= 2)
        elif n == '节俭':
            chips += 25 * table.discards
        elif n == '同谋':
            mult += 3 * len(table.knowers)
        elif n in ('双子之冠', '双射之冠'):
            mult += 8 * pair
        elif n == '孪生之冠':
            chips += 50 * pair
        elif n == '默契之冠':
            chips += 60 * (name in TWINS)
        elif n == '镜中之冠':
            mult += 10 * (name in TWINS)
        elif n == '三位之冠':
            chips += 80 * (name in TRIPLES)
        elif n == '众者之冠':
            mult += 12 * (name in TRIPLES)
        elif n == '二进之冠':
            mult += 15 * (len(used) == 2)
        elif n == '同乐之冠':
            mult += 10 * (name in FLUSHES)
        elif n == '血亲之冠':
            chips += 60 * (name in FLUSHES)
        elif n == '亲与爱':
            mult *= 2 if name in FLUSHES else 1
        elif n == '顺与从':
            mult *= 3 if name in RUNS else 1
        elif n == '流淌之冠':
            mult += 12 * (name in RUNS)
        elif n == '承继之冠':
            chips += 60 * (name in RUNS)
        elif n == '节律之冠':
            chips += 15 * (name in RUNS)
        elif n == '最后一战':
            mult *= 3 if table.last_play else 1
        elif n == '饱和集':
            mult += 4 * (len(used) == 5)
        elif n == '弃子之冠':
            chips += 20 * idle
        elif n == '孤行之冠':
            mult += 4 * idle
        elif n == '稳定结构':
            mult += 10 * (idle == 2)
        elif n == '互斥集':
            chips += 60 * (len(used) >= 2 and len({c[0] for c in used}) == len(used))
        elif n == '公信之冠':
            mult += 2 * (len(BASE) + table.upgrades)
        elif n == '高等教育':
            level = (table.levels.get(name, BASE[name])[0] - BASE[name][0]) // STEP[name]
            chips += 15 * (1 + level)
        chips += k.chips
        mult = (mult + k.mult) * k.trained * k.times
    return Result(name, used, int(chips * mult + 1e-9))


def grow(knowers, cards, result):
    """打出一手之后，把会攒的加成记到那名知情者身上。弃牌不算。"""
    five, idle = len(result.used) == 5, len(cards) - len(result.used)
    pair = result.name in PAIRS or result.name in FLUSHES and len({c[0] for c in cards}) < len(cards)
    out = []
    for k in knowers:
        if k.name == '双射之冠' and pair:
            k = replace(k, mult=k.mult + 8)
        elif k.name == '饱和集' and five:
            k = replace(k, mult=k.mult + 4)
        elif k.name == '节律之冠' and result.name in RUNS:
            k = replace(k, chips=k.chips + 15)
        elif k.name == '孤行之冠' and idle:
            k = replace(k, mult=k.mult + 4 * idle)
        elif k.name == '稳定结构' and idle == 2:
            k = replace(k, mult=k.mult + 10)
        out.append(k)
    return tuple(out)


def rest(knowers, discards):
    """回合结束时攒的加成：苦修在剩余弃牌不少于 3 次时 +0.3 倍。"""
    return tuple(replace(k, trained=k.trained + .3) if k.name == '苦修' and discards >= 3 else k for k in knowers)


@dataclass(frozen=True)
class Reconciliation:
    """出牌后分数对账结果。"""
    matched: bool
    predicted: int
    actual: int
    table: Table
    note: str = ''
    calibrated_index: int | None = None


_CLEAN_TIMES = (1.2, 1.25, 1.3, 1.4, 1.5, 1.6, 1.75, 1.8, 2.0, 2.25, 2.5, 3.0, 3.5, 4.0)


def _with_knower(table: Table, index: int, updated: Knower) -> Table:
    knowers = list(table.knowers)
    knowers[index] = updated
    return replace(table, knowers=tuple(knowers))


def reconcile_play(cards, table: Table, actual_delta: int) -> Reconciliation:
    """用实测单手得分增量反推并校准未知知情者的加成或遗漏的附加效果；推不出来时不改模型。"""
    pred = evaluate(cards, table).score
    if actual_delta <= 0 or actual_delta == pred:
        return Reconciliation(actual_delta == pred, pred, actual_delta, table)

    unknown_idx = [i for i, k in enumerate(table.knowers) if not k.name or k.name not in SCORED_KNOWERS]
    if len(unknown_idx) == 1:
        idx = unknown_idx[0]
        target = table.knowers[idx]
        # 1) 尝试反推整数可信度加成（+mult）
        # 粗估当前 chips：用 pred / mult_approx 或直接用增量反算
        base_plus_1m = evaluate(cards, _with_knower(table, idx, replace(target, mult=target.mult + 1))).score
        step_m = base_plus_1m - pred
        if step_m > 0:
            diff = actual_delta - pred
            est_m = round(diff / step_m)
            for dm in (est_m, est_m - 1, est_m + 1):
                if 0 < dm <= 200:
                    cand = _with_knower(table, idx, replace(target, mult=target.mult + dm))
                    if evaluate(cards, cand).score == actual_delta:
                        label = target.name or f'第{idx + 1}格未知知情者'
                        return Reconciliation(True, pred, actual_delta, cand,
                                              f'按实测分差校准「{label}」：可信度+{dm}', idx)
        # 2) 尝试反推整数传闻加成（+chips）
        base_plus_1c = evaluate(cards, _with_knower(table, idx, replace(target, chips=target.chips + 1))).score
        step_c = base_plus_1c - pred
        if step_c > 0:
            diff = actual_delta - pred
            est_c = round(diff / step_c)
            for dc in (est_c, est_c - 1, est_c + 1):
                if 0 < dc <= 500:
                    cand = _with_knower(table, idx, replace(target, chips=target.chips + dc))
                    if evaluate(cards, cand).score == actual_delta:
                        label = target.name or f'第{idx + 1}格未知知情者'
                        return Reconciliation(True, pred, actual_delta, cand,
                                              f'按实测分差校准「{label}」：传闻+{dc}', idx)
        # 3) 尝试反推倍率加成（*times）
        if pred > 0 and actual_delta > pred:
            ratio = actual_delta / pred
            candidates = [t for t in _CLEAN_TIMES if abs(t - target.times * ratio) <= 0.08]
            rounded_ratio = round(target.times * ratio, 2)
            if 1.05 <= rounded_ratio <= 5.0 and rounded_ratio not in candidates:
                candidates.append(rounded_ratio)
            for times in candidates:
                if times <= target.times:
                    continue
                cand = _with_knower(table, idx, replace(target, times=times))
                if abs(evaluate(cards, cand).score - actual_delta) <= 1:
                    label = target.name or f'第{idx + 1}格未知知情者'
                    return Reconciliation(True, pred, actual_delta, cand,
                                          f'按实测分差校准「{label}」：可信度x{times:g}', idx)

    # 4) 若所有知情者均已知，检查是否恰好漏读了某一张的标准附加效果（恐惧+50 / 狡猾+10 / 愉悦x1.5）
    if not unknown_idx and table.knowers:
        matches = []
        for idx, k in enumerate(table.knowers):
            if k.chips == 0 and k.mult == 0 and k.times == 1.0:
                for label, updated in (
                    ('传闻+50', replace(k, chips=50)),
                    ('可信度+10', replace(k, mult=10)),
                    ('可信度x1.5', replace(k, times=1.5)),
                ):
                    cand = _with_knower(table, idx, updated)
                    if abs(evaluate(cards, cand).score - actual_delta) <= 1:
                        matches.append((idx, label, cand))
        if len(matches) == 1:
            idx, label, cand = matches[0]
            return Reconciliation(True, pred, actual_delta, cand,
                                  f'按实测分差补全「{table.knowers[idx].name}」附加效果：{label}', idx)

    return Reconciliation(False, pred, actual_delta, table,
                          f'预计涨分 {pred}，实际 {actual_delta}，未找到唯一校准项')
