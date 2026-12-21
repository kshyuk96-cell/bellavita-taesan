"""Fail-closed projection for the legacy wedding left scroll only.

Callers must supply the same-publication component manifest and the authentic
immutable attachment from the publication job. This module never retrieves an
external URL or stores/publishes a replacement. The result is an optional HTML
response projection; the original manifest, order attributes and right image
must not be replaced or republished.
"""
import base64
import hashlib
import io
import re

from PIL import Image, ImageChops

OLD_VERSION = 'wedding-auto-scroll-photo-fallback-v7'
OLD_LABEL = '쌀빛그림화환'
NEW_LABEL = '액자쌀화환'
WEBP = 'data:image/webp;base64,'
PNG = 'data:image/png;base64,'
MAX_ATTACHMENT = 8 * 1024 * 1024
MAX_SCROLL = 8 * 1024 * 1024
MAX_HTML = 24 * 1024 * 1024
MAX_PIXELS = 5_000_000
_SCROLL = re.compile(r'<img class="scroll-render" src="(data:image/webp;base64,[A-Za-z0-9+/=]+)" alt="자동족자로 제작한 웨딩 족자"\s*/?>')


def _result_sender_bounds(pixels, pdf_box):
    """Outward-round a PDF point box and bound it in the matching raster."""
    import math

    box = (math.floor(pdf_box[0] * 2), math.floor(pdf_box[1] * 2),
           math.ceil(pdf_box[2] * 2), math.ceil(pdf_box[3] * 2))
    if not (0 <= box[0] < box[2] <= pixels[0] and 0 <= box[1] < box[3] <= pixels[1]):
        return None
    return box


def _inside(inner, outer):
    return (outer[0] <= inner[0] < inner[2] <= outer[2] and
            outer[1] <= inner[1] < inner[3] <= outer[3])


def _old_image(uri):
    if not isinstance(uri, str) or len(uri) > MAX_SCROLL or not uri.startswith(WEBP):
        return None
    data = base64.b64decode(uri[len(WEBP):], validate=True)
    with Image.open(io.BytesIO(data)) as im:
        if im.format != 'WEBP' or im.width * im.height > MAX_PIXELS:
            return None
        return im.convert('RGB')


def render_known_attachment_pair(attachment, decode_image, renderer):
    """Reproduce the exact historical A3 left renderer from a local upload."""
    import math
    import tempfile
    from pathlib import Path

    import fitz
    import erp_wedding_photos as geometry
    from wedding_scroll import render as scroll

    with fitz.open(scroll.ASSETS / 'layout.pdf') as template:
        page = template[12]  # wedding_scroll.make_scroll: general A3 with photo
        rect = page.rect
        info = page.get_image_info()
        if page.rotation or not info:
            raise ValueError('unrecognized wedding raster geometry')
        photo_rect = fitz.Rect(info[0]['bbox'])
        if not (0 <= photo_rect.x0 < photo_rect.x1 <= rect.width and
                0 <= photo_rect.y0 < photo_rect.y1 <= 800 < 1150 <= rect.height):
            raise ValueError('wedding photo overlaps sender bed')
        # A 2 px (one PDF point at 144 dpi) horizontal antialias margin.
        # The vertical sender bed and independently checked photo stay fixed.
        sender_box = (44, 800, rect.width - 44, 1150)
        photo_box = (photo_rect.x0, photo_rect.y0, photo_rect.x1, photo_rect.y1)
    photo = decode_image(attachment)
    cropped = geometry.automatic_crop(photo, scroll.wedding_photo_size('A3'), centering=(.42, .2))
    with tempfile.TemporaryDirectory(prefix='legacy-wedding-left-') as td:
        folder = Path(td)
        photo_path = folder / 'photo.jpg'
        cropped.save(photo_path, quality=98)

        def image(label):
            scroll.make_scroll(folder, label, wedding_photo=photo_path,
                               message='결혼을 진심으로 축하 드리며 함께 하는 길이\n언제나 행복하고 기쁨이 가득하길 기원합니다')
            with Image.open(folder / 'scroll.png') as rendered:
                return rendered.convert('RGB')

        old_raw = image(OLD_LABEL)
        new_raw = image(NEW_LABEL)
    if old_raw.size != (math.ceil(rect.width * 2), math.ceil(rect.height * 2)):
        raise ValueError('unexpected wedding raster dimensions')
    return (renderer.data_image(renderer.image_bytes(old_raw)), old_raw, new_raw,
            _result_sender_bounds(old_raw.size, sender_box),
            _result_sender_bounds(old_raw.size, photo_box))


def project_left_from_attachment(document, parts, attachment, attachment_digest, render_pair):
    """Use a verified attachment and require byte-exact reproduction of old left."""
    try:
        if not isinstance(parts, dict) or parts.get('renderVersion') != OLD_VERSION:
            return document
        if not isinstance(document, str) or len(document) > MAX_HTML:
            return document
        if not isinstance(attachment, bytes) or not 0 < len(attachment) <= MAX_ATTACHMENT:
            return document
        if not isinstance(attachment_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', attachment_digest):
            return document
        if hashlib.sha256(attachment).hexdigest() != attachment_digest:
            return document
        left_uri, right_uri = parts.get('SCROLL_LEFT'), parts.get('SCROLL_RIGHT')
        if not all(isinstance(v, str) and 0 < len(v) <= MAX_SCROLL for v in (left_uri, right_uri)):
            return document
        if left_uri == right_uri or document.count('<section class="ceremony-details">') != 1:
            return document
        start = document.find('<div class="samples"><figure>')
        end = document.find('</figure></div><span class="action order-action">', start)
        if start < 0 or end < 0:
            return document
        if document.find('<div class="samples"><figure>', start + 1) >= 0:
            return document
        matches = list(_SCROLL.finditer(document, start, end))
        if len(matches) != 2 or (matches[0][1], matches[1][1]) != (left_uri, right_uri):
            return document
        stored_left = _old_image(left_uri)
        if stored_left is None:
            return document
        old_uri, old_raw, new_raw, sender, photo = render_pair(attachment)
        if old_uri != left_uri or old_raw.mode != 'RGB' or new_raw.mode != 'RGB':
            return document
        if not stored_left.size == old_raw.size == new_raw.size:
            return document
        if not sender or not photo or not _inside(sender, (0, 0, *old_raw.size)):
            return document
        if photo[3] > sender[1]:
            return document
        delta = ImageChops.difference(old_raw, new_raw).getbbox()
        if delta is None or not _inside(delta, sender):
            return document
        # Copy only the sender bed; use the *decoded persisted* source outside.
        # PNG is lossless, avoiding fresh WebP changes in any retained pixels.
        revised_left = stored_left.copy()
        revised_left.paste(new_raw.crop(sender), sender)
        blob = io.BytesIO()
        revised_left.save(blob, format='PNG', optimize=False)
        if blob.tell() > MAX_SCROLL * 3 // 4:
            return document
        uri = PNG + base64.b64encode(blob.getvalue()).decode('ascii')
        a, b = matches[0].span(1)
        return document[:a] + uri + document[b:]
    except Exception:
        # Presentation-only compatibility must not break an existing public page.
        return document


def project_eligible_response(status, mime, raw, load_proof):
    """Opt-in adapter; run only after existing public visibility checks.

    load_proof must return (parts, attachment, verified upload digest, render_pair)
    for the already-resolved publication, or None. Never use a caller-supplied
    path or retrieval URL. Integrators must bound/throttle generation or verify
    precomputed owner-authorized variants; no public endpoint is added here.
    """
    if (status != 200 or not mime or not mime.startswith('text/html') or
            not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_HTML):
        return raw
    if b'<section class="ceremony-details">' not in raw or b'<div class="samples"><figure>' not in raw:
        return raw
    try:
        proof = load_proof()
        if proof is None:
            return raw
        original = raw.decode('utf-8')
        projected = project_left_from_attachment(original, *proof)
        return raw if projected is original else projected.encode('utf-8')
    except Exception:
        return raw


# A public request must never render a candidate or read private originals.
# A separate, authorized offline pass can seal one proven projection.
_PIN = re.compile(r'([0-9a-f]{32})/(93500|99000)/([0-9a-f]{64})')
_FINGERPRINT = re.compile(r'[0-9a-f]{64}')
_MAX_SEAL = MAX_SCROLL + 4096


def seal_exact_publication(document, publication_id, price, fingerprint, parts,
                           attachment, attachment_digest, render_pair):
    """Build the one-price variant seal in memory from an exact protected replay."""
    import json
    if (not re.fullmatch(r'[a-f0-9]{32}', publication_id) or price not in (93500, 99000)
            or not _FINGERPRINT.fullmatch(fingerprint)):
        return None
    projected = project_left_from_attachment(document, parts, attachment, attachment_digest, render_pair)
    if projected == document:
        return None
    start = document.index('<div class="samples"><figure>')
    end = document.index('</figure></div><span class="action order-action">', start)
    matches = list(_SCROLL.finditer(document, start, end))
    a, b = matches[0].span(1)
    tail = document[b:]
    if not projected.startswith(document[:a]) or not projected.endswith(tail):
        return None
    replacement = projected[a:len(projected) - len(tail)]
    if not replacement.startswith(PNG) or len(replacement) > MAX_SCROLL:
        return None
    seal = {'publication': publication_id, 'price': price, 'fingerprint': fingerprint,
            'document_sha256': hashlib.sha256(document.encode('utf-8')).hexdigest(),
            'old_left_sha256': hashlib.sha256(matches[0][1].encode('ascii')).hexdigest(),
            'right_sha256': hashlib.sha256(matches[1][1].encode('ascii')).hexdigest(),
            'render_version': OLD_VERSION, 'replacement': replacement}
    return json.dumps(seal, sort_keys=True, ensure_ascii=True, separators=(',', ':')).encode('ascii')


def apply_exact_publication_seal(root, publication_id, filename, status, mime, raw):
    """OFF unless one exact publication/price/seal hash is set by server config."""
    import json
    import os
    from pathlib import Path

    pin = _PIN.fullmatch(os.getenv('ERP_LEGACY_LEFT_PROJECTION', ''))
    if (not pin or pin[1] != publication_id or filename != pin[2] + '.html'
            or status != 200 or not mime or not mime.startswith('text/html')
            or not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_HTML):
        return raw
    try:
        root = Path(root).resolve(strict=True)

        def file_bytes(relative, limit):
            path = root / relative
            resolved = path.resolve(strict=True)
            if resolved != path or not resolved.is_file() or resolved.stat().st_size > limit:
                raise ValueError('unexpected sealed local path')
            with resolved.open('rb') as reader:
                data = reader.read(limit + 1)
            if not data or len(data) > limit:
                raise ValueError('unexpected sealed local length')
            return data

        packaged = file_bytes('legacy-left-variants/' + publication_id + '-' + pin[2] + '.json', _MAX_SEAL)
        if hashlib.sha256(packaged).hexdigest() != pin[3]:
            return raw
        seal = json.loads(packaged)
        if (seal.get('publication') != publication_id or seal.get('price') != int(pin[2])
                or seal.get('render_version') != OLD_VERSION
                or seal.get('document_sha256') != hashlib.sha256(raw).hexdigest()):
            return raw
        publication = json.loads(file_bytes('public/' + publication_id + '/result.json', 500_000))
        if (publication.get('jobId') != publication_id or publication.get('kind') != 'wedding'
                or publication.get('status') != 'done'
                or not _FINGERPRINT.fullmatch(str(seal.get('fingerprint', '')))
                or publication.get('fingerprint') != seal['fingerprint']
                or sum(isinstance(item, dict) and item.get('price') == int(pin[2])
                       for item in publication.get('items', [])) != 1):
            return raw
        replacement = seal.get('replacement', '')
        if (not isinstance(replacement,str) or len(replacement) > MAX_SCROLL
                or not replacement.startswith(PNG)
                or not re.fullmatch(r'[A-Za-z0-9+/=]+', replacement[len(PNG):])):
            return raw
        document = raw.decode('utf-8')
        start = document.index('<div class="samples"><figure>')
        end = document.index('</figure></div><span class="action order-action">', start)
        matches = list(_SCROLL.finditer(document, start, end))
        if len(matches) != 2 or document.find('<div class="samples"><figure>', start + 1) >= 0:
            return raw
        if tuple(hashlib.sha256(m[1].encode('ascii')).hexdigest() for m in matches) != (
                seal.get('old_left_sha256'), seal.get('right_sha256')):
            return raw
        a, b = matches[0].span(1)
        return (document[:a] + replacement + document[b:]).encode('utf-8')
    except Exception:
        return raw
