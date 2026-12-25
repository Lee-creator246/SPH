"""红藤秘弈难度 V+ 策略升级单元测试。"""
from __future__ import annotations

import random
import time
import unittest
from collections import Counter
from dataclasses import replace
from unittest import mock

import cv2
import numpy as np

from sph import pages
from sph.reading import Page, Word
from sph.steps import vine as vine_step
from sph.vine import fast, hand, play, score, shop, table


def _word(text: str, x: int, y: int, w: int = 40, h: int = 20) -> Word:
    return Word(text, (x - w // 2, y - h // 2, x + w // 2, y + h // 2))


class DeckModelTests(unittest.TestCase):
    def test_lauren_40_card_no_face_deck_and_knower_filter(self):
        prof = score.deck_profile(rival_id=3)
        self.assertEqual(prof.key, 'lauren')
        self.assertEqual(len(prof.deck), 40)
        self.assertFalse(any(c[0] in 'JQK' for c in prof.deck))
        self.assertEqual(score.deck_profile(text='对手：03 劳伦（没有人物传闻）').key, 'lauren')

        tbl = score.Table(deck_key='lauren')
        face_offers = [
            table.Offer('首秀', 4, 585, 320, '计分时，人物传闻+6可信度'),
            table.Offer('上流阶层', 4, 585, 320, '计分时，人物传闻+30传闻'),
            table.Offer('加冕', 6, 585, 320, '计分时，K与Qx2可信度'),
            table.Offer('安可', 6, 585, 320, '计分时，人物传闻将额外触发1次'),
        ]
        self.assertIsNone(shop.deal(face_offers, 30, tbl, room=5, left=8))
        # 对子频率在 40 张牌堆下放大 1.15 倍
        self.assertGreater(shop.effective_hand_freq('成对', tbl), shop.effective_hand_freq('成对', score.Table()))

    def test_kurati_moon_feather_deck_and_multiset_pool(self):
        prof = score.deck_profile(rival_id=6)
        self.assertEqual(prof.key, 'kurati')
        self.assertEqual(len(prof.deck), 52)
        suit_counts = Counter(c[1] for c in prof.deck)
        self.assertEqual(suit_counts, {'Y': 26, 'G': 26})
        self.assertEqual(score.deck_profile(text='06 库拉蒂').key, 'kurati')

        tbl = score.Table(deck_key='kurati')
        # 牌堆中每张月/羽牌有 2 张，见过 1 张 'AY' 后牌池中仍应剩 1 张 'AY'
        now = play.Round(('AY', '2Y', '3Y', '4G', '5G', '6Y', '7G', '8Y'), tbl, 200, 3, 2, seen=('AY',))
        self.assertEqual(now.pool.count('AY'), 0)  # 手牌 1 张 + seen 1 张 = 2 张用完
        self.assertEqual(now.pool.count('2Y'), 1)  # 手牌 1 张，牌池还剩 1 张
        self.assertEqual(now.pool.count('KG'), 2)  # 未见过，牌池还剩 2 张
        self.assertEqual(len(now.pool), 52 - 9)

        # 不应购买雪花/蔷薇/同盟知情者
        bad_offers = [
            table.Offer('霜雪之冠', 4, 585, 320, '雪花花色传闻计分时+3可信度'),
            table.Offer('血蔷之冠', 4, 585, 320, '蔷薇花色传闻计分时+3可信度'),
            table.Offer('同盟', 5, 585, 320, '月牙和蔷薇视为同一花色，雪花和羽毛视为同一花色。'),
        ]
        self.assertIsNone(shop.deal(bad_offers, 30, tbl, room=5, left=8))
        # 同花频率在双花色牌堆下更高
        self.assertGreater(shop.effective_hand_freq('同族', tbl), shop.effective_hand_freq('同族', score.Table()))


class ReconciliationTests(unittest.TestCase):
    def test_calibrates_unknown_knower_mult_chips_and_times(self):
        cards = ('8Y', '8B')  # 成对：base (30, 2) + 16 chips = 46 chips, 2 mult -> 92
        base_tbl = score.Table(knowers=(score.Knower('神秘知情者'),))

        # 未知知情者实际提供 +12 可信度 -> 46 * (2 + 12) = 644
        rec_m = score.reconcile_play(cards, base_tbl, 644)
        self.assertTrue(rec_m.matched)
        self.assertEqual(rec_m.calibrated_index, 0)
        self.assertEqual(rec_m.table.knowers[0].mult, 12)
        self.assertEqual(score.evaluate(cards, rec_m.table).score, 644)

        # 未知知情者实际提供 +75 传闻 -> (46 + 75) * 2 = 242
        rec_c = score.reconcile_play(cards, base_tbl, 242)
        self.assertTrue(rec_c.matched)
        self.assertEqual(rec_c.calibrated_index, 0)
        self.assertEqual(rec_c.table.knowers[0].chips, 75)
        self.assertEqual(score.evaluate(cards, rec_c.table).score, 242)

        # 未知知情者实际提供 x1.25 倍率（且在已知加法知情者之后）
        tbl_x = score.Table(knowers=(score.Knower('双子之冠'), score.Knower('')))
        # 成对：46 * (2 + 8) = 460 -> x1.25 = 575（不能被 46 或 10 整除，唯一指向 x1.25）
        rec_x = score.reconcile_play(cards, tbl_x, 575)
        self.assertTrue(rec_x.matched)
        self.assertEqual(rec_x.calibrated_index, 1)
        self.assertAlmostEqual(rec_x.table.knowers[1].times, 1.25)
        self.assertEqual(score.evaluate(cards, rec_x.table).score, 575)

    def test_calibrates_missed_edition_and_leaves_ambiguous_unchanged(self):
        cards = ('5Y', '5B')  # 40 chips, 2 mult -> 80
        tbl = score.Table(knowers=(score.Knower('双子之冠'),))  # 40 * 10 = 400
        # 漏读「愉悦 x1.5」 -> 600
        rec = score.reconcile_play(cards, tbl, 600)
        self.assertTrue(rec.matched)
        self.assertEqual(rec.table.knowers[0].times, 1.5)

        # 无法唯一反推的奇怪分差：不改模型
        bad = score.reconcile_play(cards, tbl, 417)
        self.assertFalse(bad.matched)
        self.assertIsNone(bad.calibrated_index)
        self.assertEqual(bad.table, tbl)


class BitmaskAndDiscardTests(unittest.TestCase):
    def test_fast_scorer_exact_parity_with_evaluate(self):
        rng = random.Random(20261225)
        knower_sets = [
            (),
            (score.Knower('双射之冠', mult=16), score.Knower('加冕'), score.Knower('安可')),
            (score.Knower('同盟'), score.Knower('亲与爱'), score.Knower('金月之冠', chips=50, times=1.5)),
            (score.Knower('跳跃'), score.Knower('顺与从'), score.Knower('节律之冠', chips=30)),
            (score.Knower('辐射'), score.Knower('储君之冠'), score.Knower('奇数至上'), score.Knower('偶合之冠')),
            (score.Knower('弃子之冠'), score.Knower('孤行之冠', mult=9), score.Knower('稳定结构'), score.Knower('二进之冠')),
            (score.Knower('互斥集'), score.Knower('高等教育'), score.Knower('公信之冠'), score.Knower('最后一战')),
            (score.Knower('穷途之冠'), score.Knower('节俭'), score.Knower('同谋'), score.Knower('苦修', trained=1.6)),
        ]
        deck_with_marks = list(score.DECK) + ['AYq', 'KBg', 'QRq', 'TGg']
        for knowers in knower_sets:
            tbl = score.Table(
                knowers=knowers,
                levels={'成对': (60, 6), '同族': (80, 12)},
                upgrades=4,
                discards=rng.randint(0, 4),
                last_play=rng.choice([False, True]),
            )
            scorer = fast.FastScorer(tbl)
            for _ in range(30):
                n = rng.randint(1, 5)
                combo = tuple(rng.sample(deck_with_marks, n))
                expected = score.evaluate(combo, tbl).score
                actual = scorer.score_codes(fast.encode_cards(combo))
                self.assertEqual(actual, expected, f'mismatch for {combo} with {knowers}')

    def test_tiered_discard_thresholds(self):
        self.assertAlmostEqual(play.discard_threshold(4, 2), 1.06)   # margin +2
        self.assertAlmostEqual(play.discard_threshold(3, 2), 1.06)   # margin +1
        self.assertAlmostEqual(play.discard_threshold(2, 2), 1.18)   # margin 0
        self.assertAlmostEqual(play.discard_threshold(1, 2), 1.28)   # margin -1
        self.assertAlmostEqual(play.discard_threshold(1, 3), 1.35)   # margin -2
        self.assertAlmostEqual(play.discard_threshold(0, 3), 1.35)   # margin -3

    def test_128_sample_redraw_speed_and_final_play_clear_rate(self):
        # 4 张同花 + 4 张杂牌，最后一手急需高分，应保留 4 张 Y 花色弃掉另外 4 张
        cards = ('AY', 'KY', '9Y', '5Y', '2B', '3R', '4G', '7B')
        tbl = score.Table(knowers=(score.Knower('亲与爱'),))
        now = play.Round(cards, tbl, need=600, plays=1, discards=1)
        t0 = time.perf_counter()
        drop = play.redraw(now, goal=600, score=score.evaluate(('AY',), now.table).score, samples=play.DISCARD_SAMPLES)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f'128-sample redraw too slow: {elapsed:.3f}s')
        self.assertEqual(drop, (4, 5, 6, 7))

    def test_multi_play_caps_expected_value_at_deficit(self):
        # 手里已经有一手接近缺口的牌（need=120，当前对子 92 分），余量=-1 门槛 1.28x（需 >117.76）
        # 由于按 need=120 封顶，均值很难超过 117.76，不应盲目弃牌
        cards = ('8Y', '8B', '2R', '4G', '6Y', '9B', 'TR', '3G')
        now = play.Round(cards, score.Table(), need=120, plays=2, discards=1)
        drop = play.redraw(now, goal=60, score=92)
        self.assertEqual(drop, ())

    def test_pad_dead_cards_when_out_of_discards_with_multiple_plays(self):
        # 无弃牌次数且剩 3 手：打对子 8Y 8B 时应顺带垫入不拆留牌的废牌（2R, 3G, 4B）
        cards = ('8Y', '8B', '2R', '3G', '4B', 'QY', 'QB', 'KR')
        tbl = score.Table()
        now = play.Round(cards, tbl, need=500, plays=3, discards=0)
        moves = play.solve(cards, now.table)
        pair_move = next(m for m in moves if m.picks == (0, 1))
        padded = play.pad_dead_cards(pair_move, now, moves)
        self.assertEqual(padded.result.name, '成对')
        self.assertGreaterEqual(padded.score, pair_move.score)
        self.assertEqual(len(padded.picks), 5)
        # 不应拆掉保留的 Q 对子 (5, 6)
        self.assertNotIn(5, padded.picks)
        self.assertNotIn(6, padded.picks)

        # 还有弃牌次数或只剩 1 手或持有辐射时不垫牌
        now_with_disc = play.Round(cards, tbl, need=500, plays=3, discards=1)
        self.assertEqual(play.pad_dead_cards(pair_move, now_with_disc, moves).picks, pair_move.picks)
        now_last = play.Round(cards, tbl, need=500, plays=1, discards=0)
        self.assertEqual(play.pad_dead_cards(pair_move, now_last, moves).picks, pair_move.picks)
        now_rad = play.Round(cards, score.Table(knowers=(score.Knower('辐射'),)), need=500, plays=3, discards=0)
        self.assertEqual(play.pad_dead_cards(pair_move, now_rad, moves).picks, pair_move.picks)


class ShopAndClueTests(unittest.TestCase):
    def test_skips_low_prob_and_expensive_lagers_below_22_clues(self):
        tbl = score.Table()
        low_prob = [
            table.Offer('四彩拉格', 3, 585, 320, '提升四家族等级'),
            table.Offer('完美拉格', 3, 585, 320, '提升族中秘闻等级'),
            table.Offer('孤独拉格', 3, 585, 320, '提升散证等级'),
            table.Offer('琥珀拉格', 7, 585, 320, '提升成对等级'),  # 偏贵
        ]
        self.assertIsNone(shop.deal(low_prob, 20, tbl, room=5, left=8))

    def test_hand_freq_rel_gain_per_price_prefers_high_value_lager(self):
        tbl = score.Table()
        # 琥珀拉格（成对，高频）同价应明显优于四彩拉格（四家族，极低频）
        _, w_pair = shop.score_lager('琥珀拉格', 3, tbl)
        _, w_quad = shop.score_lager('四彩拉格', 3, tbl)
        self.assertGreater(w_pair, w_quad)

    def test_never_buys_wax_seals(self):
        tbl = score.Table()
        seals = [
            table.Offer('赋权', 3, 585, 320, '为2张选定传闻添加重啸印记(重啸印记:+4可信度)'),
            table.Offer('献礼', 3, 585, 320, '为1张选定传闻添加献身印记'),
            table.Offer('升格', 3, 585, 320, '为2张选定传闻添加劫夺印记'),
            table.Offer('嬗变', 3, 585, 320, '为1张选定传闻添加混沌印记'),
        ]
        self.assertIsNone(shop.deal(seals, 30, tbl, room=5, left=8))

    def test_reroll_policy_and_clue_delta_verification(self):
        self.assertEqual(shop.REROLL_COST, 4)
        self.assertTrue(shop.should_reroll(cash=12, price=4, rolls=0, room=2, left=6))
        self.assertFalse(shop.should_reroll(cash=9, price=4, rolls=0, room=2, left=6))
        self.assertTrue(shop.should_reroll(cash=20, price=4, rolls=0, room=0, left=5))
        self.assertFalse(shop.should_reroll(cash=20, price=4, rolls=0, room=0, left=2))  # 最后两回合满格不刷
        self.assertFalse(shop.should_reroll(cash=30, price=4, rolls=shop.ROLLS, room=2, left=6))

        self.assertTrue(table.verify_clue_delta(20, 16, 4))
        self.assertFalse(table.verify_clue_delta(20, 20, 4))
        self.assertFalse(table.verify_clue_delta(20, None, 4))
        self.assertFalse(table.verify_clue_delta(20, 15, 4))


class RecognitionRobustnessTests(unittest.TestCase):
    def _make_card_image(self, tl_rank: str, br_rank: str | None = None, suit_bgr: tuple[int, int, int] = (0, 210, 255)) -> np.ndarray:
        """合成一张 1920x1080 牌桌图，在 places(1)[0], TOP 处放一张白底扑克。"""
        img = np.full((1080, 1920, 3), 25, np.uint8)
        x = round(hand.places(1)[0])
        y = hand.TOP
        # 白色牌面
        img[y:y + 172, x:x + hand.WIDTH] = (235, 235, 235)
        strip = hand._strip()

        def stamp(glyph_rank: str, gx: int, gy: int, rotate: bool = False):
            i = hand.RANKS.index(glyph_rank)
            cell = strip[:, 36 * i:36 * i + 36]
            if rotate:
                cell = cv2.rotate(cell, cv2.ROTATE_180)
            h, w = cell.shape
            roi = img[gy:gy + h, gx:gx + w]
            roi[cell > 128] = (20, 20, 20)

        stamp(tl_rank, x + 2, y + 6, rotate=False)
        if br_rank is not None:
            stamp(br_rank, x + hand.WIDTH - 40, y + 124, rotate=True)
        # 中间花色图案
        img[y + 66:y + 138, x + 24:x + 86] = suit_bgr
        return img

    def test_dual_corner_rank_agreement_and_conflict_rejection(self):
        x = hand.places(1)[0]
        # 左上角和右下角一致 -> 正常识别
        ok_img = self._make_card_image('8', '8')
        rank, sc = hand.rank_at(ok_img, x, hand.TOP, raised=False)
        self.assertEqual(rank, '8')
        self.assertGreaterEqual(sc, hand.SURE)

        # 左上角是 8，右下角明确是 K -> 双角冲突，拒绝猜测
        bad_img = self._make_card_image('8', 'K')
        rank_bad, sc_bad = hand.rank_at(bad_img, x, hand.TOP, raised=False)
        self.assertEqual((rank_bad, sc_bad), ('', 0.))

        # 抬起的牌右下角被遮，不触发双角冲突
        rank_up, _ = hand.rank_at(bad_img, x, hand.TOP, raised=True)
        self.assertEqual(rank_up, '8')

    def test_three_zone_suit_voting_rejects_conflicting_zones(self):
        x = hand.places(1)[0]
        y = hand.TOP
        # 黄色月牙（BGR: 0, 210, 255 -> HSV Hue ~ 25）
        ok_img = self._make_card_image('7', '7', suit_bgr=(0, 210, 255))
        self.assertEqual(hand.suit_at(ok_img, x, y, hand.WIDTH), 'Y')

        # 三个区域分别涂不同花色（红/黄/绿）-> 无多数决，拒绝猜测
        mixed = self._make_card_image('7', '7')
        mixed[y + 60:y + 88, round(x) + 16:round(x) + 94] = (0, 0, 230)      # R
        mixed[y + 88:y + 116, round(x) + 16:round(x) + 94] = (0, 210, 255)   # Y
        mixed[y + 116:y + 145, round(x) + 16:round(x) + 94] = (230, 60, 0)   # B
        self.assertEqual(hand.suit_at(mixed, x, y, hand.WIDTH), '')

    def test_vote_hand_majority_and_stability(self):
        c1 = [hand.Card('8Y', 300, 600, False), hand.Card('KB', 380, 600, False)]
        c2 = [hand.Card('8Y', 301, 600, False), hand.Card('KB', 381, 600, False)]
        c3 = [hand.Card('8Y', 302, 600, False), hand.Card('KB', 382, 600, False)]
        c_bad = [hand.Card('3Y', 300, 600, False), hand.Card('KB', 380, 600, False)]

        # 3/4 帧同意 (75% >= 70%) -> 采信
        got = hand.vote_hand([c1, c_bad, c2, c3], min_frames=3, quorum=0.7)
        self.assertIsNotNone(got)
        self.assertEqual([c.face for c in got], ['8Y', 'KB'])

        # 帧数不足 -> None
        self.assertIsNone(hand.vote_hand([c1, c2], min_frames=3, quorum=0.7))

        # 张数不一致 -> None
        self.assertIsNone(hand.vote_hand([c1, c2, c3[:1]], min_frames=3, quorum=0.7))

        # 2/3 帧同意 (66.7% < 70%) -> 拒绝
        self.assertIsNone(hand.vote_hand([c1, c2, c_bad], min_frames=3, quorum=0.7))

    def test_stable_digits_and_strict_offer_price(self):
        self.assertEqual(table.stable_digits([12, 12, 12]), 12)
        self.assertEqual(table.stable_digits([None, 8, 8]), 8)
        self.assertIsNone(table.stable_digits([8, 9]))
        self.assertIsNone(table.stable_digits([8, 9, 8, 9]))
        self.assertIsNone(table.stable_digits([None, 5]))

        # read_offers 要求主图和 2x 放大图价格严格一致，放大图漏读或不一致时整张作废
        left, top = table.OFFERS[0]
        base_img = np.zeros((720, 1280, 3), np.uint8)

        def make_page(closeup_words):
            def ocr(img):
                h, w = img.shape[:2]
                if (h, w) == (272, 468):        # 2x 商品卡片放大图 (234*2 x 136*2)
                    return closeup_words
                if h == 44 and w == 216:        # line() 标题裁切
                    return [Word('琥珀拉格', (10, 4, 150, 36))]
                if w <= 80 and h <= 80:         # number() 价格裁切
                    return [Word('4', (4, 4, w - 4, h - 4))]
                return []
            return Page(base_img, ocr, 0.)

        # 放大图价格一致 -> 接受（只检验第一张卡片，其余卡片返回空名跳过）
        good_big = [
            Word('提升成对等级', (10, 60, 180, 90)),
            Word('4', (304, 224, 336, 260)),  # 对应 (left+250..left+266, top+116..top+134)
        ]
        with mock.patch.object(table, 'OFFERS', (table.OFFERS[0],)):
            offers_ok = table.read_offers(make_page(good_big))
            self.assertEqual(len(offers_ok), 1)
            self.assertEqual(offers_ok[0].price, 4)

            # 放大图没读到价格 -> 拒绝（不再盲目采信主图）
            no_price_big = [Word('提升成对等级', (10, 60, 180, 90))]
            self.assertEqual(table.read_offers(make_page(no_price_big)), [])

            # 放大图价格冲突 -> 拒绝
            wrong_price_big = [
                Word('提升成对等级', (10, 60, 180, 90)),
                Word('7', (304, 224, 336, 260)),
            ]
            self.assertEqual(table.read_offers(make_page(wrong_price_big)), [])


class VineContinuousAndTakeoverTests(unittest.TestCase):
    def test_continuous_mode_is_unlimited_and_keeps_challenging(self):
        from sph.steps import vine as vine_step

        class StubGame:
            earlier: dict = {}
            spent: dict = {}
            ctx = mock.Mock()

        job = vine_step.Vine(StubGame(), mode='continuous', rounds=1, claim=False)
        self.assertTrue(job.unlimited)
        self.assertEqual(job.enough(), '')
        job.won = 5
        self.assertEqual(job.enough(), '')

    def test_mid_match_takeover_handles_vine_pause_and_transition_without_visit(self):
        from sph.steps import vine as vine_step

        self.assertIn('vine_pause', vine_step.VINE_PAGES)
        self.assertIn('vine_pause', vine_step.IN_MATCH)
        self.assertIn('vine_table', vine_step.IN_MATCH)

        # Transition frame '' -> wait_page resolves to 'vine_table' -> takes over without calling visit()
        fake_game = mock.Mock()
        fake_game.earlier = {}
        fake_game.spent = {}
        fake_game.where.side_effect = [('', None), ('vine_levels', None)]
        fake_game.wait_page.return_value = 'vine_table'
        fake_game.ctx = mock.Mock()

        job = vine_step.Vine(fake_game, mode='repeat', rounds=1, claim=False)
        job.won = 1  # exit immediately when hitting vine_levels
        with mock.patch.object(vine_step, 'visit') as mock_visit:
            job.run()
            mock_visit.assert_not_called()
        fake_game.ctx.note.assert_any_call('已在红藤牌局中，立刻接手')


if __name__ == '__main__':
    unittest.main()
