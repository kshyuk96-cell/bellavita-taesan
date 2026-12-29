"""Recipient recovery reads purchase-time details and never changes payments."""
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import checkout
import erp_invitation_management as management
import erp_invitation_order_edits as edits
import invitation_order_recipient as recipients
import order_operations
import sendon_order_queue as queue


class MemorialOrderRecipient(unittest.TestCase):
    def product(self):
        return {'number': '101', 'title': '김수홍님 모친상 · 가상장례식장 특1호실',
                'kind': 'memorial', 'price': 93500, 'venue': '가상장례식장 특1호실',
                'address': '가상 주소', 'event_time': '2099-01-02T09:00:00+09:00',
                'groups': [{'label': '근조 문구', 'choices': {'1': {'label': '삼가 고인의 명복을 빕니다.', 'amount': 0, 'custom': False}}},
                           {'label': '상품 선택', 'choices': {'1': {'label': '쌀 10kg', 'amount': 0, 'custom': False}}}]}

    def fields(self, method='bank_transfer'):
        return {'attempt': 'a' * 32, 'consent': 'yes', 'sender': '가상 발신자',
                'buyer_phone': '01000000002', 'same_buyer': 'yes',
                'choice0': '1', 'choice1': '1', 'payment_method': method}

    def row(self, details):
        return {'id': 'a' * 32, 'created': '2026-12-29T09:00:00+09:00',
                'details': json.dumps(details, ensure_ascii=False), 'state': 'paid'}

    def test_new_memorial_stores_subject_and_kind_without_changing_options_amount_or_client_authority(self):
        product = self.product(); before = copy.deepcopy(product)
        order = checkout.normalize_order(product, {**self.fields(), 'recipient': '조작 값', 'kind': 'wedding'})
        self.assertEqual(order['recipient'], '김수홍님 모친상')
        self.assertEqual(order['kind'], 'memorial')
        self.assertEqual(order['amount'], 93500)
        self.assertEqual([label for label, _ in order['options']], ['근조 문구', '상품 선택'])
        self.assertEqual(product, before)

    def test_old_canonical_subject_with_or_without_kind_or_mourning_option_recovers_from_purchase_title(self):
        for details in (
            {'title': self.product()['title'], 'options': [['근조 문구', '위로 문구']]},
            {'title': self.product()['title'], 'options': []},
            {'title': '김수홍님 모친상 · 가상 장소', 'kind': 'memorial', 'options': []},
        ):
            before = copy.deepcopy(details)
            recovered = recipients.project(details)
            self.assertEqual(recovered['recipient'], '김수홍님 모친상')
            self.assertEqual(recovered['kind'], 'memorial')
            self.assertEqual(details, before)
        self.assertEqual(recipients.recipient({'title': '김수홍님 모친상 · 일반 전시장'}), '')
        self.assertEqual(recipients.recipient({'title': '故 가상고인 부고', 'kind': 'memorial'}), '')
        self.assertEqual(recipients.recipient({'title': '가상 예식', 'options': []}), '')

    def test_old_explicit_selection_recipient_and_staff_override_are_preserved(self):
        details = {'title': self.product()['title'], 'recipient': '기존 지정 수령인', 'options': []}
        self.assertEqual(recipients.recipient(details), '기존 지정 수령인')
        details['options'] = [['받으시는 분', '故 기존 지정 고인']]
        self.assertEqual(recipients.recipient(details), '故 기존 지정 고인')
        mapped = management.paid_order(self.row(details))
        override = {mapped['id']: {'fields': json.dumps({'recipient': '직원 확인 수령인'}), 'revision': 3}}
        self.assertEqual(edits.apply(mapped, override)['fields']['recipient'], '직원 확인 수령인')
        for placeholder in ('', '확인 필요', '받는분 확인필요'):
            self.assertEqual(recipients.recipient({**details, 'recipient': placeholder, 'options': []}), '김수홍님 모친상')

    def test_historical_management_and_staff_projection_use_memorial_without_departure_as_delivery(self):
        details = checkout.normalize_order(self.product(), self.fields())
        details.pop('recipient'); details.pop('kind')
        row = self.row(details); before = row['details']
        mapped = management.paid_order(row)
        self.assertEqual(mapped['fields']['recipient'], '김수홍님 모친상')
        self.assertEqual(mapped['fields']['eventType'], '근조')
        self.assertEqual((mapped['fields']['date'], mapped['fields']['time']), ('', ''))
        self.assertIn('발인(배송시각 아님)', mapped['fields']['note'])
        staff = order_operations.paid_details(row)
        self.assertEqual(staff['recipient'], '김수홍님 모친상')
        self.assertEqual(staff['event_type'], '근조')
        self.assertEqual((staff['event_date'], staff['event_time']), ('', ''))
        self.assertEqual(row['details'], before)
        admin_row = {**row, 'photo_reviewed': None}
        page = checkout.admin_page([admin_row], '/unused')
        self.assertIn('김수홍님 모친상', page)

    def test_retry_of_legacy_and_new_orders_preserves_same_original_row_and_duplicate_charge_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'state.sqlite3'; connections = []
            def connect():
                db = sqlite3.connect(file); db.row_factory = sqlite3.Row; connections.append(db); return db
            self.addCleanup(lambda: [db.close() for db in connections])
            with connect() as db: checkout.setup(db)
            for legacy in (True, False):
                for state, method in (('bank_pending', 'bank_transfer'), ('waiting', 'payapp'), ('paid', 'payapp')):
                    with self.subTest(legacy=legacy, state=state):
                        product = self.product(); fields = self.fields(method)
                        details = checkout.normalize_order(product, fields)
                        if legacy:
                            details.pop('recipient'); details.pop('kind')
                        details['wedding_preview'] = None
                        with connect() as db:
                            db.execute('DELETE FROM invitation_orders')
                            db.execute('INSERT INTO invitation_orders VALUES (?,?,?,?,?,?,?,?)',
                                       (fields['attempt'], 'b' * 32, 93500, '2026-12-29', json.dumps(details), state, 'payment-original', 'https://payment.invalid/original'))
                            before = tuple(db.execute('SELECT * FROM invitation_orders').fetchone())
                        with patch.object(checkout, 'payapp_request', side_effect=AssertionError('No second charge')), \
                             patch.object(queue, 'enqueue', side_effect=AssertionError('No duplicate notice')):
                            location = checkout.start_order(connect, 'b' * 32, '93500', product, fields, 'https://old.invalid', {})
                            self.assertEqual(location, 'https://payment.invalid/original' if state == 'waiting' else '/invitation-orders/' + fields['attempt'] + '/receipt')
                            with self.assertRaisesRegex(ValueError, '다시 열어'):
                                checkout.start_order(connect, 'b' * 32, '93500', {**product, 'price': 99000}, fields, 'https://old.invalid', {})
                        with connect() as db: self.assertEqual(tuple(db.execute('SELECT * FROM invitation_orders').fetchone()), before)

    def test_new_bank_order_persists_subject_kind_and_same_attempt_never_enqueues_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'state.sqlite3'; connections = []
            def connect():
                db = sqlite3.connect(file); db.row_factory = sqlite3.Row; connections.append(db); return db
            self.addCleanup(lambda: [db.close() for db in connections])
            with connect() as db: checkout.setup(db)
            with patch.object(queue, 'enqueue') as enqueue, patch.object(checkout, 'payapp_request', side_effect=AssertionError('No card charge')):
                args = (connect, 'b' * 32, '93500', self.product(), self.fields(), 'https://old.invalid', {})
                first = checkout.start_order(*args)
                self.assertEqual(checkout.start_order(*args), first)
            enqueue.assert_called_once()
            with connect() as db:
                rows = db.execute('SELECT details,state FROM invitation_orders').fetchall()
            self.assertEqual(len(rows), 1)
            details = json.loads(rows[0]['details'])
            self.assertEqual((details['recipient'], details['kind'], details['amount']), ('김수홍님 모친상', 'memorial', 93500))
            self.assertEqual(rows[0]['state'], 'bank_pending')

    def test_explicit_other_kinds_are_not_reclassified_by_legacy_title_or_choices(self):
        for kind in ('wedding', 'event'):
            details = {'kind': kind, 'title': self.product()['title'], 'options': [['근조 문구', '문구']]}
            self.assertFalse(recipients.is_memorial(details))
            self.assertEqual(recipients.recipient(details), '')

    def test_normal_enqueue_projects_only_memorial_and_never_changes_queued_source_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'queue.sqlite3'; connections = []
            def connect():
                db = sqlite3.connect(file); connections.append(db); return db
            self.addCleanup(lambda: [db.close() for db in connections])
            original = {'title': self.product()['title'], 'kind': 'memorial', 'options': []}
            other = {**original, 'kind': 'wedding'}
            with patch('owner_alerts.enqueue_payapp_staff'), patch.dict('os.environ', {'SENDON_MODE': 'off'}):
                queue.enqueue(connect, 'a' * 32, original)
                queue.enqueue(connect, 'b' * 32, other)
            with connect() as db:
                rows = {key: json.loads(raw) for key, raw in db.execute('SELECT order_id,variables FROM sendon_order_queue')}
            self.assertEqual(rows['a' * 32]['받는분'], '김수홍님 모친상')
            self.assertEqual(rows['a' * 32]['행사구분'], '근조')
            self.assertEqual(rows['b' * 32]['받는분'], '확인 필요')
            self.assertNotIn('recipient', original)
            self.assertNotIn('recipient', other)
