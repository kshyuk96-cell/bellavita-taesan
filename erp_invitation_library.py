"""Published invitation pairs, lifetime and a shared checkout sales gate.

The manifest switch is atomic: both prices always use the same lifecycle/sales state.
Public reads use stored HTML; no generation or model request runs on a page view.
"""
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit
import erp_manual_blogpay
import own_checkout_pricing
from zoneinfo import ZoneInfo
from lxml import html

SEOUL=ZoneInfo('Asia/Seoul')
LOCK=threading.RLock()
PRICES=(93500,99000)

def now():return dt.datetime.now(dt.timezone.utc)
def base(root):return Path(root)/'erp-invitation-library'
def state(root):
    try:return json.loads((base(root)/'state.json').read_text())
    except FileNotFoundError:return {}
def save(root,data):
    folder=base(root);folder.mkdir(parents=True,exist_ok=True)
    tmp=folder/'state.tmp';tmp.write_text(json.dumps(data,ensure_ascii=False));tmp.replace(folder/'state.json')
def timestamp(value):
    value=dt.datetime.fromisoformat(str(value).replace('Z','+00:00'))
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
def snapshot_date(product):
    """Legacy snapshots use a Korean display date; event_time is the source date."""
    event=product.get('event_time')
    if isinstance(event,str) and event:
        try:
            value=dt.datetime.fromisoformat(event.replace('Z','+00:00'))
            if value.tzinfo:value=value.astimezone(SEOUL)
            return value.date().isoformat()
        except ValueError:pass
    raw=product.get('date')
    if not isinstance(raw,str):return ''
    try:
        if re.fullmatch(r'20\d\d-\d\d-\d\d',raw):return dt.date.fromisoformat(raw).isoformat()
        match=re.fullmatch(r'\s*(20\d\d)년\s*(\d{1,2})월\s*(\d{1,2})일(?:\s*\([월화수목금토일]\))?\s*',raw)
        if match:return dt.date(*map(int,match.groups())).isoformat()
    except ValueError:pass
    return ''

def deadline(kind,created,date):
    if kind=='memorial':return timestamp(created)+dt.timedelta(hours=72)
    return dt.datetime.combine(dt.date.fromisoformat(date)+dt.timedelta(days=1),dt.time(),SEOUL)
def status(row,at=None):
    try:end=deadline(row['kind'],row['createdAt'],row['date']);active=(at or now())<end
    except (KeyError,ValueError,TypeError):end=None;active=False
    deleted=row.get('deleted') is True
    return {'operating':active and not deleted,'operatingUntil':end.isoformat() if end else None,
            'deleted':deleted,'salesStopped':deleted or row.get('salesStopped',False),'saleStatus':('삭제됨' if deleted else '운영 종료' if not active else '판매 중지' if row.get('salesStopped') else '판매 중')}
def register(worker,root,pending=None):
    """Discover successful publications and legacy HTML pairs. Never count previews."""
    with LOCK:
        data=state(root);changed=False
        with worker.db() as c:rows=c.execute("SELECT * FROM jobs WHERE action='publish' AND state='done' ORDER BY created_at").fetchall()
        if pending is not None:rows=[*rows,pending]
        for row in rows:
            try:
                job=json.loads(row['input']);result=json.loads(row['result']);key=result.get('jobId') or (row['public_id'] if 'public_id' in row.keys() else '');v=job['values']
                if not re.fullmatch('[a-f0-9]{32}',key) or len(result.get('items',[]))!=2:continue
                if key in data and data[key].get('deleted'):continue
                if key in data and (data[key].get('orderMode')=='blogpay-manual' or data[key].get('orderRewrites') or data[key].get('orderRewritesByPrice') or all('/i/' in x.get('orderUrl','') for x in data[key]['links'])):continue
                old_row=data.get(key,{})
                folder=worker.root/'public'/key
                if not all((folder/f'{p}.html').is_file() for p in PRICES):continue
                data[key]={'id':key,'kind':job['kind'],'createdAt':result.get('publishedAt') or dt.datetime.fromtimestamp((folder/'result.json').stat().st_mtime,dt.timezone.utc).isoformat(),'date':v.get('date',''),'title':v.get('productPrefix') or v.get('name',''),'folder':str(folder),'links':result['items'],'revision':1,'salesStopped':False,'invitationId':job.get('invitationId',''),'orderMode':job.get('orderMode',''),**old_row};changed=True
                # Earlier ERP publications used BlogPay links. Reuse the approved
                # own-checkout snapshots so every managed pair shares the same gate.
                if job.get('orderMode')!='blogpay-manual' and any('/i/' not in x.get('orderUrl','') for x in result['items']):
                    import erp_local_checkout
                    local_key,links,snapshots=erp_local_checkout.build(root,worker.origin,job)
                    erp_local_checkout.publish(root,local_key,snapshots,key,result['fingerprint'],worker.origin,job['kind']=='wedding',v.get('weddingCrop'))
                    data[key]['orderRewrites']={old['orderUrl']:new['orderUrl'] for old,new in zip(sorted(result['items'],key=lambda x:x['price']),links)}
                    data[key]['links']=[{**old,**new} for old,new in zip(sorted(result['items'],key=lambda x:x['price']),links)]

            except (ValueError,KeyError,TypeError,OSError):continue
        legacy=Path(root)/'invitations'
        if legacy.is_dir():
            for folder in legacy.iterdir():
                key=folder.name
                if not re.fullmatch('[a-f0-9]{32}',key) or key in data:continue
                files=[folder/f'{price}.order.json' for price in PRICES]
                if not all(file.is_file() for file in files):continue
                try:
                    snapshots={price:json.loads((folder/f'{price}.order.json').read_text()) for price in PRICES}
                    if any(not isinstance(v,dict) for v in snapshots.values()):continue
                    urls={price:worker.origin+f'/i/{key}/{price}/order' for price in PRICES}
                    known={link.get('orderUrl') for row in data.values() for link in row.get('links',[])}
                    # Native publications already index their checkout snapshots. Do
                    # not invent a second invitation for those same two products.
                    if any(url in known for url in urls.values()):continue
                    if any(v.get('publicationId') in data for v in snapshots.values() if v.get('publicationId')):continue
                    product=snapshots[93500]
                    date=snapshot_date(product)
                    if not product.get('title') or not re.fullmatch(r'20\d\d-\d\d-\d\d',date):continue
                    dt.date.fromisoformat(date)
                    order_only=not all((folder/f'{price}.html').is_file() for price in PRICES)
                    created=dt.datetime.fromtimestamp(min(file.stat().st_mtime for file in files),dt.timezone.utc).isoformat()
                    links=[{'price':price,'productId':str(snapshots[price].get('number') or 'own:'+key+':'+str(price)),'url':urls[price] if order_only else worker.origin+f'/i/{key}/{price}.html','orderUrl':urls[price],'source':'own-checkout'} for price in PRICES]
                    data[key]={'id':key,'kind':product.get('kind','wedding'),'createdAt':created,'date':date,'title':product.get('title') or '기존 자체 주문서','folder':str(folder),'links':links,'revision':1,'salesStopped':False,'legacy':True,'legacyOrderOnly':order_only,'orderOnly':order_only,'readOnly':order_only,'invitationId':key,'orderMode':'invitation-checkout'};changed=True
                except (OSError,ValueError,TypeError):continue
        if changed:save(root,data)
        return data

def catalog(worker,root):
    data=register(worker,root);items=[{k:v for k,v in row.items() if k not in ('folder','edits')}|status(row) for row in data.values() if not row.get('deleted')]
    items.sort(key=lambda r:r['createdAt'],reverse=True)
    active=[r for r in items if r['operating']]
    return {'items':items,'summary':{'total':len(items),'deleted':sum(row.get('deleted') is True for row in data.values()),'operating':len(active),'links':sum(len(r.get('links',[])) for r in active),'selling':sum(not r['salesStopped'] for r in active),'byKind':{k:sum(r['kind']==k for r in active) for k in ('wedding','event','memorial')},'checkedAt':now().isoformat()}}

def product_status(root,product):
    """Return None for unmanaged products, otherwise the authoritative shared gate."""
    key=product.get('publicationId') or product.get('_libraryKey')
    if not key:return None
    row=state(root).get(key)
    if row:return status(row)
    return None



def current_html(root,row,price):
    if row.get('deleted'):raise ValueError('삭제된 초대장입니다.')
    if row.get('external') or row.get('orderOnly'):raise ValueError('외부 발행 또는 주문서 전용 초대장은 등록된 링크에서 확인하세요. ERP에서 문구·디자인을 직접 수정할 수 없습니다.')
    raw=(base(root)/row['editPath']/f'{price}.html').read_text() if row.get('editPath') else (Path(row['folder'])/f'{price}.html').read_text()
    for old,new in row.get('orderRewrites',{}).items():raw=raw.replace(old,new)
    rewrites=row.get('orderRewritesByPrice',{})
    if isinstance(rewrites,dict):
        selected=rewrites.get(str(price),{})
        if isinstance(selected,dict):
            for old,new in selected.items():raw=raw.replace(old,new)
    if row.get('thumbnailVersion'):
        raw=re.sub(r'(thumbnail\.jpg)(?:\?v=[a-f0-9]+)?',r'\1?v='+row['thumbnailVersion'],raw)
    order_url=next((item.get('orderUrl') for item in row.get('links',[]) if item.get('price')==price),'')
    return own_checkout_pricing.public_product_price(own_checkout_pricing.public_copy(raw,price,order_url,row.get('kind')),root,order_url)
def nodes(tree):
    return tree.xpath('//h1[not(*)]|//h2[not(*)]|//h3[not(*)]|//p[not(*)]')
def detail(root,row):
    if row.get('deleted'):raise ValueError('삭제된 초대장입니다.')
    if row.get('external') or row.get('orderOnly'):return {'id':row['id'],'revision':row['revision'],'title':row['title'],'fields':[],'design':{},'external':row.get('external',False),'orderOnly':row.get('orderOnly',False),'readOnly':True,'links':row['links'],'notice':('기존 자체 주문서입니다. 두 가격의 주문 링크는 그대로 유지합니다. 주문서 전용 항목에는 초대장 디자인 편집을 적용할 수 없습니다.' if row.get('orderOnly') else '외부 발행 링크를 관리 목록에 등록한 초대장입니다. 문구·디자인·상품 판매 상태는 원래 발행 사이트와 블로그페이에서 수정하세요.')}
    tree=html.fromstring(current_html(root,row,93500));other=nodes(html.fromstring(current_html(root,row,99000)))
    return {'id':row['id'],'revision':row['revision'],'title':row['title'],'fields':[{'key':str(i),'text':e.text or ''} for i,e in enumerate(nodes(tree)) if (e.text or '').strip() and i<len(other) and e.text==other[i].text],'design':row.get('design',{})}
def edit_documents(root,row,payload):
    fields=payload.get('fields',{});design=payload.get('design',{})
    if not isinstance(fields,dict) or len(fields)>100 or not isinstance(design,dict):raise ValueError('수정 항목 형식을 확인하세요.')
    for key,value in fields.items():
        if not re.fullmatch(r'\d{1,3}',str(key)) or not isinstance(value,str) or len(value)>1500:raise ValueError('문구 길이와 항목을 확인하세요.')
    styles=[]
    for key,selector in [('background','body'),('color','body'),('accent','h1,h2,h3')]:
        value=design.get(key,'')
        if value:
            if not re.fullmatch(r'#[a-fA-F0-9]{6}',value):raise ValueError('색상 형식을 확인하세요.')
            styles.append(selector+'{'+('background-color' if key=='background' else 'color')+':'+value+'!important}')
    line=design.get('lineHeight','')
    if line!='' and line is not None:
        if not 1.2<=float(line)<=2.2:raise ValueError('줄간격은 1.2~2.2입니다.')
        styles.append('p{line-height:'+str(float(line))+'!important}')
    common={f['key'] for f in detail(root,row)['fields']}
    if not set(fields)<=common:raise ValueError('가격별 고유 문구는 변경할 수 없습니다.')
    docs={}
    for price in PRICES:
        tree=html.fromstring(current_html(root,row,price));elements=nodes(tree)
        for key,value in fields.items():
            if int(key)>=len(elements):raise ValueError('원문이 변경됐습니다. 다시 불러오세요.')
            elements[int(key)].text=value
        for old in tree.xpath('//style[@id="erp-library-design"]'):old.getparent().remove(old)
        style=html.Element('style',id='erp-library-design');style.text=''.join(styles)
        head=tree.find('head')
        if head is not None:head.append(style)
        docs[str(price)]=html.tostring(tree,encoding='unicode',doctype='<!DOCTYPE html>')
    return docs

def relink_values(payload):
    """Validate one explicit, current-shop BlogPay order-link replacement."""
    price=payload.get('price');target=payload.get('orderUrl','');expected=payload.get('expectedOrderUrl','')
    if type(price) is not int or price not in PRICES:raise ValueError('가격은 93,500원 또는 99,000원이어야 합니다.')
    if not isinstance(target,str) or not target or len(target)>1000:raise ValueError('현재 블로그페이 상점의 HTTPS 상품 링크를 입력하세요.')
    shop=os.getenv('BLOGPAY_SHOP_ID','').strip().lower()
    try:host=(urlsplit(target).hostname or '').lower()
    except ValueError:host=''
    if not shop or host!=shop+'.shop.blogpay.co.kr' or not erp_manual_blogpay.order_url(target,shop):
        raise ValueError('현재 블로그페이 상점의 HTTPS 상품 링크를 입력하세요.')
    if not isinstance(expected,str) or not expected or len(expected)>1500:raise ValueError('현재 주문 링크를 다시 확인하세요.')
    return price,expected,target

def same_order_link(current, expected, price):
    """CAS permits only the exact public-domain alias of a native checkout URL."""
    if current == expected:
        return True
    if not isinstance(current,str) or not isinstance(expected,str):
        return False
    origins = '(?:' + re.escape(_OLD_PUBLIC) + '|' + re.escape(_ORDER_PUBLIC) + ')'
    pattern = origins + r'(/i/[a-f0-9]{32}/(93500|99000)/order)'
    left = re.fullmatch(pattern,current)
    right = re.fullmatch(pattern,expected)
    return bool(left and right and left[1] == right[1] and left[2] == str(price))

def relink_replay(row,payload,values):
    """Recognize an exact retry after the first atomic state commit."""
    price,expected,target=values;history=row.get('history') or []
    if not history or payload.get('revision')==row.get('revision'):return False
    last=history[-1]
    links=row.get('links') or []
    selected=[item for item in links if isinstance(item,dict) and item.get('price')==price]
    return (len(selected)==1 and selected[0].get('orderUrl')==target
            and last.get('action')=='relink-order' and last.get('price')==price
            and last.get('previousRevision')==payload.get('revision')
            and same_order_link(last.get('fromOrderUrl'),expected,price) and last.get('toOrderUrl')==target)

def relink_order(root,row,values):
    price,expected,target=values;links=row.get('links')
    if not isinstance(links,list):raise ValueError('발행된 가격별 주문 링크를 찾지 못했습니다.')
    selected=[item for item in links if isinstance(item,dict) and item.get('price')==price]
    if len(selected)!=1:raise ValueError('선택한 가격의 주문 링크를 하나로 확인하지 못했습니다.')
    link=selected[0];current=link.get('orderUrl','')
    if not same_order_link(current,expected,price):raise ValueError('현재 주문 링크가 변경되었습니다. 새로고침하세요.')
    if current==target:raise ValueError('이미 같은 주문 링크로 연결되어 있습니다.')
    if any(item is not link and isinstance(item,dict) and item.get('orderUrl')==target for item in links):
        raise ValueError('다른 가격에 연결된 주문 링크입니다.')
    raw=current_html(root,row,price)
    try:buttons=html.fromstring(raw).xpath('//a[@href=$url]',url=current)
    except (ValueError,TypeError):buttons=[]
    if len(buttons)!=1 or raw.count(current)!=1:raise ValueError('선택한 가격의 주문 버튼을 하나로 확인하지 못했습니다.')
    rewrites=row.setdefault('orderRewritesByPrice',{})
    if not isinstance(rewrites,dict):raise ValueError('기존 주문 링크 변경 이력을 확인해 주세요.')
    selected_rewrites=rewrites.setdefault(str(price),{})
    if not isinstance(selected_rewrites,dict):raise ValueError('가격별 주문 링크 변경 이력을 확인해 주세요.')
    selected_rewrites[current]=target;link['orderUrl']=target
    return {'price':price,'fromOrderUrl':current,'toOrderUrl':target}

def update(root,key,payload,actor):
    with LOCK:
        data=state(root);row=data.get(key)
        if not row:raise ValueError('발행된 초대장을 찾지 못했습니다.')
        action=payload.get('action')
        if row.get('deleted'):
            if action=='delete':return {'id':key,'revision':row['revision'],'replayed':True,**status(row)}
            raise ValueError('삭제된 초대장입니다.')
        if action!='delete' and (row.get('external') or row.get('orderOnly')):raise ValueError('외부 발행 또는 주문서 전용 초대장입니다. 문구·디자인은 원래 발행 사이트에서, 상품 판매 중지는 블로그페이에서 처리하세요.')
        relink=relink_values(payload) if action=='relink-order' else None
        if relink and relink_replay(row,payload,relink):
            return {'id':key,'revision':row['revision'],'replayed':True,'price':relink[0],'orderUrl':relink[2],**status(row)}
        if payload.get('revision')!=row['revision']:raise ValueError('다른 직원이 수정했습니다. 새로고침하세요.')
        if action=='preview':return {'documents':edit_documents(root,row,payload),'revision':row['revision']}
        if action=='sales' and row.get('orderMode')=='blogpay-manual':raise ValueError('수동 연결된 블로그페이 상품입니다. 두 상품의 판매 상태는 블로그페이에서 변경하세요.')
        audit=None;previous_revision=row['revision']
        if action=='delete':
            row.update(deleted=True,deletedAt=now().isoformat(),deletedBy=str(actor)[:160],salesStopped=True)
        elif action=='sales':
            if type(payload.get('stopped')) is not bool:raise ValueError('판매 상태를 확인하세요.')
            row['salesStopped']=payload['stopped']
        elif action=='edit':
            docs=edit_documents(root,row,payload);rev=row['revision']+1;rel=f'{key}/{rev}';folder=base(root)/rel;folder.mkdir(parents=True,exist_ok=False)
            for price,raw in docs.items():(folder/f'{price}.html').write_text(raw)
            row['editPath']=rel;row['design']=payload.get('design',{})
        elif action=='relink-order':audit=relink_order(root,row,relink)
        else:raise ValueError('지원하지 않는 관리 작업입니다.')
        row['revision']+=1;row['updatedAt']=now().isoformat();row['updatedBy']=str(actor)[:160]
        event={'revision':row['revision'],'action':action,'at':row['updatedAt'],'by':row['updatedBy'],'salesStopped':row['salesStopped'],'editPath':row.get('editPath')}
        if audit:event.update(previousRevision=previous_revision,**audit)
        row.setdefault('history',[]).append(event)
        save(root,data)
        result={'id':key,'revision':row['revision'],**status(row)}
        if audit:result.update(price=audit['price'],orderUrl=audit['toOrderUrl'])
        return result

# Only public invitation pages and their own thumbnail; the checkout origin stays fixed.
_OLD_PUBLIC = 'https://bellavita-taesan-test.onrender.com'
_ORDER_PUBLIC = 'https://order.bellavita.kr'


def own_page_base(origin, key, mode, items):
    if (origin != _OLD_PUBLIC or mode == 'blogpay-manual' or
            not isinstance(key,str) or not re.fullmatch('[0-9a-f]{32}', key or '') or not isinstance(items, list) or
            len(items) != 2 or not all(isinstance(i, dict) for i in items)):
        return origin
    for price in PRICES:
        if not any(i.get('price') == price and isinstance(i.get('orderUrl'),str) and re.fullmatch(
                re.escape(origin) + r'/i/[a-f0-9]{32}/' + str(price) + '/order',
                i.get('orderUrl') or '') for i in items):
            return origin
    return _ORDER_PUBLIC


def public_metadata(raw, key, name, row, *, customer_cta=False):
    """Read-only projection after the original publication and expiry checks."""
    if (name not in ('93500.html','99000.html') or row.get('external') or
            row.get('orderOnly') or row.get('deleted') or row.get('id') != key or
            not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key)):
        return raw
    base = ('/i/' if row.get('legacy') else '/erp/i/') + key + '/'
    # Keep img-src 'self' on either public host. Never modify OG or another publication.
    local_src = re.compile(
        r"""(\ssrc\s*=\s*["'])""" + '(?:' + re.escape(_OLD_PUBLIC) + '|' + re.escape(_ORDER_PUBLIC) + ')'
        + '(' + re.escape(base) + r"""(?:hero\.webp|sample\.webp|thumbnail\.jpg|checkout-photo\.webp))(?=[?#"'])""")
    raw = re.sub(r'<img\s[^>]*>', lambda m: local_src.sub(r'\1\2', m[0]), raw, flags=re.I)
    if own_page_base(_OLD_PUBLIC, key, row.get('orderMode'), row.get('links')) != _ORDER_PUBLIC:
        return raw
    page = base + name
    if not any(i.get('price') == int(name[:-5]) and i.get('url') in
               (_OLD_PUBLIC + page, _ORDER_PUBLIC + page) for i in row['links']):
        return raw
    target = next(i['orderUrl'] for i in row['links'] if i['price'] == int(name[:-5]))
    def update(m):
        tag = m[0]
        if tag.lower().startswith('<a '):
            if not customer_cta:
                return tag
            return tag.replace(' href="' + target + '"',
                               ' href="' + _ORDER_PUBLIC + target[len(_OLD_PUBLIC):] + '"')
        attr = 'data-copy'
        path = page
        if tag.lower().startswith('<meta '):
            attr = 'content'
            if re.search(r"""(?:property|name)=["']og:image["']""",tag,re.I):
                path = base + 'thumbnail.jpg'
            elif not re.search(r"""(?:property|name)=["']og:url["']""",tag,re.I):
                return tag
        elif tag.lower().startswith('<link '):
            if not re.search(r"""rel=["']canonical["']""",tag,re.I):
                return tag
            attr = 'href'
        pattern = r'(\s'+attr+r"""=["'])"""+re.escape(_OLD_PUBLIC+path)+r"""(?=[?#"'])"""
        return re.sub(pattern,lambda x:x[1]+_ORDER_PUBLIC+path,tag)
    return re.sub(r'<(?:meta|button|link|a) [^>]+>',update,raw,flags=re.I)


def public(root,key,name,*,customer_cta=False):
    row=state(root).get(key)
    if not row or row.get('external'):return None
    if not status(row)['operating']:return (410,'text/plain; charset=utf-8','운영 기간이 종료된 초대장입니다.'.encode())
    if name in ('93500.html','99000.html'):
        return (200,'text/html; charset=utf-8',public_metadata(current_html(root,row,int(name.split('.')[0])),key,name,row,customer_cta=customer_cta).encode())
    refreshed=row.get('renderRefresh') or {}
    if name in ('sample.webp','thumbnail.jpg') and refreshed.get('assetPath'):
        target=base(root)/refreshed['assetPath']/name
        try:raw=target.read_bytes()
        except OSError:return (404,None,None)
        return (200,'image/jpeg' if name.endswith('.jpg') else 'image/webp',raw)
    return None


def external_url(value):
    if not isinstance(value,str) or len(value)>1500:return False
    try:
        p=urlsplit(value);host=(p.hostname or '').lower()
        return bool(p.scheme=='https' and not p.username and not p.password and not p.fragment and p.port in (None,443) and re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',host) and not host.endswith(('.local','.internal','.localhost')))
    except ValueError:return False

def register_external_pair(root,payload,actor):
    """Index existing external links without changing their pages or products.

    Normal registrations remain an exact two-price pair.  ``legacySingle`` is
    an explicit read-only migration path for a real older invitation that only
    ever had one product; it never invents the missing price.
    """
    kind=payload.get('kind');values=payload.get('values') or {};title=payload.get('title','')
    if not isinstance(values,dict):raise ValueError('초대장 입력값을 확인하세요.')
    date=payload.get('date') or values.get('date','')
    if kind not in ('wedding','event','memorial') or not isinstance(values,dict) or not isinstance(title,str) or not 0<len(title.strip())<=160:raise ValueError('초대장 종류·제목을 확인하세요.')
    try:
        if not isinstance(date,str) or not re.fullmatch(r'20\d\d-\d\d-\d\d',date):raise ValueError()
        dt.date.fromisoformat(date)
    except (ValueError,TypeError):raise ValueError('행사 날짜를 YYYY-MM-DD로 입력하세요.') from None
    items=payload.get('items') or payload.get('links');legacy_single=payload.get('legacySingle') is True
    required_count=1 if legacy_single else 2
    if not isinstance(items,list) or len(items)!=required_count or any(not isinstance(x,dict) for x in items):
        raise ValueError('기존 단일 상품 링크 한 개를 등록하세요.' if legacy_single else '두 가격의 초대장·상품 링크를 함께 등록하세요.')
    prices={x.get('price') for x in items}
    if (legacy_single and (len(prices)!=1 or not prices.issubset(set(PRICES)))) or (not legacy_single and prices!=set(PRICES)):
        raise ValueError('기존 상품 가격은 93,500원 또는 99,000원이어야 합니다.' if legacy_single else '93,500원과 99,000원 초대장을 각각 등록하세요.')
    links=[]
    for item in sorted(items,key=lambda x:x['price']):
        url=item.get('url','');order=item.get('orderUrl','')
        if not external_url(url) or not erp_manual_blogpay.order_url(order,os.getenv('BLOGPAY_SHOP_ID') or None):raise ValueError('공개 HTTPS 초대장 링크와 현재 상점의 블로그페이 상품 링크를 확인하세요.')
        links.append({'price':item['price'],'url':url,'orderUrl':order,'source':'manual-blogpay','verification':'provided-links'})
    if not legacy_single:
        if len({x['url'] for x in links})!=2 or len({x['orderUrl'] for x in links})!=2:raise ValueError('두 가격은 서로 다른 초대장·상품 링크를 사용해야 합니다.')
        if len({urlsplit(x['url']).hostname for x in links})!=1:raise ValueError('두 초대장은 같은 발행 사이트의 링크를 사용하세요.')
    key=hashlib.sha256(json.dumps(links,sort_keys=True).encode()).hexdigest()[:32]
    with LOCK:
        data=state(root)
        if key in data:
            if not data[key].get('external'):raise ValueError('기존 발행 정보와 충돌합니다.')
            return {'id':key,'revision':data[key]['revision'],'replayed':True,**status(data[key])}
        kept={k:str(values[k])[:250] for k in ('name','date','time','venue','address','groomName','brideName','groomParents','brideParents','groomRelation','brideRelation','hostSide') if isinstance(values.get(k),str)}
        created=now().isoformat();row={'id':key,'external':True,'readOnly':True,'orderMode':'blogpay-manual','kind':kind,'createdAt':created,'date':date,'title':title.strip(),'values':kept,'links':links,'revision':1,'salesStopped':False,'updatedAt':created,'updatedBy':str(actor)[:160],**({'legacySingle':True} if legacy_single else {})}
        data[key]=row;save(root,data)
    return {'id':key,'revision':1,'replayed':False,**status(row)}


def refresh_thumbnail(worker,root,key,actor,*,host_override=None):
    """Re-render only the managed thumbnail; keep invitation and checkout URLs stable."""
    with LOCK:
        data=state(root);row=data.get(key)
        if not row or row.get('deleted') or row.get('external') or row.get('orderOnly'):raise ValueError('ERP에서 발행한 초대장만 썸네일을 갱신할 수 있습니다.')
        with worker.db() as db:
            job=db.execute("SELECT input FROM jobs WHERE public_id=? AND action='publish' AND state='done' ORDER BY created_at DESC LIMIT 1",(key,)).fetchone()
        if not job:raise ValueError('발행 원본을 확인할 수 없습니다.')
        source=json.loads(job['input'])
        from erp_invitation_render import thumbnail
        values=source['values']
        if host_override is not None:
            values={**values,'host':host_override}
        raw=thumbnail(values,source['kind']);version=hashlib.sha256(raw).hexdigest()[:16]
        target=(base(root)/row['renderRefresh']['assetPath'] if (row.get('renderRefresh') or {}).get('assetPath') else Path(row['folder']))/'thumbnail.jpg'
        if row.get('thumbnailVersion')==version and target.is_file():
            return {'id':key,'revision':row['revision'],'thumbnailVersion':version}
        if target.is_file() and not target.with_name('thumbnail.previous.jpg').exists():target.with_name('thumbnail.previous.jpg').write_bytes(target.read_bytes())
        temp=target.with_name('thumbnail.refresh.tmp');temp.write_bytes(raw);temp.replace(target)
        row['thumbnailVersion']=version;row['revision']+=1;row['updatedAt']=now().isoformat();row['updatedBy']=str(actor)[:160]
        save(root,data)
        return {'id':key,'revision':row['revision'],'thumbnailVersion':version}


def refresh_memorial(worker,root,key,actor):
    """Refresh the approved memorial rendering without touching product/payment data.

    Both pages and their assets are prepared privately, then one atomic library
    state switch makes the complete version visible at the existing public URLs.
    The original publication manifest/fingerprint and checkout snapshots stay put.
    """
    with LOCK:
        data=state(root);row=data.get(key)
        if (not row or row.get('deleted') or row.get('external') or row.get('readOnly')
                or row.get('orderOnly') or row.get('kind')!='memorial'):
            raise ValueError('ERP에서 발행한 자체 부고 초대장만 새 디자인으로 갱신할 수 있습니다.')
        with worker.db() as db:
            job=db.execute("SELECT input FROM jobs WHERE public_id=? AND action='publish' AND state='done' ORDER BY created_at DESC LIMIT 1",(key,)).fetchone()
        if not job:raise ValueError('발행 원본을 확인할 수 없습니다.')
        source=json.loads(job['input']);original=source.get('values') or {}
        links=row.get('links') or []
        if (source.get('kind')!='memorial' or source.get('orderMode')!='invitation-checkout'
                or len(links)!=2 or {item.get('price') for item in links}!=set(PRICES)
                or any(not isinstance(item.get('url'),str) or not item['url']
                       or not re.fullmatch(re.escape(worker.origin)+r'/i/[a-f0-9]{32}/(?:93500|99000)/order',item.get('orderUrl','')) for item in links)):
            raise ValueError('기존 두 가격의 자체 주문서·초대장 연결을 확인하세요.')
        if not isinstance(original.get('host'),str) or not original['host'].strip():
            raise ValueError('발행 원본의 고객 상주 이름·호칭을 먼저 확인하세요.')
        folder=Path(row['folder']);manifest=(folder/'result.json').read_bytes()
        published=json.loads(manifest)
        if not isinstance(published.get('fingerprint'),str) or not re.fullmatch(r'[a-f0-9]{64}',published['fingerprint']):
            raise ValueError('기존 발행 검증값을 확인할 수 없습니다.')
        # No submit/prepare/products/publish call: parsing only reads the obituary.
        parsed=worker.parse({**source,'requestId':'library-memorial-refresh-'+key,'action':'parse'})
        if not isinstance(parsed,dict) or parsed.get('status')!='done' or not isinstance(parsed.get('values'),dict):
            raise ValueError('원본 부고 정보를 다시 확인하지 못했습니다.')
        fresh=parsed['values'];values={**original,**{k:v for k,v in fresh.items() if v not in ('',None)}}
        for field in ('host','productPrefix','greeting','note'):
            if isinstance(original.get(field),str) and original[field].strip():values[field]=original[field].strip()
        import erp_memorial_invitation
        # Refresh never carries forward old or unrelated mourners' account data.
        values['mournerAccounts']=erp_memorial_invitation.clean_mourner_accounts(fresh.get('mournerAccounts',[]),values['host'])
        if any(not values.get(field) for field in ('name','deceasedName','date','time','venue','address','productPrefix')):
            raise ValueError('원본 부고의 고인·일시·빈소·주소와 상품명 앞부분을 확인하세요.')
        import erp_invitation_render as renderer
        import erp_memorial_auto
        parts=erp_memorial_auto.components(renderer,values)
        image,boxes=erp_memorial_auto.preview_composite(renderer,parts)
        sample=renderer.image_bytes(image);thumbnail=renderer.thumbnail(values,'memorial')
        thumbnail_version=hashlib.sha256(thumbnail).hexdigest()[:16]
        origin=worker.origin+'/erp/i/'+key
        portrait=worker.memorial_portrait(fresh.get('portrait')) if fresh.get('portrait') else b''
        display_values={**values,'portrait':'','_portraitData':renderer.data_image(portrait) if portrait else ''}
        documents={str(item['price'])+'.html':erp_memorial_auto.page(renderer,display_values,item['price'],item['orderUrl'],parts,
                   origin+'/thumbnail.jpg?v='+thumbnail_version,item['url']).encode('utf-8') for item in links}
        assets={'sample.webp':sample,'thumbnail.jpg':thumbnail,
                'reference-components.json':json.dumps(parts,ensure_ascii=False).encode('utf-8'),
                'layout.json':json.dumps(boxes,ensure_ascii=False).encode('utf-8'),
                'render-values.json':json.dumps(values,ensure_ascii=False).encode('utf-8')}
        revision=row['revision']+1
        relative=f'{key}/{revision}-memorial-{secrets.token_hex(4)}'
        parent=base(root)/key;parent.mkdir(parents=True,exist_ok=True)
        previous_assets=(base(root)/(row.get('renderRefresh') or {})['assetPath']
                         if (row.get('renderRefresh') or {}).get('assetPath') else folder)
        with tempfile.TemporaryDirectory(prefix='.memorial-refresh-',dir=parent) as staging:
            staged=Path(staging);backup=staged/'backup';backup.mkdir()
            (backup/'state.json').write_bytes((base(root)/'state.json').read_bytes())
            (backup/'result.json').write_bytes(manifest)
            (backup/'job-input.json').write_text(job['input'],encoding='utf-8')
            for price in PRICES:(backup/f'{price}.html').write_text(current_html(root,row,price),encoding='utf-8')
            for name in ('sample.webp','thumbnail.jpg','reference-components.json','layout.json','render-values.json'):
                if (previous_assets/name).is_file():shutil.copyfile(previous_assets/name,backup/name)
            for name,raw in {**assets,**documents}.items():(staged/name).write_bytes(raw)
            # Nothing points to this folder until all output and backups exist.
            staged.replace(base(root)/relative)
        at=now().isoformat();who=str(actor)[:160]
        row.update(editPath=relative,revision=revision,thumbnailVersion=thumbnail_version,updatedAt=at,updatedBy=who)
        row['renderRefresh']={'kind':'memorial','version':erp_memorial_auto.RENDER_VERSION,'assetPath':relative,
                              'at':at,'actor':who,'originalFingerprint':published['fingerprint'],
                              'inputSha256':hashlib.sha256(job['input'].encode()).hexdigest(),
                              'sampleSha256':hashlib.sha256(sample).hexdigest(),
                              'customer':values['host'],'accountCount':len(values['mournerAccounts'])}
        row.setdefault('history',[]).append({'revision':revision,'action':'refresh-memorial','at':at,'by':who,
                                             'renderVersion':erp_memorial_auto.RENDER_VERSION,'editPath':relative})
        save(root,data)
        return {'id':key,'revision':revision,'renderVersion':erp_memorial_auto.RENDER_VERSION,
                'thumbnailVersion':thumbnail_version,'accountCount':len(values['mournerAccounts']),
                'links':links,'warnings':parsed.get('warnings',[])}



def resolve_key(data,payload):
    key=payload.get('id','')
    if isinstance(key,str) and key in data:return key
    product=payload.get('productId','')
    if not isinstance(product,str) or not product:return key
    match=re.fullmatch(r'(?:own|external):([a-f0-9]{32}):(93500|99000)',product)
    if match and match[1] in data:return match[1]
    candidates=[key for key,row in data.items() if any(str(link.get('productId',''))==product for link in row.get('links',[]))]
    if len(candidates)==1:return candidates[0]
    return ''

def dispatch(handler,method,path,root,worker):
    if path!='/erp/invitations/library':return False
    try:
        if method=='GET':handler.send_json(catalog(worker,root));return True
        if method!='POST':handler.send_json({'error':'허용하지 않는 요청입니다.'},405);return True
        size=int(handler.headers.get('Content-Length','0'))
        if not 0<size<=40000:raise ValueError('요청 크기를 확인하세요.')
        payload=json.loads(handler.rfile.read(size))
        if payload.get('action')=='register-external-pair':
            handler.send_json(register_external_pair(root,payload,payload.get('actor','ERP 직원')));return True
        data=register(worker,root);key=resolve_key(data,payload)
        if payload.get('action')=='refresh-thumbnail':
            handler.send_json(refresh_thumbnail(worker,root,key,payload.get('actor','ERP 직원')));return True
        if payload.get('action')=='refresh-memorial':
            handler.send_json(refresh_memorial(worker,root,key,payload.get('actor','ERP 직원')));return True
        if key not in data:raise ValueError('발행된 초대장을 찾지 못했습니다.')
        if payload.get('action')=='detail':handler.send_json(detail(root,data[key]));return True
        handler.send_json(update(root,key,payload,payload.get('actor','ERP 직원')))
    except (ValueError,KeyError,TypeError,OSError) as e:handler.send_json({'error':str(e)[:240]},409)
    return True
