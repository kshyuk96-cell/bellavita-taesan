"""Apply the confirmed Funein portrait to the two published variants."""
import re
import secrets
import tempfile
from pathlib import Path

import erp_invitation_library as library
import erp_invitation_render as render
import erp_memorial_page as memorial

PUBLICATION = '26f35548a3eac63038237f3271794d06'
SOURCE = 'https://funein.com/b/f/3036157/1684664/'
PORTRAIT = 'https://cdn.funein.com/media/portrait/funeral/low/p_f_low_fegles_20261213_075937683192.png'
OLD_FRAME = re.compile(r'<div class="memorial-portrait without-photo">.*?</div></div></div>', re.S)


def apply(worker):
    if worker.origin != 'https://bellavita-taesan-test.onrender.com':
        return
    root = worker.checkout_root
    row = library.state(root).get(PUBLICATION)
    if row and row.get('kind') == 'memorial' and library.status(row)['operating']:
        library.refresh_thumbnail(worker,root,PUBLICATION,'ERP 부고 공유 이미지 갱신',host_override='14기 김인구 대표님')
    with library.LOCK:
        row = library.state(root).get(PUBLICATION)
        if not row or row.get('kind') != 'memorial' or not library.status(row)['operating']:
            return
        if any(event.get('action') == 'memorial-portrait-refresh' for event in row.get('history', [])):
            return
    photo = worker.memorial_portrait(PORTRAIT)
    markup = memorial.portrait_markup(render.data_image(photo)) if photo else ''
    with library.LOCK:
        data = library.state(root)
        row = data.get(PUBLICATION)
        if not row or not library.status(row)['operating']:
            return
        documents = {}
        for price in library.PRICES:
            page = library.current_html(root, row, price)
            if SOURCE not in page:
                return
            updated, count = OLD_FRAME.subn(lambda _: markup, page)
            if count != 1:
                return
            if not photo:
                updated = updated.replace('class="obit-header"', 'class="obit-header text-only"', 1)
                updated = updated.replace('<p class="eyebrow">IN LOVING MEMORY</p>', '', 1)
                updated = updated.replace('</style>', '.obit-header.text-only{padding:22px 24px 24px}.obit-header.text-only .obit-home{margin-bottom:12px}</style>', 1)
            documents[price] = updated
        revision = row['revision'] + 1
        parent = library.base(root) / PUBLICATION
        parent.mkdir(parents=True, exist_ok=True)
        relative = f'{PUBLICATION}/{revision}-portrait-{secrets.token_hex(4)}'
        with tempfile.TemporaryDirectory(prefix='.portrait-', dir=parent) as folder:
            staging = Path(folder)
            for price, page in documents.items():
                (staging / f'{price}.html').write_text(page, encoding='utf-8')
            staging.replace(library.base(root) / relative)
        now = library.now().isoformat()
        row.update(editPath=relative, revision=revision, updatedAt=now, updatedBy='ERP 부고 영정사진 갱신')
        row.setdefault('history', []).append({'action':'memorial-portrait-refresh','revision':revision,'at':now,'editPath':relative})
        library.save(root, data)
