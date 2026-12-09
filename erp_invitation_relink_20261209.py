"""Apply the requested replacement to two published invitation variants."""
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
        if changed:
            library.save(root, data)
