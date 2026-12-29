"""Alias-aware CAS remains exact and preserves original source audit URLs."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import erp_invitation_library as m

class CheckoutLinkAlias(unittest.TestCase):
    def test_alias_cas_and_replay_keep_raw_audit_url_and_original_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'BLOGPAY_SHOP_ID': 'bellavita1004'}):
            root = Path(tmp); key = 'a' * 32; checkout_key = 'b' * 32
            folder = root / 'pages'; folder.mkdir()
            old = {price: m._OLD_PUBLIC + '/i/' + checkout_key + '/' + str(price) + '/order' for price in m.PRICES}
            for price in m.PRICES:
                (folder / (str(price) + '.html')).write_text('<html><head></head><body><a href="' + old[price] + '">주문</a></body></html>')
            row = {'id': key, 'kind': 'wedding', 'createdAt': m.now().isoformat(), 'date': '2099-01-01',
                   'folder': str(folder), 'title': '가상 행사', 'revision': 1, 'salesStopped': False,
                   'links': [{'price': price, 'orderUrl': old[price]} for price in m.PRICES]}
            m.save(root, {key: row})
            original = {p.name: p.read_bytes() for p in folder.iterdir()}
            projected = old[99000].replace(m._OLD_PUBLIC, m._ORDER_PUBLIC, 1)
            request = {'action': 'relink-order', 'revision': 1, 'price': 99000, 'expectedOrderUrl': projected,
                       'orderUrl': 'https://bellavita1004.shop.blogpay.co.kr/v/g/synthetic'}
            self.assertEqual(m.update(root, key, request, 'test-staff')['revision'], 2)
            saved = m.state(root)[key]
            self.assertEqual(saved['history'][-1]['fromOrderUrl'], old[99000])
            self.assertTrue(m.update(root, key, request, 'test-staff')['replayed'])
            self.assertTrue(m.update(root, key, {**request, 'expectedOrderUrl': old[99000]}, 'test-staff')['replayed'])
            self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, original)
            self.assertEqual(len(m.state(root)[key]['history']), 1)
            self.assertEqual(saved['links'][0]['orderUrl'], old[93500])

    def test_only_exact_known_host_same_native_path_and_slot_are_equivalent(self):
        path = '/i/' + 'a' * 32 + '/93500/order'
        old = m._OLD_PUBLIC + path; new = m._ORDER_PUBLIC + path
        self.assertTrue(m.same_order_link(old, new, 93500))
        self.assertTrue(m.same_order_link(new, old, 93500))
        for wrong in (new + '?x=1', new + '#x', new.replace('/93500/', '/99000/'),
                      new.replace('a' * 32, 'b' * 32), new.replace('https://', 'http://'),
                      new.replace('order.bellavita.kr', 'order.bellavita.kr:443'),
                      new.replace('order.bellavita.kr', 'order.bellavita.kr.invalid'),
                      'https://other.example' + path):
            self.assertFalse(m.same_order_link(old, wrong, 93500), wrong)
        self.assertFalse(m.same_order_link(old, new, 99000))
        self.assertTrue(m.same_order_link('https://other.example/item', 'https://other.example/item', 93500))
