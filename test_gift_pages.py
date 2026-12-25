"""赠礼：用实机截图核对识字。真的识字会占满 CPU，所以不和 test_sph 的假游戏放在一起。"""
import time
import unittest
import unittest.mock
from pathlib import Path

import cv2
import numpy as np

from dragon.contracts import RunContext
from sph import pages
from sph.game import Game
from sph.hands import Hands
from sph.reading import Page, Reader, Word, closeup, number
from sph.steps import gift
from test_sph import FakePort

HERE = Path(__file__).resolve().parents[1] / 'debug' / 'sph-try' / 'gift'      # 截图不进仓库


@unittest.skipUnless(HERE.is_dir(), '这台电脑上没有实机截图')
class GiftPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.read = Reader()

    def real(self, name): return Page(cv2.imdecode(np.fromfile(HERE / name, np.uint8), 1), self.read, time.monotonic())

    def test_partner_page_that_failed_live(self):
        """03:34 有一眼没读到名字，就当成认错人。"""
        self.assertEqual(gift.partner(self.real('partner.jpg')), '厄什栗')

    def test_gift_page(self):
        bag = self.real('bag.jpg')
        self.assertEqual((pages.recognize(bag), gift.quota(bag), number(bag, gift.BAG_BOND, r'^(\d{1,2})$')), ('gift_bag', (3, 9), (4,)))
        self.assertEqual([(t.tier, t.heart) for t in gift.tiles(bag.image) if t.tier], [('gold', True), ('purple', True), ('gold', False)])

    def test_slash_read_as_seven(self):
        """03:50 实机把「3/3(+0)」认成「373(+0)」。"""
        bag = self.real('bag-slash.jpg')
        self.assertEqual(gift.quota(bag), (3, 9))
        self.assertEqual([(t.tier, t.heart) for t in gift.tiles(bag.image) if t.tier], [('gold', True), ('gold', False), ('purple', False)])

    def test_a_line_beside_the_count_is_not_a_one(self):
        """05:01 实机 3 份都送到了，灯柱的竖线却让「今日可赠送：0」读成 1，报了失败。"""
        self.assertEqual([gift.quota(self.real(f'quota-{n}.jpg')) for n in ('zero', 'three')], [(0, 0), (3, 3)])

    def test_the_owners_own_walk(self):
        """04:01 用户亲手送了一份：每一页都要认得出来。"""
        before, chosen, sent = self.real('040136-674.jpg'), self.real('040137-666.jpg'), self.real('040140-642.jpg')
        self.assertEqual([(t.x, t.tier, t.heart) for t in gift.tiles(before.image)],
                         [(73, 'gold', True), (136, 'gold', False), (200, 'purple', False)])        # 后面灰色的不能送
        self.assertEqual((gift.tile_amount(chosen, 73), gift.quota(chosen)), ((1, 6), (3, 9)))
        self.assertIsNone(gift.tile_amount(before, 73))
        self.assertEqual(gift.called(''.join(w.text for w in closeup(chosen, gift.ITEM, 2.).words)), '永生花束')
        self.assertTrue(sent.has('默契度', gift.CHEER))
        self.assertEqual([pages.recognize(self.real(n)) for n in ('040123-411.jpg', '040135-682.jpg', '040140-642.jpg')],
                         ['gift_ask', 'gift_visitor', 'world'])
        self.assertEqual(gift.who_is(''.join(w.text for w in self.real('040123-411.jpg').all('', gift.ASK))), '厄什栗')

    def test_after_sending(self):
        """点了「赠送」以后每一眼看到的：先不算，等「默契度+400」冒出来才算；之后面前有「对话」，可以接着说话。"""
        ended = [gift.Giver.ended(self.real(f'0401{n}.jpg'), (3, 9)) for n in
                 ('37-666', '38-658', '38-988', '39-649', '40-311', '40-642', '41-303')]
        self.assertEqual(ended, [''] * 5 + ['默契度涨了'] * 2)
        for name in ('040142-956.jpg', '040144-279.jpg', 'office.jpg', 'world-bright.jpg', 'world-2.jpg'):
            self.assertIn('对话', gift.Giver.prompts(self.real(name)), name)

    def test_purchase_page(self):
        """用户亲手买 2 个永生花束、1 个观赏型液银生物：淡入的那几眼不算，之后名字、数量、总价都读得对。"""
        names = ('044234-642', '044234-893', '044235-143', '044235-393', '044236-396', '044237-035', '044241-998', '044242-249', 'title')      # title：标题被花纹带成了别的字
        self.assertEqual([gift.deal(self.real(f'buy/{n}.jpg'), 10000) for n in names],
                         [None] * 3 + [('永生花束', 1, 10000), ('永生花束', 2, 20000), None, None] + [('观赏型液银生物', 1, 10000)] * 2)
        shelf = [self.real(f'buy/{n}.jpg') for n in ('044234-642', '044238-295', '044245-206')]
        self.assertEqual([(pages.recognize(p), gift.purse(p)) for p in shelf], [('shop', 821676), ('shop', 801676), ('shop', 791676)])
        self.assertTrue(set(gift.PARTNERS) and all(i in gift.Giver.goods(shelf[0]) for i, t in gift.TIER_OF.items() if t == 'gold'))
        for n in ('044237-535', '044243-702'):
            page = self.real(f'buy/{n}.jpg')
            self.assertEqual((pages.recognize(page), page.has('已获得')), ('gained', True))

    def test_whole_purchase_on_real_frames(self):
        """用户亲手买 2 个永生花束录下的画面，按点的位置往下放：列表 → 淡入 → 1 个 → 2 个 → 已获得 → 回列表。

        第一下加号故意当作没点到。退出商店这一步录的是他走「城中动向」回去的，和脚本按 Esc 不是一条路，这里不测。"""
        def shots(*names): return [self.real(f'buy/{n}.jpg').image for n in names]
        scenes = {'list': shots('044234-642'), 'one': shots('044234-893', '044235-143', '044235-393', '044235-894'),
                  'two': shots('044235-894', '044236-396'), 'got': shots('044237-035', '044237-535', '044237-794'),
                  'after': shots('044238-044', '044238-295')}

        class Film:
            now, seen, did, lost = 'list', 0, [], 1
            def go(self, now): self.now, self.seen = now, 0
            def shoot(self, hwnd, newer_than=0., timeout=1.):
                frame = scenes[self.now][min(self.seen // 3, len(scenes[self.now]) - 1)]        # 每张停留几眼
                self.seen += 1
                return frame.copy(), time.monotonic()
            def close(self): pass
            def key(self, name): self.did.append(name)
            def click(self, x, y):
                self.did.append((self.now, x, y))
                if self.now == 'list' and 38 < x < 158 and 135 < y < 325:
                    self.go('one')
                elif self.now == 'one' and abs(x - 860) < 12 and abs(y - 428) < 12:
                    self.lost -= 1
                    if self.lost < 0:
                        self.go('two')
                elif self.now == 'two' and 685 < x < 825 and 495 < y < 520:
                    self.go('got')
                elif self.now == 'got':
                    self.go('after')
        film = Film()
        game = Game(RunContext(), film, Hands(FakePort(film)), self.read, lambda: 1)
        game.hands.sleep = game.pause_for = lambda s: None
        giver = gift.Giver(game, 'gold', 3, 90000)
        with unittest.mock.patch.object(gift, 'keep'):
            self.assertEqual(giver.buy(['永生花束', '精致的异国衣装'], 10000, 2), 2)
        self.assertEqual((film.now, game.spent, dict(giver.got), game.pending), ('after', {'coins': 20000}, {'永生花束': 2}, {}))
        self.assertEqual([d[0] for d in film.did[:5]], ['list', 'one', 'one', 'two', 'got'])
        self.assertTrue(all(y > 600 for _, _, y in film.did[5:]))        # 提示淡出时会再点一下空白处，碰不到商品

    def test_no_uid_in_messages(self):
        page = Page(None, lambda _: [Word(t, (0, 0, 9, 9)) for t in ('余额', 'UID:123456789', '123456789', '购买')])
        self.assertEqual((page.gist(9), page.gist(1)), ('余额 / 购买', '余额'))

    def test_world_behind_a_bright_door(self):
        """04:20 从赠礼页退出来，「缓行Ctrl」只读出「Ctrl」，就不认得大世界了。"""
        self.assertEqual([pages.recognize(self.real(n)) for n in ('world-bright.jpg', 'world-2.jpg')], ['world'] * 2)

    def test_faces(self):
        first = gift.faces(self.real('040109-854.jpg').image)
        self.assertEqual(tuple(first), gift.FACES[:8])
        later = gift.faces(self.real('040040-425.jpg').image)
        self.assertEqual(tuple(later), gift.FACES[3:10])
        self.assertAlmostEqual(later['厄什栗'], 757, delta=6)
        self.assertEqual(gift.faces(self.real('040022-258.jpg').image), {})


if __name__ == '__main__':
    unittest.main()
