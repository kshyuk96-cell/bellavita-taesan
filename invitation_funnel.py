"""Private first-party funnel store. Initialize only at collection launch."""
from contextlib import closing
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

PAGE = re.compile(r'/(?:erp/)?i/([0-9a-f]{32})/(93500|99000)\.html')

def pair(path):
    found = PAGE.fullmatch(path)
    return (found[1], int(found[2])) if found else None

def initialize(database):
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS launch(singleton INTEGER PRIMARY KEY CHECK(singleton=1), at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS events(public_id TEXT, price INTEGER, kind TEXT, nonce TEXT, PRIMARY KEY(public_id,price,kind,nonce)) WITHOUT ROWID")
        conn.execute("INSERT OR IGNORE INTO launch VALUES(1,?)",(datetime.now(timezone.utc).isoformat(),))
        return conn.execute("SELECT at FROM launch WHERE singleton=1").fetchone()[0]

def record(database, path, kind, nonce):
    link = pair(path)
    if not link or kind not in ('visit','click') or not re.fullmatch('[0-9a-f]{32}', nonce):
        return False
    try:
        with closing(sqlite3.connect(Path(database).resolve().as_uri()+'?mode=rw',uri=True,timeout=.05)) as conn, conn:
            conn.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?)',(*link,kind,nonce))
        return True
    except (OSError,sqlite3.Error):
        return False

def counters(database, path):
    link = pair(path)
    if not link: return None
    try:
        with closing(sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro',uri=True,timeout=.05)) as conn:
            at, = conn.execute('SELECT at FROM launch WHERE singleton=1').fetchone()
            counts = dict(conn.execute('SELECT kind,count(*) FROM events WHERE public_id=? AND price=? GROUP BY kind',link))
            return dict(startedAt=at, visits=counts.get('visit',0), clicks=counts.get('click',0))
    except (TypeError,OSError,sqlite3.Error):
        return None

def published_pair(key, link):
    from urllib.parse import urlsplit
    if not isinstance(link,dict): return None
    try:
        public = urlsplit(str(link.get('url') or ''))
        order = urlsplit(str(link.get('orderUrl') or ''))
    except ValueError:
        return None
    allowed = {'bellavita-taesan-test.onrender.com', 'order.bellavita.kr'}
    if any(u.scheme!='https' or u.netloc not in allowed for u in (public,order)):
        return None
    page = pair(public.path)
    checkout = re.fullmatch(r'/i/([0-9a-f]{32})/(93500|99000)/order', order.path)
    if not page or not checkout or order.query or order.fragment or page!=(key,link.get('price')) or int(checkout[2])!=page[1]:
        return None
    return (key,page[1]), (checkout[1],page[1])

def public_html(raw, status, mime, method, path, root=None):
    if method != 'GET' or status != 200 or not mime.startswith('text/html') or not pair(path):
        return raw
    try:
        script = Path(__file__).with_name('public-link-events.js').read_bytes()
        attribute = b''
        if root is not None:
            import json
            key,price = pair(path)
            row=json.loads((Path(root)/'erp-invitation-library'/'state.json').read_text()).get(key) or {}
            pairs={item for link in row.get('links',[]) if (item:=published_pair(key,link)) and item[0]==(key,price)}
            if len(pairs)==1 and not row.get('deleted'):
                checkout_id=next(iter(pairs))[1][0]
                attribute=b' data-checkout-id="'+checkout_id.encode('ascii')+b'"'
        return raw.replace(b'</body>', b'<script'+attribute+b'>'+script+b'</script></body>', 1)
    except (OSError,ValueError,TypeError,AttributeError):
        return raw

def receive(handler, method, root):
    from urllib.parse import parse_qs, urlsplit
    import json
    status = 204
    try:
        origin = urlsplit(handler.headers.get('Origin',''))
        size = int(handler.headers.get('Content-Length','0'))
        if (method != 'POST' or origin.scheme != 'https' or origin.netloc != handler.headers.get('Host')
            or handler.headers.get('Sec-Fetch-Site') != 'same-origin'
            or not handler.headers.get('Content-Type','').startswith('application/x-www-form-urlencoded')
            or not 0 < size <= 256):
            raise ValueError
        fields = parse_qs(handler.rfile.read(size).decode('ascii'),strict_parsing=True,max_num_fields=4)
        if set(fields) != {'id','price','kind','nonce'} or any(len(v)!=1 for v in fields.values()):
            raise ValueError
        key,price,kind,nonce=(fields[k][0] for k in ('id','price','kind','nonce'))
        path=f'/i/{key}/{price}.html'
        if not pair(path): raise ValueError
        catalog=json.loads((Path(root)/'erp-invitation-library'/'state.json').read_text())
        if not any(not row.get('deleted') and any(pair(urlsplit(link.get('url','')).path)==pair(path)
                   for link in row.get('links',[])) for row in catalog.values()):
            raise ValueError
        record(Path(root)/'invitation-funnel.sqlite',path,kind,nonce)
    except (ValueError,TypeError,AttributeError,OSError,sqlite3.Error):
        status=400
    handler.send_response(status)
    handler.send_header('Cache-Control','no-store')
    handler.send_header('Content-Length','0')
    handler.end_headers()
