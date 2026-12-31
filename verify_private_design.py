"""Run from the deployed ERP checkout: python -B verify_private_design.py. No HTTP route."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile

PINS = {
    'erp_invitation_render.py': '3d9783c9f2fd7b9133818760f4d034f05a7f2c40',
    'erp_invitation_auto.py': '69b5596f7db909945cc1dec089003f49f516fa84',
    'erp_wedding_photos.py': '2795ec0361b6b330d578e31cda6226f9ef8ea577',
    'wedding_scroll/render.py': 'cb3da4cf0672670a3375c8bfb9dcdffb51300f62',
    'wedding_scroll/sender.py': '0bd32fadc1899b2755c80400caa67138e7e7b417',
    'erp_invitation_assets/wedding-reference.html': '20ffeef49547e98973232cfe5a9f95fe1439788a',
}
def checked_file(path, expected):
    with path.open('rb') as stream:
        digest = hashlib.sha1(b'blob ' + str(os.fstat(stream.fileno()).st_size).encode() + bytes(1))
        for chunk in iter(lambda: stream.read(65536), b''):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError('asset_or_module_mismatch')

def guard(event, args):
    if event.startswith(('socket.', 'sqlite3.connect', 'subprocess.', 'os.system', 'os.exec', 'os.posix_spawn')):
        raise PermissionError('external_io_disabled')

STAGE = 10

def verify():
    global STAGE
    root = Path(__file__).resolve().parent
    for name, sha in PINS.items():
        checked_file(root / name, sha)
    assets = Path(os.environ.get('ERP_WEDDING_SCROLL_ASSETS', root / 'wedding_scroll/assets'))
    STAGE = 11
    checked_file(assets / 'layout.pdf', 'db8e416f11539ade768ebdb443bb6889d8486e51')
    # Admission gate only; an isolated process memory limit is required as well.
    STAGE = 12
    cg = Path('/sys/fs/cgroup')
    if int((cg/'memory.max').read_text()) - int((cg/'memory.current').read_text()) < 320*1024**2:
        STAGE = 13
        raise MemoryError('insufficient_headroom')
    STAGE = 14
    import resource
    resource.setrlimit(resource.RLIMIT_AS,(300*1024**2,300*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU,(20,22))
    import signal
    signal.alarm(30)
    sys.addaudithook(guard)
    STAGE = 15
    from PIL import Image, ImageDraw
    from lxml import html
    STAGE = 16
    import erp_invitation_auto as layout
    import erp_invitation_render as renderer
    values = dict(name='합성 시험', date='2099-01-01', time='13:30', venue='합성 예식장',
                  address='합성 주소', groomName='가상갑', brideName='가상을', groomParents='합성갑측',
                  brideParents='합성을측', groomRelation='아들', brideRelation='딸', sourceUrl='')
    STAGE = 17
    photos={}
    for n,(slot,color) in enumerate(zip(('hero','frame','scrollLeft','scrollRight'),('red','blue','green','purple'))):
        im=Image.new('RGB',(256,384),color)
        ImageDraw.Draw(im).rectangle((20+n*20,50,140+n*20,200),fill='white')
        photos[slot]=im
    with tempfile.TemporaryDirectory() as tmp:
        previous=tempfile.tempdir
        tempfile.tempdir=tmp
        try:
            STAGE = 18
            parts=layout.components(renderer,values,'wedding',photos)
            hero=renderer.data_image(renderer.image_bytes(photos['hero']))
            STAGE = 19
            for role in ('FRAME','SCROLL_LEFT','SCROLL_RIGHT'):
                data=base64.b64decode(parts[role].split(',',1)[1],validate=True)
                with Image.open(io.BytesIO(data)) as image:
                    image.verify()
            if parts['SCROLL_LEFT']==parts['SCROLL_RIGHT']:
                raise ValueError('identical_scrolls')
            for price in (93500,99000):
                STAGE = (20 if price == 93500 else 21)
                raw=renderer.page(values,'wedding',price,'#',parts,hero,'','about:blank',preview=True)
                doc=html.document_fromstring(raw)
                images=set(doc.xpath('//img/@src'))
                if not {hero,parts['FRAME'],parts['SCROLL_LEFT'],parts['SCROLL_RIGHT']} <= images:
                    raise ValueError('missing_image_slot')
                if any(link!='#' for link in doc.xpath('//a[contains(@class,"wreath-promotion")]/@href')):
                    raise ValueError('checkout_enabled')
        finally:
            tempfile.tempdir=previous
    print(json.dumps({'status':'verified','syntheticPhotos':4,'prices':[93500,99000]}))

if __name__=='__main__':
    try:
        verify()
    except Exception as exc:
        print(json.dumps({'status':'not_verified','stageError':type(exc).__name__}))
        sys.exit(STAGE)
