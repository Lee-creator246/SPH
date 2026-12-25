"""红藤秘弈 · 位掩码快速计分器：用整数编码和 13 位点数掩码加速 128 样本弃牌评估。

计分规则与 score.evaluate 保持逐项一致。
"""
from __future__ import annotations

from itertools import combinations

from .score import (BASE, EVEN, FACE, FLUSHES, ODD, PAIRS, PER_CARD, POINTS, RANKS, RUNS, STEP, SUIT_CARDS, SUITS,
                    TRIPLES, TWINS, Table)

RANK_IDX = {r: i for i, r in enumerate(RANKS)}
SUIT_IDX = {s: i for i, s in enumerate(SUITS)}
MARK_ID = {'': 0, 'q': 1, 'g': 2}

HAND_NAMES = ('散证', '成对', '双发', '三方', '连环', '同族', '三二互证', '四家族', '族中秘闻')
H_HIGH, H_PAIR, H_TWOPAIR, H_TRIPLE, H_STRAIGHT, H_FLUSH, H_FULLHOUSE, H_FOUR, H_STRAIGHT_FLUSH = range(9)

_IS_PAIR = (False, True, True, True, False, False, True, True, False)
_IS_RUN = (False, False, False, False, True, False, False, False, True)
_IS_FLUSH = (False, False, False, False, False, True, False, False, True)
_IS_TWIN = (False, False, True, False, False, False, True, False, False)
_IS_TRIPLE = (False, False, False, True, False, False, True, True, False)
_ALL_FIVE_SCORE = (False, False, False, False, True, True, True, False, True)

_RANK_PTS = tuple(POINTS[r] for r in RANKS)
_IS_EVEN = tuple(r in EVEN for r in RANKS)
_IS_ODD = tuple(r in ODD for r in RANKS)
_IS_FACE = tuple(r in FACE for r in RANKS)
_IS_KQ = tuple(r in 'KQ' for r in RANKS)

# 13 位点数掩码（bit 0 = '2', ..., bit 12 = 'A'）
_NORMAL_STRAIGHT_MASKS: tuple[int, ...] = tuple(
    [0b11111 << i for i in range(8, -1, -1)] + [(1 << 12) | 0b1111]
)
_NORMAL_STRAIGHT_SET = frozenset(_NORMAL_STRAIGHT_MASKS)

_GAP_STRAIGHT_MASKS: tuple[int, ...] = tuple(
    sorted(
        {
            *_NORMAL_STRAIGHT_MASKS,
            *(
                sum(1 << r for r in comb)
                for comb in combinations(range(13), 5)
                if all(b - a <= 2 for a, b in zip(comb, comb[1:]))
            ),
        },
        reverse=True,
    )
)
_GAP_STRAIGHT_SET = frozenset(_GAP_STRAIGHT_MASKS)

_IDLE_KNOWERS = frozenset(('辐射', '弃子之冠', '孤行之冠', '稳定结构'))


def encode_card(card: str) -> int:
    """将牌面字符串（如 'TY', 'AKq'）编码为紧凑整数：(mark << 6) | (rank << 2) | suit。"""
    return (MARK_ID.get(card[2:], 0) << 6) | (RANK_IDX[card[0]] << 2) | SUIT_IDX[card[1]]


def encode_cards(cards) -> tuple[int, ...]:
    return tuple(encode_card(c) for c in cards)


class FastScorer:
    """针对固定牌桌预编译的整数/位掩码快速计分器。"""

    def __init__(self, table: Table):
        self.table = table
        names = table.names
        self.alliance = '同盟' in names
        self.jump = '跳跃' in names
        self.radiate = '辐射' in names
        self.has_idle_knowers = bool(names & _IDLE_KNOWERS)
        self.straight_set = _GAP_STRAIGHT_SET if self.jump else _NORMAL_STRAIGHT_SET
        self.straight_masks = _GAP_STRAIGHT_MASKS if self.jump else _NORMAL_STRAIGHT_MASKS
        self.base_chips = tuple(table.levels.get(h, BASE[h])[0] for h in HAND_NAMES)
        self.base_mult = tuple(table.levels.get(h, BASE[h])[1] for h in HAND_NAMES)

        # 预编译每张牌的触发效果
        per = tuple(k.name for k in table.knowers if k.name in PER_CARD)
        self.per = per
        self.has_coronation = '加冕' in names
        self.odd_again = '奇数至上' in names
        self.even_again = '偶数至上' in names
        self.face_again = '安可' in names
        self.suit_card_bonus = [0, 0, 0, 0]
        for kname in per:
            if kname in SUIT_CARDS:
                self.suit_card_bonus[SUIT_IDX[SUIT_CARDS[kname]]] += 3

        # 无乘性单卡效果时，预计算 0..191 所有编码牌的 (chips, mult) 增量
        self.card_chips = [0] * 192
        self.card_mult = [0] * 192
        self.card_weight = [0] * 192
        for mark in range(3):
            for r in range(13):
                again = (self.odd_again and _IS_ODD[r]) + (self.even_again and _IS_EVEN[r]) + (self.face_again and _IS_FACE[r])
                turns = 1 + again
                for s in range(4):
                    code = (mark << 6) | (r << 2) | s
                    c_add = _RANK_PTS[r] * turns
                    m_add = 0
                    for eff in per:
                        if eff == '储君之冠':
                            if mark == 0:
                                c_add += 3
                                m_add += 2
                        elif eff == '偶合之冠':
                            if _IS_EVEN[r]:
                                m_add += 4 * turns
                        elif eff == '首秀':
                            if _IS_FACE[r]:
                                m_add += 6 * turns
                        elif eff == '上流阶层':
                            if _IS_FACE[r]:
                                c_add += 30 * turns
                        elif eff == '奇巧之冠':
                            if _IS_ODD[r]:
                                c_add += 31 * turns
                        elif eff in SUIT_CARDS:
                            if SUIT_IDX[SUIT_CARDS[eff]] == s:
                                m_add += 3 * turns
                    if mark == 1:
                        m_add += 4 * turns
                    self.card_chips[code] = c_add
                    self.card_mult[code] = m_add
                    # 用于贪心挑选同花/顺子大牌的启发权重
                    kq_bonus = 200 * turns if (self.has_coronation and _IS_KQ[r]) else 0
                    g_bonus = 200 * turns if mark == 2 else 0
                    self.card_weight[code] = c_add + m_add * 12 + kq_bonus + g_bonus

        # 预编译知情者结算序列
        self.edu_bonus = tuple(
            15 * (1 + (self.base_chips[i] - BASE[h][0]) // STEP[h]) for i, h in enumerate(HAND_NAMES)
        )
        self.knower_ops = []
        n_knowers = len(table.knowers)
        discards = table.discards
        last_play = table.last_play
        pub_mult = 2 * (len(BASE) + table.upgrades)
        for k in table.knowers:
            n = k.name
            factor = k.trained * k.times
            # op_code: 0=none, 1=pair_m, 2=pair_c, 3=twin_c, 4=twin_m, 5=triple_c, 6=triple_m,
            # 7=two_used_m, 8=flush_m, 9=flush_c, 10=flush_x2, 11=run_x3, 12=run_m, 13=run_c,
            # 14=five_used_m, 15=idle_c, 16=idle_m, 17=idle2_m, 18=distinct_c, 19=edu_c
            fixed_c = k.chips
            fixed_m = k.mult
            fixed_x = factor
            op = 0
            arg = 0
            if not n or n in PER_CARD:
                pass
            elif n == '穷途之冠':
                if discards >= 2:
                    fixed_m += 15
            elif n == '节俭':
                fixed_c += 25 * discards
            elif n == '同谋':
                fixed_m += 3 * n_knowers
            elif n in ('双子之冠', '双射之冠'):
                op, arg = 1, 8
            elif n == '孪生之冠':
                op, arg = 2, 50
            elif n == '默契之冠':
                op, arg = 3, 60
            elif n == '镜中之冠':
                op, arg = 4, 10
            elif n == '三位之冠':
                op, arg = 5, 80
            elif n == '众者之冠':
                op, arg = 6, 12
            elif n == '二进之冠':
                op, arg = 7, 15
            elif n == '同乐之冠':
                op, arg = 8, 10
            elif n == '血亲之冠':
                op, arg = 9, 60
            elif n == '亲与爱':
                op = 10
            elif n == '顺与从':
                op = 11
            elif n == '流淌之冠':
                op, arg = 12, 12
            elif n == '承继之冠':
                op, arg = 13, 60
            elif n == '节律之冠':
                op, arg = 13, 15
            elif n == '最后一战':
                if last_play:
                    fixed_x *= 3.0
            elif n == '饱和集':
                op, arg = 14, 4
            elif n == '弃子之冠':
                op, arg = 15, 20
            elif n == '孤行之冠':
                op, arg = 16, 4
            elif n == '稳定结构':
                op, arg = 17, 10
            elif n == '互斥集':
                op, arg = 18, 60
            elif n == '公信之冠':
                fixed_m += pub_mult
            elif n == '高等教育':
                op = 19
            if op or fixed_c or fixed_m or fixed_x != 1.0:
                self.knower_ops.append((op, arg, fixed_c, fixed_m, fixed_x))
        self.knower_ops = tuple(self.knower_ops)

    def score_codes(self, codes: tuple[int, ...]) -> int:
        """对 1..5 张编码牌快速计分，结果与 score.evaluate 完全一致。"""
        n_cards = len(codes)
        # 统计点数出现次数和位掩码
        rc = [0] * 13
        rank_mask = 0
        suit_mask = 0
        max_cnt = 0
        second_cnt = 0
        distinct = 0
        for code in codes:
            r = (code >> 2) & 15
            s = code & 3
            prev = rc[r]
            if prev == 0:
                distinct += 1
                rank_mask |= 1 << r
            nv = prev + 1
            rc[r] = nv
            suit_mask |= 1 << s
        for r_cnt in rc:
            if r_cnt > max_cnt:
                second_cnt = max_cnt
                max_cnt = r_cnt
            elif r_cnt > second_cnt:
                second_cnt = r_cnt

        # 判牌型
        if max_cnt >= 4:
            htype = H_FOUR
        elif max_cnt == 3 and second_cnt == 2:
            htype = H_FULLHOUSE
        elif n_cards == 5:
            if self.alliance:
                # Y=0, R=2 -> 0b0101=5; B=1, G=3 -> 0b1010=10
                flush = (suit_mask & ~5) == 0 or (suit_mask & ~10) == 0
            else:
                flush = (suit_mask & (suit_mask - 1)) == 0
            run = distinct == 5 and (rank_mask in self.straight_set)
            if flush and run:
                htype = H_STRAIGHT_FLUSH
            elif flush:
                htype = H_FLUSH
            elif run:
                htype = H_STRAIGHT
            elif max_cnt == 3:
                htype = H_TRIPLE
            elif max_cnt == 2 and second_cnt == 2:
                htype = H_TWOPAIR
            elif max_cnt == 2:
                htype = H_PAIR
            else:
                htype = H_HIGH
        elif max_cnt == 3:
            htype = H_TRIPLE
        elif max_cnt == 2 and second_cnt == 2:
            htype = H_TWOPAIR
        elif max_cnt == 2:
            htype = H_PAIR
        else:
            htype = H_HIGH

        chips = self.base_chips[htype]
        mult = float(self.base_mult[htype])

        # 确定参与计分的牌
        if self.radiate or _ALL_FIVE_SCORE[htype]:
            used = codes
        elif htype == H_HIGH:
            best_c = codes[0]
            best_r = (best_c >> 2) & 15
            for code in codes[1:]:
                r = (code >> 2) & 15
                if r > best_r:
                    best_r = r
                    best_c = code
            used = (best_c,)
        else:
            used = tuple(code for code in codes if rc[(code >> 2) & 15] > 1)

        n_used = len(used)
        # 检查是否有乘性单卡效果（加冕或献身印记 g）
        need_exact_card_loop = self.has_coronation
        if not need_exact_card_loop:
            for code in used:
                if (code >> 6) == 2:
                    need_exact_card_loop = True
                    break

        if not need_exact_card_loop:
            cc = self.card_chips
            cm = self.card_mult
            for code in used:
                chips += cc[code]
                mult += cm[code]
        else:
            per = self.per
            for code in used:
                r = (code >> 2) & 15
                s = code & 3
                mark = code >> 6
                again = (self.odd_again and _IS_ODD[r]) + (self.even_again and _IS_EVEN[r]) + (self.face_again and _IS_FACE[r])
                for turn in range(1 + again):
                    chips += _RANK_PTS[r]
                    for eff in per:
                        if eff == '储君之冠':
                            if mark == 0 and turn == 0:
                                chips += 3
                                mult += 2
                        elif eff == '偶合之冠':
                            if _IS_EVEN[r]:
                                mult += 4
                        elif eff == '首秀':
                            if _IS_FACE[r]:
                                mult += 6
                        elif eff == '上流阶层':
                            if _IS_FACE[r]:
                                chips += 30
                        elif eff == '奇巧之冠':
                            if _IS_ODD[r]:
                                chips += 31
                        elif eff == '加冕':
                            if _IS_KQ[r]:
                                mult *= 2
                        else:
                            if SUIT_IDX[SUIT_CARDS[eff]] == s:
                                mult += 3
                    if mark == 1:
                        mult += 4
                    elif mark == 2:
                        mult *= 2

        idle = n_cards - n_used
        is_pair = _IS_PAIR[htype] or (_IS_FLUSH[htype] and distinct < n_cards)
        is_run = _IS_RUN[htype]
        is_flush = _IS_FLUSH[htype]
        is_twin = _IS_TWIN[htype]
        is_triple = _IS_TRIPLE[htype]
        used_distinct = None

        for op, arg, fc, fm, fx in self.knower_ops:
            if op == 1:
                if is_pair:
                    mult += arg
            elif op == 2:
                if is_pair:
                    chips += arg
            elif op == 3:
                if is_twin:
                    chips += arg
            elif op == 4:
                if is_twin:
                    mult += arg
            elif op == 5:
                if is_triple:
                    chips += arg
            elif op == 6:
                if is_triple:
                    mult += arg
            elif op == 7:
                if n_used == 2:
                    mult += arg
            elif op == 8:
                if is_flush:
                    mult += arg
            elif op == 9:
                if is_flush:
                    chips += arg
            elif op == 10:
                if is_flush:
                    mult *= 2
            elif op == 11:
                if is_run:
                    mult *= 3
            elif op == 12:
                if is_run:
                    mult += arg
            elif op == 13:
                if is_run:
                    chips += arg
            elif op == 14:
                if n_used == 5:
                    mult += arg
            elif op == 15:
                chips += arg * idle
            elif op == 16:
                mult += arg * idle
            elif op == 17:
                if idle == 2:
                    mult += arg
            elif op == 18:
                if n_used >= 2:
                    if used_distinct is None:
                        u_mask = 0
                        u_cnt = 0
                        for code in used:
                            bit = 1 << ((code >> 2) & 15)
                            if not (u_mask & bit):
                                u_mask |= bit
                                u_cnt += 1
                        used_distinct = (u_cnt == n_used)
                    if used_distinct:
                        chips += arg
            elif op == 19:
                chips += self.edu_bonus[htype]
            chips += fc
            if fm:
                mult += fm
            if fx != 1.0:
                mult *= fx

        return int(chips * mult + 1e-9)

    def best_hand_score(self, hand_codes: tuple[int, ...], cap: int) -> int:
        """用位掩码快速求一手牌（通常 8 张）能打出的最高分，达到 cap 立即早停。"""
        cw = self.card_weight
        by_rank: list[list[int]] = [[] for _ in range(13)]
        rank_mask = 0
        if self.alliance:
            by_suit: list[list[int]] = [[], []]
            suit_rmask = [0, 0]
            for code in hand_codes:
                r = (code >> 2) & 15
                s = 0 if (code & 3) in (0, 2) else 1
                by_rank[r].append(code)
                rank_mask |= 1 << r
                by_suit[s].append(code)
                suit_rmask[s] |= 1 << r
        else:
            by_suit = [[], [], [], []]
            suit_rmask = [0, 0, 0, 0]
            for code in hand_codes:
                r = (code >> 2) & 15
                s = code & 3
                by_rank[r].append(code)
                rank_mask |= 1 << r
                by_suit[s].append(code)
                suit_rmask[s] |= 1 << r

        # 每点数内按单卡权重降序
        best_of_rank: list[int] = [-1] * 13
        quads = []
        trips = []
        pairs = []
        for r in range(12, -1, -1):
            grp = by_rank[r]
            if not grp:
                continue
            if len(grp) > 1:
                grp.sort(key=cw.__getitem__, reverse=True)
            best_of_rank[r] = grp[0]
            n = len(grp)
            if n >= 4:
                quads.append(grp[:4])
            if n >= 3:
                trips.append(grp[:3])
            if n >= 2:
                pairs.append(grp[:2])

        top = 0
        score = self.score_codes

        def try_combo(combo: tuple[int, ...]) -> bool:
            nonlocal top
            s = score(combo)
            if s > top:
                top = s
                if top >= cap:
                    return True
            return False

        # 1. 同花顺 & 同花
        for s_idx, grp in enumerate(by_suit):
            if len(grp) >= 5:
                sm = suit_rmask[s_idx]
                # 检查同花顺
                if sm.bit_count() >= 5:
                    for mask in self.straight_masks:
                        if (sm & mask) == mask:
                            sf = []
                            for r in range(12, -1, -1):
                                if mask & (1 << r):
                                    # 取该花色中该点数权重最高的牌
                                    best_c = max((c for c in grp if ((c >> 2) & 15) == r), key=cw.__getitem__)
                                    sf.append(best_c)
                            if try_combo(tuple(sf)):
                                return cap
                            break
                # 同花取权重最高的 5 张
                grp.sort(key=cw.__getitem__, reverse=True)
                if try_combo(tuple(grp[:5])):
                    return cap

        # 2. 四条
        for q in quads:
            if try_combo(tuple(q)):
                return cap

        # 3. 葫芦（三二互证）
        if trips and len(pairs) >= 2:
            for t in trips:
                tr = (t[0] >> 2) & 15
                for p in pairs:
                    if ((p[0] >> 2) & 15) != tr:
                        if try_combo(tuple(t + p)):
                            return cap
                        break

        # 4. 顺子
        if rank_mask.bit_count() >= 5:
            checked = 0
            for mask in self.straight_masks:
                if (rank_mask & mask) == mask:
                    st = tuple(best_of_rank[r] for r in range(12, -1, -1) if mask & (1 << r))
                    if try_combo(st):
                        return cap
                    checked += 1
                    if checked >= 3:
                        break

        # 5. 三条、两对、一对、散证
        for t in trips:
            if try_combo(tuple(t)):
                return cap
        if len(pairs) >= 2:
            for i in range(min(len(pairs), 3)):
                for j in range(i + 1, min(len(pairs), 4)):
                    if try_combo(tuple(pairs[i] + pairs[j])):
                        return cap
        for p in pairs[:3]:
            if try_combo(tuple(p)):
                return cap

        sorted_all = sorted(hand_codes, key=cw.__getitem__, reverse=True)
        if try_combo((sorted_all[0],)):
            return cap

        # 6. 若持有依赖不计分牌/辐射的知情者，补试凑满 5 张或恰好 2 张废牌的组合
        if self.has_idle_knowers and len(sorted_all) >= 5:
            if try_combo(tuple(sorted_all[:5])):
                return cap
            # 对子 + 2 张废牌 / 三条 + 2 张废牌（照顾稳定结构与弃子/孤行之冠）
            for base in (pairs[:1] + trips[:1]):
                rest = [c for c in sorted_all if c not in base]
                for pad_n in (2, 5 - len(base)):
                    if 0 < pad_n <= len(rest) and len(base) + pad_n <= 5:
                        if try_combo(tuple(base + rest[:pad_n])):
                            return cap

        return top
