"""Optional, display-only metadata from an accepted PayApp callback."""
import logging
import sqlite3

METHODS = {
    '1': 'card', '2': 'mobile', '4': 'in_person', '6': 'account_transfer',
    '7': 'virtual_account', '15': 'kakaopay', '16': 'naverpay',
    '17': 'registered_payment', '21': 'smilepay', '22': 'wechatpay',
    '23': 'applepay', '24': 'myaccount', '25': 'tosspay', '26': 'dvpay',
}



def setup(connection):
    # This connection is also used by the ordinary checkout initializers.
    timeout = None
    try:
        timeout = connection.execute('PRAGMA busy_timeout').fetchone()[0]
        connection.execute('PRAGMA busy_timeout=0')
        connection.execute('''CREATE TABLE IF NOT EXISTS payapp_confirmed_methods (
  order_id TEXT PRIMARY KEY NOT NULL,
  payment_number TEXT NOT NULL,
  method TEXT NOT NULL
);''')
    except sqlite3.Error:
        logging.getLogger(__name__).warning('PayApp method schema unavailable')
    finally:
        if timeout is not None:
            try:
                connection.execute(f'PRAGMA busy_timeout={int(timeout)}')
            except sqlite3.Error:
                logging.getLogger(__name__).warning('PayApp method schema timeout restore failed')


def remember(connection, order_id, number, code, event):
    method = METHODS.get(code) if isinstance(code, str) else None
    if method is None or event not in ('4', '10') or (event == '10' and code != '7'):
        return
    try:
        # The original transaction and its notification path have finished.
        # Use this final, separate transaction without waiting behind another writer.
        connection.execute('PRAGMA busy_timeout=0')
        with connection:
            connection.execute("""
                INSERT INTO payapp_confirmed_methods(order_id, payment_number, method)
                SELECT id, payment_number, ? FROM invitation_orders
                WHERE id=? AND payment_number=?
                  AND json_extract(details,'$.payment_method')='payapp'
                ON CONFLICT(order_id) DO NOTHING
            """, (method, order_id, number))
    except sqlite3.Error:
        logging.getLogger(__name__).warning('PayApp method metadata unavailable')


def page_methods(connection, rows):
    if not rows:
        return {}
    try:
        keys = ','.join('?' for _ in rows)
        pairs = connection.execute(
            f'SELECT order_id, payment_number, method FROM payapp_confirmed_methods WHERE order_id IN ({keys})',
            [row['id'] for row in rows])
        return {(order_id, number): method for order_id, number, method in pairs
                if method in METHODS.values()}
    except sqlite3.Error:
        return {}
