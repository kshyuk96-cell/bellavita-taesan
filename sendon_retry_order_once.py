"""Replay two explicitly authorized template lookup rejections."""
import datetime as dt
import json
import os
import re
import time
from contextlib import closing

import order_sms
import sendon_order_queue as queue

SEOUL = dt.timezone(dt.timedelta(hours=9))
AUDIENCES = {queue.CUSTOMER: 'customer', queue.STAFF: 'staff'}


def log(status, **details):
    print('SENDON_RETRY_ORDER_ONCE '+json.dumps({'status':status, **details}), flush=True)


def normalized_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
        if stamp.tzinfo:
            stamp = stamp.astimezone(SEOUL)
        return stamp.replace(tzinfo=None).isoformat(timespec='minutes')
    except (TypeError, ValueError):
        return None


def settings(env):
    opts = json.loads(env['SENDON_RETRY_ORDER_ONCE'])
    expiry = dt.datetime.fromisoformat(opts['expires_at'])
    now = dt.datetime.now(dt.timezone.utc)
    if expiry.tzinfo is None or not now < expiry <= now + dt.timedelta(minutes=15):
        raise ValueError('expired or invalid authorization')
    if (not re.fullmatch(r'\d{4}', opts['buyer_last4']) or not isinstance(opts['amount'], int)
            or opts['amount'] <= 0 or normalized_time(opts['event_at']) != opts['event_at']):
        raise ValueError('invalid selector')
    dt.date.fromisoformat(opts['created_date'])
    if (not isinstance(opts['title_tokens'], list) or len(opts['title_tokens']) != 2
            or any(not isinstance(token,str) or len(token.strip()) < 2 for token in opts['title_tokens'])):
        raise ValueError('invalid event name')
    return opts


def find_order(db, opts):
    matches = []
    for order_id, state, raw in db.execute(
            '''SELECT id,state,details FROM invitation_orders WHERE substr(created,1,10)=?''',
            (opts['created_date'],)):
        order = json.loads(raw)
        phone = order.get('buyer_phone', '')
        if (not re.fullmatch(r'01[016789][0-9]{7,8}', phone) or not phone.endswith(opts['buyer_last4'])
                or order.get('amount') != opts['amount']
                or not all(part in order.get('title','') for part in opts['title_tokens'])
                or normalized_time(order.get('event_time')) != opts['event_at']):
            continue
        matches.append((order_id, state, phone))
    candidates = []
    for order_id, state, phone in matches:
        rows = jobs(db,order_id)
        if set(rows)==set(AUDIENCES) and all(first_lookup_rejection(row) for row in rows.values()):
            candidates.append((order_id,state,phone))
    if len(candidates) != 1:
        log('failure_matches', orders=len(matches), eligible=len(candidates))
        return None, 'order_not_unique', len(candidates)
    order_id, state, phone = candidates[0]
    if state != 'paid':
        return None, 'order_not_paid', 1
    return (order_id, phone), 'matched', 1


def jobs(db, order_id):
    return {template: (recipient,state,request_id,code,attempts)
            for template,recipient,state,request_id,code,attempts in db.execute(
        '''SELECT template,recipient,state,request_id,result_code,attempts FROM sendon_order_queue
           WHERE order_id=? AND template IN (?,?)''', (order_id, queue.CUSTOMER, queue.STAFF))}


def prepare_retry(db, env):
    if not queue.live_enabled(env) or not queue.activation_time(env):
        log('not_live')
        return None
    opts = settings(env)
    match, result, count = find_order(db, opts)
    if not match:
        log(result, matches=count)
        return None
    order_id, buyer = match
    rows = jobs(db, order_id)
    company = sorted({order_sms.phone(number) for number in env.get('INVITATION_STAFF_NOTIFY_PHONES','').split(',')} - {''})
    if (set(rows) != set(AUDIENCES) or len(company) != 1
            or rows[queue.CUSTOMER][0] != buyer or rows[queue.STAFF][0] != company[0]):
        log('recipient_verification_failed', queue_rows=len(rows), configured_company_phones=len(company))
        return None
    return order_id


def first_lookup_rejection(row):
    _,state,request_id,code,attempts = row
    return state == 'failed' and request_id is None and code == '404' and attempts == 1


def retry(db, order_id, env, *, open_request=None):
    rows = jobs(db,order_id)
    for template in AUDIENCES:
        row = rows[template]
        if first_lookup_rejection(row):
            queue.process(db, order_id, template, retry=True, env=env, open_request=open_request,
                          rejected_recipient=row[0])
    return delivery_status(db, order_id)


def delivery_status(db, order_id):
    return {AUDIENCES[key]:{'state':state,'code':code if re.fullmatch(r'[0-9]{1,5}|[A-Z_]{2,32}', code or '') else None,
                            'attempts':attempts,'provider_receipt':bool(request)}
            for key,(_,state,request,code,attempts) in jobs(db,order_id).items()}


def start(db_factory):
    try:
        with closing(db_factory()) as db:
            order_id = prepare_retry(db, os.environ)
            if order_id is None:
                return
            previous = retry(db, order_id, os.environ)
            log('result', recipients=previous)
        for _ in range(24):
            if not any(row['state'] in ('accepted','queued','sending') for row in previous.values()):
                return
            time.sleep(5)
            with closing(db_factory()) as db:
                current = delivery_status(db, order_id)
            if current != previous:
                log('result', recipients=current)
                previous = current
        log('monitor_timeout', recipients=previous)
    except Exception as error:
        log('error', error=type(error).__name__)
