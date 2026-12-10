"""Apply the requested replacement to two published invitation variants."""
from copy import deepcopy

import erp_invitation_library as library

ORIGIN = 'https://bellavita-taesan-test.onrender.com'
TARGET = 'https://bellavita1004.shop.blogpay.co.kr/v/g/d4d4F'
ORDER_IDS = {
    '6fbcfe41c5f7a575998c905e0251bd32': 'aaef0f9ced56f89e5adaf1eed94e4f87',
    '8af36864816bd2861abda43d7b77a68e': '58247096a74ff5ebd73b0a9d57f55b93',
}


def apply(root, origin):
    if origin != ORIGIN:
        return
    with library.LOCK:
        data = library.state(root)
        changed = False
        for key, order in ORDER_IDS.items():
            row = data.get(key)
            expected = f'{origin}/i/{order}/99000/order'
            if not row or not library.status(row)['operating']:
                continue
            if not any(link.get('price') == 99000 and link.get('orderUrl') == expected
                       for link in row['links']):
                continue
            try:
                audit = library.relink_order(root, row, (99000, expected, TARGET))
            except (OSError, ValueError):
                continue
            previous = row['revision']
            row.update(revision=previous + 1, updatedAt=library.now().isoformat(),
                       updatedBy='ERP 주문 링크 교체')
            row.setdefault('history', []).append({
                **audit, 'action': 'relink-order', 'previousRevision': previous,
                'revision': row['revision'], 'at': row['updatedAt'], 'by': row['updatedBy'],
                'salesStopped': row['salesStopped'], 'editPath': row.get('editPath'),
            })
            changed = True
        if _relink_price_pair(root, origin, data):
            changed = True
        if changed:
            library.save(root, data)


def _relink_price_pair(root, origin, data):
    """Apply both guarded variants together; leave newer/manual edits untouched."""
    key = '825031a9a1ce74a4a701d8e949f2d9e9'
    row = data.get(key)
    if not row or not library.status(row)['operating'] or row.get('external') or row.get('orderOnly'):
        return False
    checkout = origin + '/i/5130c1834339a8a9f7e3c2378b4766d4'
    store = 'https://bellavita1004.shop.blogpay.co.kr/view/good/'
    requested = ((99000, checkout + '/99000/order', store + 'dvtgB'),
                 (93500, checkout + '/93500/order', store + 'dvth7'))
    current = {}
    for price, expected, target in requested:
        matching = [link.get('orderUrl') for link in row['links'] if link.get('price') == price]
        if len(matching) != 1 or matching[0] not in (expected, target):
            return False
        current[price] = matching[0]
    replacement = deepcopy(row)
    try:
        for price, expected, target in requested:
            if current[price] == target:
                continue
            audit = library.relink_order(root, replacement, (price, expected, target))
            previous = replacement['revision']
            timestamp = library.now().isoformat()
            replacement.update(revision=previous + 1, updatedAt=timestamp,
                               updatedBy='ERP 주문 링크 교체')
            replacement.setdefault('history', []).append({
                **audit, 'action': 'relink-order', 'previousRevision': previous,
                'revision': replacement['revision'], 'at': timestamp,
                'by': replacement['updatedBy'], 'salesStopped': replacement['salesStopped'],
                'editPath': replacement.get('editPath'),
            })
    except (OSError, ValueError):
        return False
    if replacement['revision'] == row['revision']:
        return False
    data[key] = replacement
    return True
