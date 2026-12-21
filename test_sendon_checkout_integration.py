"""Exercise production checkout and deposit handlers without external I/O."""
import io
import json
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import checkout
import erp_invitation_management as management
import order_operations
import sendon_order_queue as queue


class CheckoutIntegration(unittest.TestCase):
    def setUp(self):
        guard = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        with self.connect() as db:
            checkout.setup(db)
            order_operations.setup(db)
        self.product = dict(number='fixture', title='가상 상품', price=1000, groups=[],
                            address='가상 주소', event_time='2098-01-01T12:00:00+09:00')
        self.config = dict(USER_ID='fixture', LINK_KEY='fixture', LINK_VALUE='fixture', REQUEST_KEY='fixture')

    def connect(self):
        db = sqlite3.connect(self.root/'state.sqlite3')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        return db

    def start(self, order_id, method):
        fields = dict(attempt=order_id, consent='yes', buyer_phone='01000000002',
                      sender='가상 발신자', same_buyer='yes', payment_method=method)
        return checkout.start_order(self.connect, 'fixture', 1000, self.product,
                                    fields, 'https://fixture.invalid', self.config)

    def state(self, order_id):
        with self.connect() as db:
            row = db.execute('SELECT state FROM invitation_orders WHERE id=?',(order_id,)).fetchone()
            return row and row['state']

    def jobs(self, order_id):
        with self.connect() as db:
            return sorted(row['template'] for row in queue.list_jobs(db) if row['order_id']==order_id)

    def test_scheduled_delivery_date_is_independent_of_event_date(self):
        order_id = 'd'*32
        self.product['delivery_date'] = '2097-12-30'
        self.start(order_id, 'bank_transfer')
        with self.connect() as db:
            self.assertEqual(db.execute(
                "SELECT json_extract(variables, '$.배송일') FROM sendon_order_queue"
            ).fetchone()[0], '2097-12-30')
        management.confirm_deposit(self.root, {'sourceId':'payapp:'+order_id})
        with self.connect() as db:
            dates = db.execute(
                "SELECT json_extract(variables, '$.배송일') FROM sendon_order_queue"
            ).fetchall()
        self.assertEqual([row[0] for row in dates], ['2097-12-30']*2)

    def test_customer_wedding_receipt_fills_existing_date_variable_with_ceremony(self):
        env = dict(SENDON_MODE='live', SENDON_ID='fixture', SENDON_API_KEY='fixture',
                   SENDON_LIVE_START_AT='2020-01-01T00:00:00+00:00',
                   SENDON_ALIM_PROFILE_ID='fixture-profile',
                   INVITATION_STAFF_NOTIFY_PHONES='01000000001')

        submitted = []
        def sendon(request, **kwargs):
            self.assertEqual(request.get_method(), 'POST')
            submitted.append(json.loads(request.data))
            return io.BytesIO(b'{"code":200,"data":{"groupId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}}')

        self.product.update(title='가상 결혼식', event_time='2097-12-31T15:30:00+00:00',
                            delivery_date='2097-12-30')
        order_id = 'a'*32
        self.start(order_id, 'bank_transfer')
        management.confirm_deposit(self.root, {'sourceId':'payapp:'+order_id})
        with self.connect() as db:
            self.assertTrue(queue.process(db, order_id, queue.CUSTOMER, env=env, open_request=sendon))
            self.assertFalse(queue.process(db, order_id, queue.CUSTOMER, env=env, open_request=sendon))
            self.assertTrue(queue.process(db, order_id, queue.STAFF, env=env, open_request=sendon))

        self.product.pop('delivery_date')
        for order_id, title, event_time in (
            ('b'*32, '가상 결혼식', '2098-01-01T13:10:00+09:00'),
            ('c'*32, '가상 부고', '2098-01-01T12:30:00+09:00'),
            ('d'*32, '가상 결혼식', '2098-01-01'),
        ):
            self.product.update(title=title, event_time=event_time)
            self.start(order_id, 'bank_transfer')
            management.confirm_deposit(self.root, {'sourceId':'payapp:'+order_id})
            with self.connect() as db:
                self.assertTrue(queue.process(db, order_id, queue.CUSTOMER, env=env, open_request=sendon))

        actual = [(payload['templateId'], payload['to'][0]['variables']['#{배송일}'])
                  for payload in submitted]
        self.assertEqual(actual, [
            (queue.CUSTOMER, '2098-01-01 00:30'),
            (queue.STAFF, '2097-12-30'),
            (queue.CUSTOMER, '2098-01-01 13:10'),
            (queue.CUSTOMER, '확인 필요'),
            (queue.CUSTOMER, '확인 필요'),
        ])
        self.assertTrue(all('#{예식일시}' not in payload['to'][0]['variables'] for payload in submitted))

    def test_card_and_wallet_callbacks_replay_without_duplicate_jobs(self):
        for index, gateway_kind in enumerate(('card','wallet'),1):
            order_id = str(index)*32
            number = str(index)
            with patch.object(checkout,'payapp_request',return_value=(number,'https://fixture.invalid/checkout')):
                self.start(order_id,'payapp')
            self.assertEqual(self.jobs(order_id),[])
            date = '20970101120000'
            payload = dict(responsedate=date, userid='fixture', linkkey='fixture', linkval='fixture',
                           hash=checkout.signature(self.config,date),pay_state='4',var1=order_id,
                           mul_no=number,price='1000',payment_type=gateway_kind)
            for _ in range(2):
                self.assertTrue(checkout.receive_payment(self.connect,payload,self.config))
            self.assertEqual(self.state(order_id),'paid')
            self.assertEqual(self.jobs(order_id),[queue.CUSTOMER,queue.STAFF])
        with self.connect() as db:
            with patch.object(queue,'build_opener',side_effect=AssertionError('Network forbidden')):
                for _ in range(2):
                    queue.drain(db, {'SENDON_MODE':'dry_run', 'INVITATION_STAFF_NOTIFY_PHONES':'01000000001'})
            self.assertEqual([r['result_code'] for r in queue.list_jobs(db)],['SIMULATED']*4)

    def test_bank_deposit_and_replay(self):
        order_id = 'b'*32
        self.start(order_id,'bank_transfer')
        self.start(order_id,'bank_transfer')
        self.assertEqual(self.state(order_id),'bank_pending')
        self.assertEqual(self.jobs(order_id),[queue.STAFF])
        for _ in range(2):
            self.assertEqual(management.confirm_deposit(self.root,{'sourceId':'payapp:'+order_id})['state'],'paid')
        self.assertEqual(self.jobs(order_id),[queue.CUSTOMER,queue.STAFF])

    def test_failed_order_and_failed_queue_are_separate(self):
        order_id = 'c'*32
        with self.connect() as db:
            db.execute("""CREATE TRIGGER fail_order BEFORE INSERT ON invitation_orders
                BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.start(order_id,'bank_transfer')
        self.assertIsNone(self.state(order_id))
        self.assertEqual(self.jobs(order_id),[])
        with self.connect() as db:
            db.execute('DROP TRIGGER fail_order')
        with patch.object(queue,'setup',side_effect=sqlite3.OperationalError('fixture')):
            with self.assertLogs(queue.logger,level='ERROR'):
                self.start(order_id,'bank_transfer')
        self.assertEqual(self.state(order_id),'bank_pending')
        self.assertEqual(self.jobs(order_id),[])
