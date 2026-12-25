"""红藤秘弈 · 出牌：先看眼前这手够不够，不够就把本回合剩下的牌推演几十到几百遍，选赢面最大的一步。

改自 silverpalace-auto v1.0.21（MIT，Copyright (c) 2026 Gloaming02）的 strategy.py 和 rollout.py，
换成自己的牌面写法和计分（score.py），去掉了只给别的角色用的部分。不买也不用印章。
模拟（2026-12-22，红蔷薇，连同新的选购办法）：难度 V 约 96% → 99%，难度 VIII 约 70% → 92%。实机还没验证。
"""
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations

from .fast import FastScorer, encode_card, encode_cards
from .score import DECK, PAIRS, POINTS, RANKS, SUITS, evaluate, grow

SAMPLES = (64, 128, 256)    # 推演次数：差距明显就不再加
DISCARD_SAMPLES = 128       # 配对抽样弃牌评估的样本数
GROWERS = frozenset(('双射之冠', '饱和集'))   # 同一回合内就会变强的卡


def discard_threshold(discards: int, plays: int) -> float:
    """按「剩余弃牌 - 剩余出牌」分档确定弃牌期望提升门槛。"""
    margin = discards - plays
    if margin >= 1:
        return 1.06
    if margin == 0:
        return 1.18
    if margin == -1:
        return 1.28
    return 1.35


def high_first(card):
    return -RANKS.index(card[0]), card[1]


class Move:
    """一种打法：第几张（从 0 数）、打出的牌、计分结果。"""
    __slots__ = 'picks', 'cards', 'result', 'score'

    def __init__(self, picks, cards, result):
        self.picks, self.cards, self.result, self.score = picks, cards, result, result.score


def solve(cards, table):
    """所有打法，分高的在前；同分时张数少的在前。"""
    out = []
    for n in range(1, min(5, len(cards)) + 1):
        for picks in combinations(range(len(cards)), n):
            played = tuple(cards[i] for i in picks)
            out.append(Move(picks, played, evaluate(played, table)))
    return sorted(out, key=lambda m: (-m.score, len(m.picks)))


class Round:
    """本回合的情况：手牌、规则、还差多少分、剩几次出牌和弃牌、已经见过的牌。"""

    def __init__(self, cards, table, need, plays, discards, seen=()):
        self.cards = tuple(cards)
        self.table = replace(table, discards=discards, last_play=plays == 1)
        self.need, self.plays, self.discards = need, plays, discards
        self.names = self.table.names
        gone = Counter(c[:2] for c in (*self.cards, *seen))
        deck_counts = Counter(self.table.deck)
        self.pool = list((deck_counts - gone).elements())

    def groups(self, cards):
        ranks, suits = defaultdict(list), defaultdict(list)
        for c in cards:
            ranks[c[0]].append(c)
            suits[('YR' if c[1] in 'YR' else 'BG') if '同盟' in self.names else c[1]].append(c)
        return ranks, suits


def two_play_finish(moves, now, preferred):
    """只用手里的牌、两次出完就能赢的打法；没有就返回 None。"""
    cache = {}

    def followups(first):
        after = grow(now.table.knowers, first.cards, first.result)
        if after not in cache:
            table = replace(now.table, knowers=after, last_play=True)
            if table == now.table:
                cache[after] = [(m.score, set(m.picks)) for m in moves]
            else:
                cache[after] = sorted(((evaluate(m.cards, table).score, set(m.picks)) for m in moves),
                                      key=lambda pair: -pair[0])
        return cache[after]

    for first in (preferred, *moves):
        for score, picks in followups(first):
            if first.score + score < now.need:
                break
            if picks.isdisjoint(first.picks):
                return first
    return None


def redraw(now, goal, score, samples: int = DISCARD_SAMPLES):
    """挑几张弃掉：用位掩码快速计分做 128 次配对抽样。

    多手时按剩余缺口 now.need 封顶求期望，并按「剩余弃牌 - 剩余出牌」分档门槛决定是否弃牌；
    最后一手时优先比达标率，再比均分。不值得弃就返回空。
    """
    cards = now.cards
    if len(now.pool) < 5:
        return ()
    count = Counter(c[0] for c in cards)
    options = set()

    def keep(yes):
        drop = tuple(sorted((i for i, c in enumerate(cards) if not yes(i, c)),
                            key=lambda i: POINTS[cards[i][0]])[:5])
        if drop:
            options.add(drop)

    keep(lambda i, c: count[c[0]] >= 2 or '加冕' in now.names and c[0] in 'KQ')
    keep(lambda i, c: False)
    for suit in ('YR', 'BG') if '同盟' in now.names else SUITS:
        if sum(c[1] in suit for c in cards) >= 3:
            keep(lambda i, c: c[1] in suit)
    for r in range(9):
        run = RANKS[r:r + 5]
        if len({c[0] for c in cards} & set(run)) >= 4:
            keep(lambda i, c: c[0] in run and c[0] not in [p[0] for p in cards[:i]])
    if now.plays == 1 and now.discards == 1:
        for rank, n in count.items():
            if n == 3:
                keep(lambda i, c: c[0] == rank)
    if not options:
        return ()

    rng = random.Random(''.join(cards) + f'/{now.discards}/{now.plays}/{now.need}')
    pool_codes = [encode_card(c) for c in now.pool]
    card_codes = encode_cards(cards)
    drawn = [tuple(rng.sample(pool_codes, 5)) for _ in range(samples)]
    table = replace(now.table, discards=now.discards - 1)
    scorer = FastScorer(table)
    final_play = now.plays == 1
    cap = now.need

    best_rank, best_mean, best_clears, chosen = (-1.0, -1.0), -1.0, 0, ()
    for drop in sorted(options):
        drop_set = set(drop)
        left_codes = tuple(c for i, c in enumerate(card_codes) if i not in drop_set)
        k = len(drop)
        clears = 0
        total_capped = 0
        for s in drawn:
            v = scorer.best_hand_score(left_codes + s[:k], cap)
            if v >= cap:
                clears += 1
                total_capped += cap
            else:
                total_capped += v
        mean_capped = total_capped / samples
        if final_play:
            rank = (clears / samples, mean_capped)
        else:
            rank = (mean_capped, clears / samples)
        if rank > best_rank:
            best_rank, best_mean, best_clears, chosen = rank, mean_capped, clears, drop

    if not chosen:
        return ()
    if final_play:
        return chosen if best_clears > 0 or best_mean > score else ()
    threshold = discard_threshold(now.discards, now.plays)
    return chosen if best_mean > score * threshold else ()


def pad_dead_cards(move, now, moves, reserved=frozenset()):
    """无弃牌次数且剩 >=2 手时，顺带垫上不计分死牌换牌，不降分、不拆留牌潜力。"""
    if now.discards > 0 or now.plays < 2 or '辐射' in now.names:
        return move
    if len(move.picks) >= 5 or len(move.result.used) >= 5:
        return move
    if move.score >= now.need:
        return move

    picked_set = set(move.picks)
    left_indices = [i for i in range(len(now.cards)) if i not in picked_set and i not in reserved]
    if not left_indices:
        return move

    # 识别需要保留的牌：对子、3张以上同花听牌、加冕的 K/Q
    left_cards = [now.cards[i] for i in left_indices]
    rank_cnt = Counter(c[0] for c in left_cards)
    suit_groups = defaultdict(list)
    for c in left_cards:
        key = ('YR' if c[1] in 'YR' else 'BG') if '同盟' in now.names else c[1]
        suit_groups[key].append(c)
    keep_suits = {k for k, v in suit_groups.items() if len(v) >= 3}

    candidates = []
    for i in left_indices:
        c = now.cards[i]
        if rank_cnt[c[0]] >= 2:
            continue
        if '加冕' in now.names and c[0] in 'KQ':
            continue
        skey = ('YR' if c[1] in 'YR' else 'BG') if '同盟' in now.names else c[1]
        if skey in keep_suits:
            continue
        candidates.append(i)

    if not candidates:
        return move
    # 优先垫点数小的死牌
    candidates.sort(key=lambda i: POINTS[now.cards[i][0]])
    chosen = list(move.picks)
    best_move = move
    for idx in candidates:
        if len(chosen) >= 5:
            break
        trial_picks = tuple(sorted((*chosen, idx)))
        trial_cards = tuple(now.cards[i] for i in trial_picks)
        trial_res = evaluate(trial_cards, now.table)
        # 必须保持相同牌型且不降分（若有弃子/孤行/稳定结构则可能更高）
        if trial_res.name == move.result.name and trial_res.score >= best_move.score:
            chosen = list(trial_picks)
            best_move = Move(trial_picks, trial_cards, trial_res)
    return best_move


def simple(now, moves):
    """不推演时的打法：('play' 或 'discard', 位置, 眼前最好的一手)。"""
    best, plays, discards = moves[0], now.plays, now.discards
    goal = now.need / max(plays, 1)
    if '双射之冠' in now.names:     # 差得不多时优先打对子，让它变强
        pair = next((m for m in moves if m.result.name in PAIRS), None)
        if pair and (pair.score >= now.need or
                     plays > 1 and best.score < now.need and pair.score >= best.score * .86):
            best = pair
    score = best.score
    if score >= now.need:
        return 'play', best.picks, best
    if discards and (plays == 1 or score < goal * .85 or discards >= 3 and score < goal and score < 1000):
        if plays > 1 and best.result.name in ('三二互证', '四家族', '族中秘闻'):
            return 'play', best.picks, best
        if discards == 2 and '穷途之冠' in now.names and plays > 1 and score >= goal * .55:
            return 'play', best.picks, best
        drop = redraw(now, now.need if plays == 1 else goal, score)
        if drop:
            return 'discard', drop, best
    if plays > 1:
        # 同分、同样的计分牌里，挑能多换几张、又不拆手里对子的
        def potential(m):
            left = [c for i, c in enumerate(now.cards) if i not in m.picks]
            pairs = sum(n * (n - 1) // 2 for n in Counter(c[0] for c in left).values())
            high = sum(c[0] in 'KQ' for c in left) if '加冕' in now.names else 0
            return 4 * pairs + 3 * high + len(m.picks)
        best = max((m for m in moves if m.score == score and m.result.name == best.result.name
                    and m.result.used == best.result.used), key=potential)
    if plays == 2 and not discards:
        finish = two_play_finish(moves, now, best)
        if finish:
            return 'play', finish.picks, finish
    if plays >= 2 and not discards:
        best = pad_dead_cards(best, now, moves)
    return 'play', best.picks, best


def proposals(hand, now):
    """推演后面几手时只看有代表性的打法。hand 从大到小排好。"""
    ranks, suits = now.groups(hand)
    yield hand[:1]
    yield hand[:5]
    pairs = []
    for group in ranks.values():
        if len(group) >= 2:
            pairs.append(group)
            yield tuple(group[:2])
            if len(group) > 2:
                yield tuple(group[:5])
    for a, b in combinations(pairs, 2):
        yield tuple(a[:2] + b[:2])
        if len(a) >= 3:
            yield tuple(a[:3] + b[:2])
        if len(b) >= 3:
            yield tuple(a[:2] + b[:3])
    for group in suits.values():
        if len(group) >= 5:
            yield tuple(group[:5])
    high = [v[0] for v in ranks.values()]
    for start in range(len(high) - 4):
        run = high[start:start + 5]
        if RANKS.index(run[0][0]) - RANKS.index(run[-1][0]) <= (8 if '跳跃' in now.names else 4):
            yield tuple(run)


def actions(now, base, moves):
    """值得推演比较的几步，第一个是不推演时的选择。"""
    out, keys = [base], {(base[0], tuple(sorted(base[1])))}
    best = moves[0]

    def add(kind, picks, move):
        key = kind, tuple(sorted(picks))
        if picks and key not in keys:
            keys.add(key)
            out.append((kind, tuple(picks), move))

    def keep(group):
        saved, drop = list(group), []
        for i, c in enumerate(now.cards):
            if c in saved:
                saved.remove(c)
            else:
                drop.append(i)
        add('discard', drop[::-1][:5], best)

    if now.plays > 1:
        add('play', best.picks, best)
        other = next((m for m in moves if m.result.used != best.result.used and m.score >= .75 * best.score), None)
        if other:
            add('play', other.picks, other)
    if now.discards:
        keep(best.result.used)
        ranks, suits = now.groups(now.cards)
        keep([c for v in ranks.values() if len(v) >= 2 for c in v])
        for suit in suits.values():
            if len(suit) >= 3:
                keep(suit)
        keep([])
    for m in with_extras(now, base, moves):
        add('play', m.picks, m)
    return out


def with_extras(now, base, moves):
    """把想弃的牌和对子一起打出去：分数一样，还省一次弃牌。"""
    if now.plays < 2 or now.discards > 1 or '辐射' in now.names:
        return []
    best = moves[0]
    if best.result.name not in PAIRS or len(best.result.used) >= 5:
        return []
    out = []
    if base[0] == 'discard':
        drop = tuple(sorted(base[1]))
        same = next((m for m in moves if m.picks == drop), None)
        if same and same.score == best.score and same.result.name == best.result.name:
            out.append(same)

    def potential(m):
        left = [c for i, c in enumerate(now.cards) if i not in m.picks]
        ranks, suits = now.groups(left)
        run = max(sum(r in ranks for r in RANKS[i:i + 5]) for i in range(9))
        suit = max(map(len, suits.values()), default=0)
        pairs = sum(len(g) - 1 for g in ranks.values())
        return (run >= 4) + (suit >= 4), pairs, max(run, suit), sum(POINTS[c[0]] for c in left)

    sizes = defaultdict(list)
    for m in moves:
        if m.score < best.score:
            break
        if m.result.name == best.result.name and len(m.picks) > len(m.result.used):
            sizes[len(m.picks)].append(m)
    out.extend(max(group, key=potential) for group in sizes.values())
    return out


def search(now, base, options):
    """用同样的发牌推演每一步，赢面明显更大才换掉原来的选择。"""
    pool = now.pool
    if len(pool) < 5 * (now.plays + now.discards - 1):
        return base
    rng = random.Random(f'{"|".join(now.cards)}/{now.need}/{now.discards}/{now.plays}')

    @lru_cache(None)
    def table(last, discards, pairs, fives):
        knowers = tuple(replace(k, mult=k.mult + (8 * pairs if k.name == '双射之冠' else 4 * fives))
                        if k.name in GROWERS else k for k in now.table.knowers)
        return replace(now.table, knowers=knowers, discards=discards, last_play=last)

    def gained(result):
        return result.name in PAIRS, len(result.used) == 5

    @lru_cache(16384)
    def score(combo, last, discards, pairs, fives):
        r = evaluate(combo, table(last, discards, pairs, fives))
        return r.score, r.used, gained(r)

    def without(hand, picked):
        left = list(hand)
        for c in picked:
            left.remove(c)
        return left

    def wins(action, deck):
        kind, picks, move = action
        hand, picked = now.cards, tuple(now.cards[i] for i in picks)
        plays, discards, left = now.plays, now.discards, now.need
        points, boost = move.score, gained(move.result)
        pairs = fives = offset = 0
        while True:
            if kind == 'play':
                left -= points
                plays -= 1
                pairs += boost[0]
                fives += boost[1]
                if left <= 0 or not plays:
                    return left <= 0
            else:
                discards -= 1
            end = offset + len(picked)
            hand = tuple(sorted(without(hand, picked) + deck[offset:end], key=high_first))
            offset = end
            (points, used, boost), combo = max(
                ((score(x, plays == 1, discards, pairs, fives), x) for x in proposals(hand, now)),
                key=lambda item: item[0][0])
            if points >= left:
                return True
            if discards and (plays == 1 or points * plays < left * .85):
                kind = 'discard'
                suit = max(now.groups(hand)[1].values(), key=len)
                hold = suit if len(suit) == 4 and len(used) < 4 else used
                picked = tuple(reversed(without(hand, hold)))[:5]
                if not picked:      # 五张都计分又没有别的牌可弃
                    kind, picked = 'play', combo
            else:
                kind, picked = 'play', combo

    won, n = [0] * len(options), 0
    for limit in SAMPLES:
        while n < limit:
            deck = rng.sample(pool, len(pool))
            for i, a in enumerate(options):
                won[i] += wins(a, deck)
            n += 1
        top = max(range(len(options)), key=won.__getitem__)
        gap = won[top] - won[0]
        if not gap or gap >= .20 * n or gap < .04 * n:
            break
    return options[top] if gap >= .10 * n else base


def keeps_flush_draw(now, base):
    """最后一次弃牌留着四张同花时不推演：推演偏爱对子，会把它拆掉。"""
    if now.discards != 1 or base[0] != 'discard':
        return False
    held = [c for i, c in enumerate(now.cards) if i not in base[1]]
    return any(len(g) >= 4 for g in now.groups(held)[1].values())


def decide(now):
    moves = solve(now.cards, now.table)
    base = simple(now, moves)
    kind, _, best = base
    plays, need = now.plays, now.need
    if (kind == 'play' and best.score >= need or plays == 1 and not now.discards
            or '辐射' in now.names or keeps_flush_draw(now, base)
            or plays == 2 and kind == 'play' and best.score * plays >= need * .85
            or plays > 3
            or plays > 1 and best.score * plays >= need * (.95 if plays == 3 else 1.2)
            or plays == 2 and two_play_finish(moves, now, best)):
        return base
    options = actions(now, base, moves)
    return search(now, base, options) if len(options) > 1 else base


@dataclass(frozen=True)
class Choice:
    discard: bool
    picks: tuple[int, ...]      # 第几张，从 0 数
    name: str                   # 牌型
    score: int                  # 打出去能得多少分


def plan(cards, table, need, plays, discards, seen=()):
    """这一步怎么打。seen 是本回合已经打出或弃掉的牌。"""
    kind, picks, best = decide(Round(cards, table, need, plays, discards, seen))
    return Choice(kind == 'discard', tuple(sorted(picks)), best.result.name, 0 if kind == 'discard' else best.score)
