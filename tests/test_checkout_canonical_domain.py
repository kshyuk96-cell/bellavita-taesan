"""Local-only checkout canonicalization; no real order or payment is submitted."""
import io
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
import agent
import checkout

OLD = 'https://bellavita-taesan-test.onrender.com'
NEW = 'https://order.bellavita.kr'
OLD_HOST = OLD.split('://')[1]
KEY = 'a' * 32
PATH = '/i/' + KEY + '/93500/order'

class CheckoutCanonicalDomain(unittest.TestCase):
    def handler(self, method='GET', path=PATH, host=OLD_HOST):
        handler = agent.Handler.__new__(agent.Handler)
        handler.command = method
        handler.path = path
        handler.headers = Message()
        handler.headers['Host'] = host
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.status = None
        handler.response_headers = {}
        handler.send_response = lambda status: setattr(handler, 'status', status)
        handler.send_header = lambda key, value: handler.response_headers.__setitem__(key, value)
        handler.end_headers = lambda: None
        handler.send_error = lambda status, *args: setattr(handler, 'status', status)
        return handler

    def call(self, method='GET', path=PATH, host=OLD_HOST, product=None, available=True):
        handler = self.handler(method, path, host)
        product = {'price': 93500} if product is None else product
        with patch.dict(os.environ, {'TAESAN_PUBLIC_URL': OLD}), \
             patch.object(agent.erp_invitations, 'dispatch', return_value=False), \
             patch.object(checkout, 'read', return_value=product), \
             patch.object(checkout, 'available', return_value=available), \
             patch.object(checkout, 'payment_enabled', return_value=False), \
             patch.object(checkout, 'bank_config', return_value={}), \
             patch.object(checkout, 'render', side_effect=lambda p, action, enabled: '<form method="post" action="' + action + '"></form>'):
            getattr(handler, 'do_' + method)()
        return handler

    def test_only_existing_available_old_get_and_head_redirect(self):
        for method in ('GET', 'HEAD'):
            with self.subTest(method=method):
                handler = self.call(method)
                self.assertEqual(handler.status, 302)
                self.assertEqual(handler.response_headers['Location'], NEW + PATH)
                self.assertEqual(handler.response_headers['Content-Length'], '0')
                self.assertIn('no-store', handler.response_headers['Cache-Control'])
                self.assertEqual(handler.wfile.getvalue(), b'')

    def test_custom_get_uses_same_host_relative_form_and_head_has_no_body(self):
        handler = self.call(host='order.bellavita.kr')
        self.assertEqual(handler.status, 200)
        self.assertNotIn('Location', handler.response_headers)
        self.assertIn(('action="' + PATH + '"').encode(), handler.wfile.getvalue())
        head = self.call('HEAD', host='order.bellavita.kr')
        self.assertEqual(head.status, 200)
        self.assertEqual(head.wfile.getvalue(), b'')

    def test_missing_and_closed_products_keep_their_status_before_redirect(self):
        for method in ('GET', 'HEAD'):
            for product, available, status in (({}, True, 404), ({'price': 93500}, False, 410)):
                with self.subTest(method=method, status=status):
                    handler = self.call(method, product=product, available=available)
                    self.assertEqual(handler.status, status)
                    self.assertNotIn('Location', handler.response_headers)
                    if method == 'HEAD': self.assertEqual(handler.wfile.getvalue(), b'')

    def test_canonical_helper_rejects_untrusted_hosts_paths_and_other_deployments(self):
        for host in ('order.bellavita.kr', OLD_HOST + '.invalid', OLD_HOST + ':444', 'other.example'):
            self.assertIsNone(agent.public_checkout_redirect(self.handler(host=host).headers, PATH, OLD))
        headers = self.handler().headers
        headers['Host'] = OLD_HOST
        self.assertIsNone(agent.public_checkout_redirect(headers, PATH, OLD))
        for path in ('/healthz', PATH + '/extra', '/i/' + KEY + '/1000/order', '/invitation-orders/payapp'):
            self.assertIsNone(agent.public_checkout_redirect(self.handler().headers, path, OLD))
        self.assertIsNone(agent.public_checkout_redirect(self.handler().headers, PATH, 'https://other.example'))

    def test_old_checkout_post_and_payment_callback_are_not_canonicalized(self):
        handler = self.handler('POST')
        with patch.object(agent.erp_invitations, 'dispatch', return_value=False), \
             patch.object(handler, 'place_invitation_order') as place:
            handler.do_POST()
        place.assert_called_once_with(KEY, '93500')
        self.assertNotIn('Location', handler.response_headers)
        callback = self.handler('POST', '/invitation-orders/payapp')
        with patch.object(agent.erp_invitations, 'dispatch', return_value=False), \
             patch.object(callback, 'read_order_form', return_value={'synthetic': 'callback'}), \
             patch.object(checkout, 'payment_config', return_value={'synthetic': 'configured'}), \
             patch.object(checkout, 'receive_payment', return_value=True) as receive:
            callback.do_POST()
        self.assertEqual(callback.status, 200)
        self.assertEqual(callback.wfile.getvalue(), b'SUCCESS')
        self.assertNotIn('Location', callback.response_headers)
        receive.assert_called_once()

    def test_health_and_non_checkout_head_keep_existing_behavior(self):
        health = self.handler(path='/healthz')
        with patch.object(agent.erp_invitations, 'dispatch', return_value=False): health.do_GET()
        self.assertEqual(health.status, 200)
        self.assertNotIn('Location', health.response_headers)
        head = self.call('HEAD', path='/healthz')
        self.assertEqual(head.status, 501)

    def test_dedicated_payment_copy_keeps_1000_price_and_old_service_gate(self):
        source = {'title': '가상 행사', 'groups': [], 'price': 93500, 'images': [],
                  'date': '2099-01-01', 'clock': '12:00', 'venue': '가상홀', 'address': '가상 주소'}
        with patch.dict(os.environ, {'TAESAN_PUBLIC_URL': OLD,
                'RENDER_SERVICE_ID': 'srv-dbqjqm5bedkc73drfkc0'}), \
             patch.object(checkout, 'read', return_value=source):
            copy = checkout.payment_test_copy(Path('/unused'))
            self.assertTrue(checkout.payment_test_enabled(checkout.PAYMENT_TEST_JOB))
        self.assertEqual(copy['price'], 1000)
        copy_path = '/i/' + checkout.PAYMENT_TEST_JOB + '/93500/order'
        self.assertEqual(self.call(path=copy_path, product=copy).response_headers['Location'], NEW + copy_path)
        page = checkout.render(copy, copy_path, True)
        self.assertIn('1,000원', page)
        self.assertIn('action="' + copy_path + '"', page)
