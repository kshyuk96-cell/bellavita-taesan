import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from lxml import html

import checkout
import erp_invitation_render as renderer
import erp_invitations
import erp_memorial_invitation as memorial
import erp_memorial_page


SOURCE = 'https://ebbugo.org/public/example'
HALL = '분당서울대학교병원 장례식장'
ROOM = '3호실'
HALL_ADDRESS = '경기도 성남시 분당구 구미로173번길 82 (구미동, 분당서울대학교병원)'
FOOTER_ADDRESS = '경기도 수원시 영통구 신원로55, 테크트리영통지식산업센터 420호'


class MemorialInstallationAddress(unittest.TestCase):
    def source_page(self, venue, address=''):
        address_row = (
            f'<li>{address} <a href="javascript:f_addr_copy(\'{quote(address, safe="")}\')">'
            '[주소복사]</a></li>'
            if address else ''
        )
        return f"""
            <main id="obituary_view">
                <h1>故 가상고인님</h1>
                <dl><dt>장례식장</dt><dd>{venue} {ROOM}</dd></dl>
                <section class="sec05">
                    <div class="map_address"><ul>
                        <li>{venue} {ROOM}</li>{address_row}
                    </ul></div>
                </section>
            </main>
            <footer id="footer"><ul><li>주소: {FOOTER_ADDRESS}</li></ul></footer>
        """

    def test_reads_funeral_map_instead_of_footer_address(self):
        values, _ = memorial.extract(SOURCE, lambda _: self.source_page(HALL, HALL_ADDRESS))
        self.assertEqual(values['address'], HALL_ADDRESS)
        self.assertEqual(values['venue'], HALL)
        self.assertEqual(values['funeralRoom'], ROOM)

    def test_footer_address_cannot_fill_missing_funeral_map(self):
        values, _ = memorial.extract(SOURCE, lambda _: self.source_page('가상 장례식장'))
        self.assertEqual(values['address'], '')

    def test_old_checkout_uses_correct_address_for_both_prices_and_orders(self):
        job = 'a' * 32
        publication = 'b' * 32
        fingerprint = 'c' * 64
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'invitations' / job
            folder.mkdir(parents=True)
            public = root / 'erp-invitations' / 'public' / publication
            public.mkdir(parents=True)
            (public / 'result.json').write_text(json.dumps({'fingerprint': fingerprint}))
            for slot, venue in ((93500, HALL), (99000, f'{HALL} {ROOM}')):
                with self.subTest(slot=slot):
                    snapshot = {
                        'number': str(slot), 'title': f'가상상주님 부친상 · {HALL} {ROOM}',
                        'localCheckout': True, 'publicationId': publication,
                        'releaseFingerprint': fingerprint, 'kind': 'memorial',
                        'price': slot, 'venue': venue, 'address': FOOTER_ADDRESS,
                        'funeralRoom': ROOM, 'date': '2099-01-02', 'clock': '09:30',
                        'event_time': '2099-01-02T09:30:00+09:00', 'images': [], 'groups': [],
                    }
                    file = folder / f'{slot}.order.json'
                    file.write_text(json.dumps(snapshot, ensure_ascii=False), encoding='utf-8')

                    product = checkout.read(root, job, str(slot))
                    self.assertEqual(product['address'], HALL_ADDRESS)
                    checkout_html = html.fromstring(checkout.render(product, '#', True))
                    location = checkout_html.xpath('//p[@class="venue"]')[0].text_content()
                    self.assertIn(f'{HALL} {ROOM}', location)
                    self.assertIn(HALL_ADDRESS, location)
                    self.assertNotIn(FOOTER_ADDRESS, location)

                    order = checkout.normalize_order(product, {
                        'consent': 'yes', 'buyer_phone': '01000000000', 'sender': '가상주문자',
                        'same_buyer': 'yes', 'payment_method': 'bank_transfer',
                    })
                    self.assertEqual(order['address'], HALL_ADDRESS)
                    self.assertEqual(order['venue'], f'{HALL} {ROOM}')
                    self.assertEqual(json.loads(file.read_text(encoding='utf-8')), snapshot)

    def published_page(self, venue, address):
        return erp_memorial_page.page(
            renderer, {
                'venue': venue, 'funeralRoom': ROOM, 'address': address,
                'deceasedName': '가상고인', 'departure': '2099-01-02 09:30',
            }, 93500, '/order', '', '', 'https://example.org/notice',
        )

    def test_old_notice_uses_correct_address_and_directions(self):
        raw = self.published_page(HALL, FOOTER_ADDRESS)
        fixed = erp_invitations.decorate_public_invitation(200, 'text/html', raw.encode()).decode()
        page = html.fromstring(fixed)
        section = page.xpath('//section[h3[normalize-space()="오시는 길"]]')[0]
        self.assertEqual(section.xpath('./p/text()'), [HALL_ADDRESS])
        self.assertEqual(section.xpath('./div[@class="map-card"]/p/text()'), [HALL_ADDRESS])
        link = section.xpath('./div[@class="map-card"]/a/@href')[0]
        self.assertEqual(unquote(urlsplit(link).path), f'/p/search/{HALL_ADDRESS}')
        self.assertNotIn(FOOTER_ADDRESS, section.text_content())
        self.assertEqual(page.xpath('//a[@class="action"]/@href'), ['/order'])
        self.assertEqual(erp_memorial_page.repair_published_directions(fixed), fixed)

    def test_notice_with_correct_address_is_preserved(self):
        raw = self.published_page(HALL, HALL_ADDRESS)
        self.assertEqual(erp_memorial_page.repair_published_directions(raw), raw)
