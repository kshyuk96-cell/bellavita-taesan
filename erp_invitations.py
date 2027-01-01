import erp_invitation_library
"""ERP-only async invitation bridge. Add dispatch(self, ...) before existing agent routes.

Existing /jobs, Kakao and payment paths are not changed. This bridge reuses only
verified existing BlogPay products; it never copies, saves or charges a product.
"""
import base64
import calendar
import concurrent.futures
import datetime as dt
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import threading
import time
import warnings
from pathlib import Path
from urllib.parse import urlsplit
from PIL import Image, ImageOps
import erp_invitation_render as render
import erp_invitation_management
import erp_local_checkout
import erp_memorial_invitation
import erp_ai
import erp_manual_blogpay
import own_checkout_pricing

TEMPLATE_HASHES={'seoul.ttf':'7b3e16b8ccd97d903520f87f22ff970d0ab0594231807d0a0b752eb8fcb670f4','event-wreath-catalog.webp': '5a264152394b1d34f847192b3c05ff7d809a4e1e072eff580220e127070d8b25', 'event-v5.css': '852ce3f563c959ed59ee240ec99896434f62bf91e019e14d63ef3ba7927fdfb3', 'rice-wreath-10kg.webp': '6a0e396b644daeaa76ef79aeee3acaa6b9893f24a31aa129fca070b29209c7a7'}

PRICES=(93500,99000)
FIELDS={'name':160,'date':10,'time':5,'venue':180,'address':250,'sourceUrl':1000,'greeting':1200,'note':700,'host':100,'groomName':40,'brideName':40,'groomParents':100,'brideParents':100,'groomRelation':24,'brideRelation':24,'hostSide':8,'logo':1000,'hero':1000,'frame':1000,'scrollLeft':1000,'scrollRight':1000,'congrats':160}
FIELDS.update(erp_memorial_invitation.FIELDS)
FIELDS.update(erp_manual_blogpay.FIELDS)
IMAGE_FIELDS=('logo','hero','frame','scrollLeft','scrollRight')
LOCK=threading.RLock()
ENGINES={}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def safe_https(value):
    try:
        p=urlsplit(value)
        return p.scheme=='https' and p.hostname and not p.username and not p.password and not p.fragment and p.port in (None,443) and '.' in p.hostname and not p.hostname.endswith(('.local','.internal'))
    except (ValueError,TypeError):return False


def clean_values(values):
    import invitation_charmcard
    if not isinstance(values,dict):raise ValueError('입력 항목을 확인하세요.')
    out={}
    for key,limit in FIELDS.items():
        v=values.get(key) or ''
        if not isinstance(v,str) or len(v)>limit:raise ValueError('입력 길이를 확인하세요: '+key)
        out[key]=v.strip()
    for key in ('sourceUrl',*IMAGE_FIELDS):
        value=out[key]
        if value and not (key in IMAGE_FIELDS and re.fullmatch(r'attachment:[a-f0-9]{32}',value)) and not (key=='sourceUrl' and invitation_charmcard.is_card_url(value)) and not safe_https(value):raise ValueError('HTTPS 주소를 확인하세요: '+key)
    erp_manual_blogpay.validate_pair(out)
    out['mournerAccounts']=erp_memorial_invitation.clean_mourner_accounts(values.get('mournerAccounts',[]),out.get('host') or out.get('productPrefix'))
    if out.get('portrait') and not safe_https(out['portrait']):raise ValueError('고인 사진의 공개 HTTPS 주소를 확인하세요.')
    out['hostSide']='bride' if out['hostSide']=='bride' else 'groom'
    out['wreathRestriction']=values.get('wreathRestriction') is True
    out['images']=[u for u in values.get('images',[]) if isinstance(u,str) and (safe_https(u) or re.fullmatch(r'attachment:[a-f0-9]{32}',u))][:20]
    return out


def missing(kind,v):
    keys=['name','date','time','venue','address']+(['deceasedName','productPrefix'] if kind=='memorial' else ['host'] if kind=='event' else ['groomName','brideName','groomParents','brideParents','groomRelation','brideRelation',*IMAGE_FIELDS[1:]])
    return [k for k in keys if not v.get(k)]


def decode_image(raw):
    if not 0<len(raw)<=5*1024*1024:raise ValueError('사진은 5MB 이하로 올려주세요.')
    with warnings.catch_warnings():
        warnings.simplefilter('error',Image.DecompressionBombWarning)
        image=Image.open(io.BytesIO(raw))
        if image.format not in ('JPEG','PNG','WEBP') or image.width*image.height>30_000_000:raise ValueError('지원하는 사진 형식과 크기를 확인하세요.')
        image.load();image=ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((2400,2400))
        return image


class PublicHTTPSConnection(http.client.HTTPSConnection):
    """Pin the checked public IP while retaining the hostname for TLS verification."""
    def connect(self):
        results=socket.getaddrinfo(self.host,self.port,type=socket.SOCK_STREAM)
        ips=list(dict.fromkeys(r[4][0] for r in results))
        if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):raise ValueError('공개 이미지 주소만 사용할 수 있습니다.')
        sock=socket.create_connection((ips[0],self.port),self.timeout)
        try:self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
        except BaseException:sock.close();raise


def download_image(url):
    if not safe_https(url):raise ValueError('공개 HTTPS 사진 주소를 확인하세요.')
    for _ in range(4):
        p=urlsplit(url)
        connection=PublicHTTPSConnection(p.hostname,443,timeout=10,context=ssl.create_default_context())
        try:
            connection.request('GET',(p.path or '/')+('?' + p.query if p.query else ''),headers={'User-Agent':'BellavitaERP/1.0','Accept':'image/*'})
            response=connection.getresponse()
            if response.status in (301,302,303,307,308):
                from urllib.parse import urljoin
                url=urljoin(url,response.getheader('Location',''))
                if not safe_https(url):raise ValueError('사진 이동 주소를 확인하세요.')
                continue
            if response.status!=200:raise ValueError('원본 사진을 읽지 못했습니다. 파일로 첨부해 주세요.')
            return decode_image(response.read(5*1024*1024+1))
        finally:connection.close()
    raise ValueError('사진 주소가 너무 많이 이동합니다.')


class JobCancelled(Exception):
    """Cooperative stop signal; ordinary provider fallbacks must not swallow it."""


class CancellationConflict(Exception):
    def __init__(self,message,result):
        super().__init__(message);self.result=result


class Engine:
    def __init__(self,root,origin,legacy,extract,*,async_jobs=True):
        self.checkout_root=Path(os.getenv('TAESAN_DATA') or root);self.root=Path(root)/'erp-invitations';self.root.mkdir(parents=True,exist_ok=True)
        self.origin=origin.rstrip('/');self.legacy=legacy;self.extract=extract;self.async_jobs=async_jobs
        self.executor=concurrent.futures.ThreadPoolExecutor(max_workers=2,thread_name_prefix='erp-invitation')
        self.active=set()
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, invitation_id TEXT NOT NULL, version INTEGER NOT NULL, action TEXT NOT NULL, hash TEXT NOT NULL, input TEXT NOT NULL, state TEXT NOT NULL, result TEXT, public_id TEXT NOT NULL, created_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS publications(key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS memorial_halls(name TEXT PRIMARY KEY,address TEXT UNIQUE NOT NULL,pin TEXT UNIQUE NOT NULL,embed TEXT NOT NULL,actor TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
            seed_asan_hall(db)
            db.execute('CREATE TABLE IF NOT EXISTS uploads(id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, path TEXT NOT NULL)')
            recover=[r['id'] for r in db.execute("SELECT id FROM jobs WHERE state IN ('queued','running')")]
        erp_invitation_library.register(self,self.checkout_root)
        import erp_invitation_relink_20261209
        erp_invitation_relink_20261209.apply(self.checkout_root,self.origin)
        import erp_memorial_portrait_refresh
        try:
            erp_memorial_portrait_refresh.apply(self)
        except (OSError, ValueError) as error:
            print("ERP memorial portrait refresh failed:",type(error).__name__,flush=True)
        for key in recover:self.schedule(key)

    def db(self):
        db=sqlite3.connect(self.root/'journal.sqlite',timeout=30);db.row_factory=sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL');return db

    def schedule(self,key):
        with LOCK:
            if key in self.active:return
            self.active.add(key)
        if self.async_jobs:self.executor.submit(self.run,key)
        else:self.run(key)

    def check_cancelled(self,key):
        if not key:return
        with self.db() as db:row=db.execute('SELECT state FROM jobs WHERE id=?',(key,)).fetchone()
        if row and row['state']=='cancelled':raise JobCancelled()

    def _quarantine_unpublished(self,row,data):
        """Keep crash leftovers privately without indexing a cancelled native pair."""
        if data.get('action')!='publish' or data.get('orderMode')!='invitation-checkout':return
        local_key=hashlib.sha256(('local-checkout:'+data['invitationId']+':'+str(data['version'])).encode()).hexdigest()[:32]
        folder=self.checkout_root/'invitations'/local_key;owned=[]
        for price in PRICES:
            file=folder/f'{price}.order.json'
            try:product=json.loads(file.read_text(encoding='utf-8'))
            except FileNotFoundError:continue
            if isinstance(product,dict) and product.get('localCheckout') is True and product.get('publicationId')==row['public_id']:owned.append(file)
        if not owned:return
        private=self.root/'private'/row['id']/('cancelled-checkout-'+secrets.token_hex(6));private.mkdir(parents=True,exist_ok=True)
        with erp_invitation_library.LOCK:
            index=erp_invitation_library.state(self.checkout_root);legacy=index.get(local_key)
            if legacy and legacy.get('legacy') and legacy.get('orderOnly'):
                (private/'library-row.json').write_text(json.dumps(legacy,ensure_ascii=False),encoding='utf-8')
                index.pop(local_key);erp_invitation_library.save(self.checkout_root,index)
            for file in owned:file.replace(private/file.name)

    def cancel(self,key,payload=None):
        if not isinstance(key,str) or not re.fullmatch(r'[\w-]{10,100}',key):raise ValueError('중단할 작업 번호를 확인하세요.')
        if payload is None:payload={}
        if not isinstance(payload,dict):raise ValueError('제작 중단 요청을 확인하세요.')
        with LOCK:
            with self.db() as db:row=db.execute('SELECT * FROM jobs WHERE id=?',(key,)).fetchone()
            if not row:return None
            if ('invitationId' in payload and payload['invitationId']!=row['invitation_id']) or ('version' in payload and (type(payload['version']) is not int or payload['version']!=row['version'])):raise ValueError('중단할 초대장과 버전을 확인하세요.')
            if row['state']=='cancelled':return {**json.loads(row['result']),'replayed':True}
            data=json.loads(row['input'])
            # A crash may leave a completed manifest before the final job update.
            # Reconcile it instead of pretending the already-public pair stopped.
            committed=self.recover_publication(row,data)
            if not committed and data['action']=='publish':
                with self.db() as db:published=db.execute('SELECT * FROM publications WHERE key=?',(f"{row['invitation_id']}:{row['version']}",)).fetchone()
                if published:committed=json.loads(published['result'])
            if committed:
                completed=self.finish(row,data,committed,committed=True)
                raise CancellationConflict('이미 발행이 완료되었습니다. 기존 초대장과 주문 링크를 보존했습니다.',completed)
            if row['state'] in ('done','error'):raise CancellationConflict('이미 종료된 제작 작업입니다. 새 작업으로 시작해 주세요.',json.loads(row['result']))
            self._quarantine_unpublished(row,data)
            current=self.get(key) or {};at=dt.datetime.now(dt.timezone.utc).isoformat()
            result={'requestId':key,'status':'cancelled','action':row['action'],'cancelledAt':at,'cancelledBy':str(payload.get('actor') or 'ERP 직원')[:160],'replayed':False,
                    **({'progress':current['progress']} if isinstance(current.get('progress'),dict) else {})}
            with self.db() as db:db.execute("UPDATE jobs SET state='cancelled',result=? WHERE id=? AND state IN ('queued','running')",(json.dumps(result,ensure_ascii=False),key))
            return result

    def submit(self,data):
        if not isinstance(data,dict):raise ValueError('입력 형식 오류')
        key=data.get('requestId','');inv=data.get('invitationId','');version=data.get('version')
        if not re.fullmatch(r'[\w-]{10,100}',key) or not re.fullmatch(r'[\w-]{10,130}',inv) or type(version) is not int or not 0<version<100000:raise ValueError('요청 ID 또는 버전 오류')
        if data.get('action') not in ('parse','preview','publish') or data.get('kind') not in ('event','wedding','memorial') or data.get('orderMode') not in ('blogpay-direct','blogpay-manual','invitation-checkout'):raise ValueError('ERP 주문 경로를 확인하세요.')
        if not isinstance(data.get('source'),str) or not 0<len(data['source'])<=6000 or len(set(re.findall(r'https?://[^\s<>]+',data['source'])))>1:raise ValueError('원본은 6,000자 이하로 입력하세요.')
        data={**data,'values':clean_values(data.get('values',{}))};hashed=digest(data)
        with LOCK,self.db() as db:
            old=db.execute('SELECT hash FROM jobs WHERE id=?',(key,)).fetchone()
            if old and old['hash']!=hashed:raise ValueError('같은 요청 ID의 내용이 다릅니다.')
            if not old:
                pending=db.execute("SELECT id FROM jobs WHERE state IN ('queued','running') AND invitation_id=?",(inv,)).fetchone()
                if pending:raise ValueError('기존 요청 상태를 먼저 확인하세요: '+pending['id'])
                if db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]>=20:raise ValueError('제작 대기 중입니다. 잠시 후 요청하세요.')
                db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?)',(key,inv,version,data['action'],hashed,json.dumps(data,ensure_ascii=False),'queued',None,secrets.token_hex(16),dt.datetime.now(render.SEOUL).isoformat()))
        if not old:self.schedule(key)
        return self.get(key)

    def progress(self,key,step,label,detail='',completedPhotos=None):
        """Persist observed work only; never replace a completed/error job result."""
        if not isinstance(key,str) or not re.fullmatch(r'[\w-]{10,100}',key) or type(step) is not int or not 1<=step<=7:return None
        with self.db() as db:
            row=db.execute('SELECT state,result,created_at FROM jobs WHERE id=?',(key,)).fetchone()
            if row and row['state']=='cancelled':raise JobCancelled()
            if not row or row['state'] not in ('queued','running'):return None
            try:payload=json.loads(row['result'] or '{}')
            except (ValueError,TypeError):payload={}
            if not isinstance(payload,dict):payload={}
            previous=payload.get('progress') if isinstance(payload.get('progress'),dict) else {}
            current={'step':step,'total':7,'label':str(label)[:100],'detail':str(detail)[:240],
                     'totalPhotos':4,'startedAt':previous.get('startedAt') or row['created_at'],
                     'updatedAt':dt.datetime.now(dt.timezone.utc).isoformat()}
            if completedPhotos is not None:
                if type(completedPhotos) is int:current['completedPhotos']=min(4,max(0,completedPhotos))
            elif type(previous.get('completedPhotos')) is int:current['completedPhotos']=previous['completedPhotos']
            payload['progress']=current
            db.execute("UPDATE jobs SET result=? WHERE id=? AND state IN ('queued','running')",(json.dumps(payload,ensure_ascii=False),key))
        return current

    def get(self,key):
        with self.db() as db:row=db.execute('SELECT * FROM jobs WHERE id=?',(key,)).fetchone()
        if not row:return None
        if row['state'] in ('done','error','cancelled'):
            result=json.loads(row['result'])
            kind=json.loads(row['input']).get('kind')
            for item in result.get('items',[]):
                if 'message' in item:
                    item['message']=own_checkout_pricing.public_copy(item['message'],item['price'],item.get('orderUrl'),kind)
            return result
        answer={'requestId':key,'status':'processing','action':row['action']}
        try:progress=json.loads(row['result'] or '{}').get('progress')
        except (ValueError,TypeError,AttributeError):progress=None
        if isinstance(progress,dict) and type(progress.get('step')) is int and 1<=progress['step']<=7:answer['progress']=progress
        return answer

    def upload(self,raw,*,job_key=''):
        image=decode_image(raw);data=render.image_bytes(image);hashed=hashlib.sha256(data).hexdigest()
        with LOCK,self.db() as db:
            if job_key:self.check_cancelled(job_key)
            old=db.execute('SELECT id FROM uploads WHERE digest=?',(hashed,)).fetchone()
            if old:return {'id':old['id']}
            if db.execute('SELECT COUNT(*) FROM uploads').fetchone()[0]>=2000:raise ValueError('첨부 보관 용량을 확인하세요.')
            key=secrets.token_hex(16);folder=self.root/'uploads';folder.mkdir(exist_ok=True)
            path=folder/(key+'.webp');path.write_bytes(data)
            db.execute('INSERT INTO uploads VALUES(?,?,?)',(key,hashed,str(path)))
            return {'id':key}

    def image(self,value):
        if value.startswith('attachment:'):
            key=value.removeprefix('attachment:')
            with self.db() as db:row=db.execute('SELECT path FROM uploads WHERE id=?',(key,)).fetchone()
            if not row:raise ValueError('첨부 사진이 없습니다. 다시 올려주세요.')
            return decode_image(Path(row['path']).read_bytes())
        return download_image(value)

    def memorial_portrait(self, url):
        if not url:
            return b''
        try:
            image=self.image(url)
            if min(image.size)<80:
                return b''
            image.thumbnail((760, 1000))
            return render.image_bytes(image)
        except (ValueError,OSError):
            return b''

    def parse(self,data):
        self.progress(data.get('requestId',''),1,'원본 청첩장 읽기','공개 링크의 행사 정보와 사진 목록을 읽고 있습니다.')
        if data['kind']=='memorial':
            import sys
            manual=data.get('values') or {};target=manual.get('host') or manual.get('productPrefix') or ''
            v,warnings_out=erp_memorial_invitation.extract(data['source'],lambda url:erp_memorial_invitation.fetch_source(url,sys.modules[__name__]),target_mourner=target,account_fetcher=lambda url,fields:erp_memorial_invitation.fetch_source(url,sys.modules[__name__],method='POST',data=fields),portrait_check=self.memorial_portrait)
            for key in ('host','productPrefix'):
                if isinstance(manual.get(key),str) and manual[key].strip():v[key]=manual[key].strip()
            if not manual.get('host') and manual.get('productPrefix'):v['host']=erp_memorial_invitation.normalize_mourner_name(target)
            self.progress(data.get('requestId',''),2,'행사 정보 추출','원본에서 확인한 항목을 정리하고 있습니다.')
            values=clean_values(v);return {'status':'done','values':values,'missing':missing('memorial',values),'warnings':warnings_out}
        # Reuse all five provider parsers. On incomplete/unsupported sources, return
        # only available fields; never drop the original URL or invent relationships.
        source=data['source'];warnings_out=[]
        try:
            event=self.legacy.parse_source(source,self.extract)
            import invitation_charmcard
            if invitation_charmcard.is_card_url(event.get('source','')):
                attachments=[]
                self.progress(data.get('requestId',''),1,'참카드 원본 사진 수집','HTTP 원본 사진을 제작용 첨부로 저장하고 있습니다.',completedPhotos=0)
                for url in event.get('photos',[])[:20]:
                    if not invitation_charmcard.is_image_url(url):continue
                    try:
                        self.check_cancelled(data.get('requestId',''))
                        attachments.append('attachment:'+self.upload(invitation_charmcard.fetch(url,image=True),job_key=data.get('requestId',''))['id'])
                    except (ValueError,OSError):continue
                event={**event,'photos':attachments,'image':next(iter(attachments),'')}
                warnings_out.extend(event.get('warnings') or [])
                if not attachments:warnings_out.append('참카드 원본 사진을 저장하지 못했습니다. 사진을 직접 첨부해 주세요.')
            self.progress(data.get('requestId',''),2,'행사 정보 추출','원본에서 확인한 예식일·장소·혼주 정보를 정리하고 있습니다.')
            when=event.get('when');families=event.get('families') or []
            values={'name':event.get('name',''),'date':when.date().isoformat() if when else '', 'time':when.strftime('%H:%M') if when else '', 'venue':event.get('venue',''),'address':event.get('address',''),'sourceUrl':event.get('source',''),'greeting':event.get('greeting',''),'note':event.get('note',''),'host':event.get('signature','').removesuffix(' 올림'),'hostSide':event.get('host_side',''),'wreathRestriction':event.get('wreath_restriction') is True,'images':event.get('photos') or [],'hero':event.get('image','')}
            for side,family in zip(('groom','bride'),families):
                values.update({side+'Parents':family[0],side+'Relation':family[1],side+'Name':family[2]})
        except (ValueError,OSError):
            self.progress(data.get('requestId',''),2,'행사 정보 추출','확인된 원문에서 누락 항목을 보완하고 있습니다.')
            urls=list(dict.fromkeys(re.findall(r'https://[^\s<>"\]]+',source)))
            url=urls[0].rstrip(').,') if len(urls)==1 else ''
            text=source.replace(url,'') if url else source
            fields=self.extract(text) if text.strip() else {}
            if not isinstance(fields,dict):fields={}
            when=self.legacy.parse_time(fields.get('date',''),required=False)
            values={'name':fields.get('name',''),'date':when.date().isoformat() if when else '', 'time':when.strftime('%H:%M') if when else '', 'venue':fields.get('venue',''),'address':fields.get('address',''),'sourceUrl':url if safe_https(url) else '', 'host':fields.get('signature','').removesuffix(' 올림'),'greeting':fields.get('greeting',''),'note':fields.get('note','')}
            for side in ('groom','bride'):
                for tail in ('Name','Parents','Relation'):values[side+tail]=fields.get(side+'_'+tail.lower(),'')
            warnings_out.append('원본을 모두 읽지 못했습니다. 누락된 항목만 보완해 주세요. 원본 링크는 유지했습니다.')
        values=clean_values(values)
        if data['kind']=='wedding' and data.get('automatic') is True:
            import erp_invitation_auto
            self.progress(data.get('requestId',''),3,'커플 사진 4장 선별','중복·독사진·흑백 사진을 제외하고 있습니다.',completedPhotos=0)
            values,photo_warnings=erp_invitation_auto.select_photos(self,values,progress=lambda done,total:self.progress(data.get('requestId',''),3,'커플 사진 4장 선별',f'{done}/{total}장 확인',completedPhotos=done))
            warnings_out.extend(photo_warnings)
        if data['kind']=='event' and not values['host']:
            labelled=re.search(r'(?:주최(?:\s*측)?|주관)\s*[:：]\s*([^\n.;。]{1,100})',source)
            if labelled:values['host']=labelled.group(1).strip()
        if data['kind']=='wedding' and values['groomName'] and values['brideName']:values['name']=values['groomName']+' '+values['brideName']+' 결혼'
        return {'status':'done','values':values,'missing':missing(data['kind'],values),'warnings':warnings_out}

    def template_check(self,number,client=None):
        if not isinstance(number,str) or not re.fullmatch(r'[0-9]{1,20}',number):raise ValueError('복제 원본 상품 번호를 확인해 주세요.')
        if client is None:
            from blogpay import BlogPay
            client=BlogPay(os.getenv('BLOGPAY_SHOP_ID',''),os.getenv('BLOGPAY_API_TOKEN',''))
            with self.legacy.PRODUCT_LOCK:return self.template_check(number,client)
        row=client.detail(number)
        images=client.image_checksums(row)
        settings=client.settings(row)
        eligible=('쌀빛그림화환' in row.get('goodName','') and str(row.get('isRecommend'))=='0'
                  and str(row.get('isShow'))=='0' and str(row.get('optionState'))=='1'
                  and not row.get('addNormalOption') and bool(images and images[0])
                  and int(row.get('enablePayMethod') or 0)>0)
        fingerprint=digest({'productId':number,'name':row.get('goodName'),'price':row.get('goodPrice'),
                            'settings':settings,'images':[x.hex() if x else None for x in images]})
        return {'productId':number,'name':row.get('goodName',''),'price':int(row.get('goodPrice') or 0),
                'eligible':eligible,'fingerprint':fingerprint,'optionGroups':[x.get('noTitle','') for x in row.get('normalOption') or []],
                'checks':{'notOnMain':str(row.get('isRecommend'))=='0','sourceHidden':str(row.get('isShow'))=='0',
                          'hasImages':bool(images and images[0]),'paymentEnabled':int(row.get('enablePayMethod') or 0)>0}}

    def products(self,title):
        from blogpay import BlogPay
        shop,token=os.getenv('BLOGPAY_SHOP_ID'),os.getenv('BLOGPAY_API_TOKEN')
        if not shop or not token:raise ValueError('기존 블로그페이 서버 연결을 확인하세요.')
        client=BlogPay(shop,token)
        with self.legacy.PRODUCT_LOCK:
            cached=getattr(self,'catalog_cache',None)
            if cached is None or time.monotonic()-getattr(self,'catalog_cached_at',0)>300:
                self.catalog_cache=list(client.products(all_pages=True))
                self.catalog_cached_at=time.monotonic()
            rows=client.existing_products(title,self.catalog_cache)
            if set(rows)!=set(PRICES):
                template=os.getenv('BLOGPAY_INVITATION_TEMPLATE_ID','').strip()
                pinned=os.getenv('BLOGPAY_INVITATION_TEMPLATE_FINGERPRINT','').strip()
                if os.getenv('BLOGPAY_INVITATION_AUTO_CREATE')!='1':
                    raise ValueError('신규 상품 자동 생성은 주소 입력 조건 검증으로 중지되어 있습니다. 이미 등록된 두 가격 상품은 연결할 수 있습니다.')
                if not template or not pinned:
                    raise ValueError('해당 행사명의 두 가격 상품이 없습니다. 검증한 복제 원본 상품 번호를 지정해 주세요.')
                check=self.template_check(template,client)
                if not check['eligible'] or check['fingerprint']!=pinned:raise ValueError('복제 원본 설정이 검증값과 다릅니다. 원본을 다시 확인해 주세요.')
                client.ensure_links(title,self.root,int(template))
                if self.template_check(template,client)['fingerprint']!=pinned:raise ValueError('복제 중 원본 설정이 변경됐습니다. 저장된 상품을 먼저 확인해 주세요.')
                self.catalog_cache=list(client.products(all_pages=True));self.catalog_cached_at=time.monotonic()
                rows=client.existing_products(title,self.catalog_cache)
                if set(rows)!=set(PRICES):raise ValueError('두 가격의 복제 결과를 모두 확인해야 합니다. 기존 복제 원장을 유지합니다.')
            result=[]
            for price in PRICES:
                row=client.detail(rows[price]['goodNum'])
                if int(row.get('goodPrice',0))!=price or client.normalized_title(row.get('goodName',''))!=client.normalized_title(title) or str(row.get('isShow'))!='1' or str(row.get('isSoldout'))!='0' or str(row.get('isRecommend'))!='0':raise ValueError('상품 상세의 이름·가격·판매 상태·메인진열을 확인하세요.')
                snapshot=None
                for attempt in range(2):
                    try:snapshot=self.legacy.checkout.product_snapshot(client,row);break
                    except OSError:
                        if attempt:raise
                if snapshot['price']!=price or snapshot['number']!=str(row['goodNum']):raise ValueError('주문서 상품번호와 가격 불일치')
                result.append({'price':price,'productId':str(row['goodNum']),'orderUrl':client.order_link(row),'verified':True})
        if len({p['productId'] for p in result})!=2 or len({p['orderUrl'] for p in result})!=2:raise ValueError('가격별 서로 다른 두 상품을 확인하세요.')
        return result

    def prepare(self,data):
        v=data['values'];kind=data['kind'];required=missing(kind,v)
        if required:raise ValueError('필요한 항목: '+', '.join(required))
        when,_,_=render.date_words(v)
        if not re.fullmatch(r'20\d\d-\d\d-\d\d',v['date']) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',v['time']):raise ValueError('행사 일시 확인 필요')
        year,month=(when.year+1,1) if when.month==12 else (when.year,when.month+1)
        expires=dt.date(year,month,min(when.day,calendar.monthrange(year,month)[1])).isoformat()
        if dt.datetime.now(render.SEOUL).date().isoformat()>expires:raise ValueError('공유 기간이 지난 행사입니다.')
        # Keep the main card photo unchanged. Frame and scroll derivatives use
        # the shared automatic-scroll face-safe/edge-preserving fallback.
        self.progress(data.get('requestId',''),4,'액자·족자 제작','얼굴 보존 크롭과 세로 액자·배너 정렬을 계산하고 있습니다.')
        photos={}
        for key in IMAGE_FIELDS:
            if v.get(key):
                self.check_cancelled(data.get('requestId',''));photos[key]=self.image(v[key]);self.check_cancelled(data.get('requestId',''))
        import erp_invitation_auto
        if kind=='wedding':
            parts=erp_invitation_auto.components(render,v,kind,photos)
            image,boxes=erp_invitation_auto.preview_composite(render,parts)
        elif kind=='memorial':
            import erp_memorial_auto
            parts=erp_memorial_auto.components(render,v)
            image,boxes=erp_memorial_auto.preview_composite(render,parts)
        else:
            image,boxes=render.composite(v,kind,photos)
            parts=erp_invitation_auto.components(render,v,kind,photos,image)
        local=data.get('orderMode')=='invitation-checkout'
        prices=f'93,500원·{own_checkout_pricing.current_base(99000,kind):,}원' if local else '93,500원·99,000원'
        self.progress(data.get('requestId',''),5,'두 가격 주문서 생성',prices+' 주문서를 준비하고 있습니다.')
        local_key,items,snapshots=erp_local_checkout.build(self.checkout_root,self.origin,data) if local else ('',erp_manual_blogpay.products(v) if data.get('orderMode')=='blogpay-manual' else self.products(render.product_name(v,kind)),{})
        sample=render.image_bytes(image)
        hero=render.image_bytes(photos['hero']) if kind=='wedding' else b''
        if kind=='memorial' and v.get('portrait'):
            hero=self.memorial_portrait(v['portrait'])
        og=render.thumbnail(v,kind)
        hashes={k:hashlib.sha256(render.image_bytes(photo)).hexdigest() for k,photo in photos.items()}
        if kind=='memorial' and hero:hashes['portrait']=hashlib.sha256(hero).hexdigest()
        fingerprint=digest({'values':v,'kind':kind,'items':items,'images':hashes,'orderMode':data.get('orderMode'),**({'renderVersion':getattr(erp_invitation_auto,'RENDER_VERSION','wedding-rules-v2')} if kind=='wedding' else {'renderVersion':erp_memorial_auto.RENDER_VERSION} if kind=='memorial' else {}),**({'orderMode':'invitation-checkout','products':snapshots} if local else {})})
        warnings_out=[]
        if len(set(hashes.values()))<len(hashes):warnings_out.append('원본이 부족한 제작 위치는 같은 커플 사진을 역할별 안전 크롭으로 사용했습니다.')
        if kind=='event' and not photos.get('logo'):warnings_out.append('로고·행사 이미지가 없어 행사명으로 시안을 구성했습니다. 설치 예시를 확인하세요.')
        return {'status':'done','items':items,'fingerprint':fingerprint,'expires':expires,'warnings':warnings_out}, {**({'local-products.json':json.dumps({'key':local_key,'products':snapshots}).encode()} if local else {}),'reference-components.json':json.dumps(parts).encode(),'sample.webp':sample,'hero.webp':hero,'thumbnail.jpg':og,'layout.json':json.dumps(boxes,ensure_ascii=False).encode()}

    def recover_publication(self,row,data):
        """Recover the completed filesystem commit if the process died before journal commit."""
        if data['action']!='publish':return None
        with LOCK:
            self.check_cancelled(row['id'])
            folder=self.root/'public'/row['public_id']
            try:result=json.loads((folder/'result.json').read_text(encoding='utf-8'))
            except FileNotFoundError:return None
            items=result.get('items') or []
            complete=(result.get('status')=='done' and result.get('jobId')==row['public_id']
                      and result.get('fingerprint')==data.get('fingerprint')
                      and len(items)==2 and {i.get('price') for i in items}==set(PRICES)
                      and all((folder/name).is_file() for name in ('93500.html','99000.html','sample.webp','thumbnail.jpg')))
            if not complete:raise ValueError('저장된 발행 결과의 두 가격을 확인해야 합니다. 기존 요청 ID를 유지해 주세요.')
            publication_key=f"{data['invitationId']}:{data['version']}"
            with self.db() as db:
                old=db.execute('SELECT fingerprint FROM publications WHERE key=?',(publication_key,)).fetchone()
                if old and old['fingerprint']!=result['fingerprint']:raise ValueError('발행 원장의 버전이 일치하지 않습니다.')
                db.execute('INSERT OR IGNORE INTO publications VALUES(?,?,?)',(publication_key,result['fingerprint'],json.dumps(result,ensure_ascii=False)))
            return result

    def finish(self,row,data,result,*,committed=False):
        """Terminal result and library registration share the cancellation fence."""
        key=row['id']
        with LOCK:
            self.check_cancelled(key)
            with self.db() as db:current_row=db.execute('SELECT state,result FROM jobs WHERE id=?',(key,)).fetchone()
            if not current_row:return None
            if current_row['state']=='done' or current_row['state']=='error' and not committed:return json.loads(current_row['result'])
            if data['action']=='publish':
                self.progress(key,7,'초대장 관리 등록','발행된 두 링크와 연결 상품을 관리 목록에 등록하고 있습니다.')
                pending={'input':json.dumps(data,ensure_ascii=False),'result':json.dumps(result,ensure_ascii=False),'public_id':row['public_id'],'created_at':row['created_at']}
                erp_invitation_library.register(self,self.checkout_root,pending=pending)
            current=self.get(key) or {};progress=current.get('progress')
            result={**result,'requestId':key,**({'progress':progress} if isinstance(progress,dict) else {})}
            with self.db() as db:db.execute("UPDATE jobs SET state='done',result=? WHERE id=? AND state IN ('queued','running'"+(",'error'" if committed else '')+")",(json.dumps(result,ensure_ascii=False),key))
            return result

    def publish_commit(self,row,data,result,assets):
        """Prepare HTML first; cancel and the final visibility commit are atomic."""
        key=row['id']
        with self.db() as db:previous=db.execute("SELECT * FROM jobs WHERE id=? AND action='preview' AND state='done'",(data.get('previewRequestId'),)).fetchone()
        if not previous or previous['invitation_id']!=data['invitationId'] or previous['version']!=data['version'] or json.loads(previous['result']).get('fingerprint')!=data.get('fingerprint') or result['fingerprint']!=data.get('fingerprint'):raise ValueError('상품 또는 사진이 변경됐습니다. 현재 버전을 다시 미리보기하세요.')
        if not safe_https(self.origin):raise ValueError('고객용 공개 HTTPS 주소를 확인하세요.')
        self.progress(key,6,'초대장 발행','두 가격의 초대장·썸네일·주문 링크를 저장하고 있습니다.')
        origin=self.origin+'/erp/i/'+row['public_id'];documents={};items=[]
        share=origin
        if data.get('orderMode')=='invitation-checkout':
            share=erp_invitation_library.own_page_base(self.origin,row['public_id'],data['orderMode'],result['items'])+'/erp/i/'+row['public_id']
        hero_base = '/erp/i/'+row['public_id'] if data['kind']=='wedding' and share != origin else origin
        values=data['values']
        hall = hall_lookup(self,values.get('venue'),values.get('address')) if data['kind']=='memorial' else None
        if data['kind']=='memorial':
            values={**values,'portrait':origin+'/hero.webp' if assets['hero.webp'] else ''}
        for item in result['items']:
            self.check_cancelled(key)
            price=item['price'];url=share+f'/{price}.html'
            amount=own_checkout_pricing.current_base(price,data['kind']) if data.get('orderMode')=='invitation-checkout' else price
            documents[f'{price}.html']=render.page(values,data['kind'],amount,item['orderUrl'],json.loads(assets['reference-components.json']) if data['kind'] in ('wedding','memorial') else origin+'/sample.webp',hero_base+'/hero.webp' if assets['hero.webp'] else '',share+'/thumbnail.jpg',url)
            if hall:
                documents[f'{price}.html']=mark_hall(documents[f'{price}.html'],hall)
            items.append({**item,'url':url,'message':render.message(data['values'],data['kind'],amount,url)})
        result={**result,'items':items,'kind':data['kind'],'jobId':row['public_id'],'publishedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'thumbnail':share+'/thumbnail.jpg'}
        with LOCK:
            self.check_cancelled(key)
            public=self.root/'public'/row['public_id'];public.mkdir(parents=True,exist_ok=True)
            for name,raw in assets.items():
                if raw:(public/name).write_bytes(raw)
            for name,page in documents.items():(public/name).write_text(page,encoding='utf-8')
            if data.get('orderMode')=='invitation-checkout':
                local=json.loads(assets['local-products.json']);erp_local_checkout.publish(self.checkout_root,local['key'],local['products'],row['public_id'],result['fingerprint'],self.origin,data['kind']=='wedding',data['values'].get('weddingCrop'))
            # Manifest last: a cancelled request never enters this fenced commit.
            temp=public/'result.tmp';temp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8');temp.replace(public/'result.json')
            with self.db() as db:db.execute('INSERT INTO publications VALUES(?,?,?)',(f"{data['invitationId']}:{data['version']}",result['fingerprint'],json.dumps(result,ensure_ascii=False)))
            return self.finish(row,data,result,committed=True)

    def run(self,key):
        try:
            with LOCK,self.db() as db:
                row=db.execute('SELECT * FROM jobs WHERE id=?',(key,)).fetchone()
                if not row or row['state'] not in ('queued','running'):return
                db.execute("UPDATE jobs SET state='running' WHERE id=? AND state IN ('queued','running')",(key,))
            data=json.loads(row['input']);action=data['action']
            recovered=self.recover_publication(row,data)
            if recovered:result=recovered
            elif action=='parse':result=self.parse(data)
            else:
                publication_key=f"{data['invitationId']}:{data['version']}"
                with self.db() as db:published=db.execute('SELECT * FROM publications WHERE key=?',(publication_key,)).fetchone()
                if action=='publish' and published:
                    if published['fingerprint']!=data.get('fingerprint'):raise ValueError('발행 버전이 이미 존재합니다. 내용을 바꾸려면 ERP 보정값을 새 버전으로 저장하세요.')
                    result=json.loads(published['result'])
                else:
                    if data['kind']=='memorial':
                        values=data['values']
                        address=erp_memorial_invitation.repair_installation_address(values['venue'],values['address'])
                        if erp_memorial_invitation.provider_office_address(address):
                            raise ValueError('장례식장 상세주소를 확인해 입력해 주세요.')
                        if address!=values['address']:
                            data={**data,'values':{**values,'address':address}}
                    result,assets=self.prepare(data)
                    with LOCK:
                        self.check_cancelled(key)
                        folder=self.root/'private'/key;folder.mkdir(parents=True,exist_ok=True)
                        for name,raw in assets.items():
                            if raw:(folder/name).write_bytes(raw)
                    if action=='preview':
                        v=data['values'];sample=render.data_image(assets['sample.webp']);hero=render.data_image(assets['hero.webp']) if assets['hero.webp'] else ''
                        if data['kind']=='memorial':v={**v,'portrait':'','_portraitData':hero}
                        page=render.page(v,data['kind'],93500,'#',json.loads(assets['reference-components.json']) if data['kind'] in ('wedding','memorial') else sample,hero,render.data_image(assets['thumbnail.jpg'],'image/jpeg'),'about:blank',preview=True)
                        with LOCK:
                            self.check_cancelled(key)
                            (folder/'preview.html').write_text(page,encoding='utf-8')
                    else:
                        self.publish_commit(row,data,result,assets);return
            self.finish(row,data,result,committed=action=='publish')
        except JobCancelled:
            pass
        except Exception as error:
            import traceback
            frames=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(error.__traceback__)[-6:]]
            print(json.dumps({'event':'ERP_INVITATION_FAILURE','requestId':key,'errorType':type(error).__name__,'frames':frames}),flush=True)
            with LOCK:
                current=self.get(key) or {};progress=current.get('progress')
                result={'requestId':key,'status':'error','error':str(error)[:500] if isinstance(error,ValueError) else '제작 서버 연결 또는 원본 자료를 확인해 주세요.',**({'progress':progress} if isinstance(progress,dict) else {})}
                with self.db() as db:db.execute("UPDATE jobs SET state='error',result=? WHERE id=? AND state IN ('queued','running')",(json.dumps(result,ensure_ascii=False),key))
        finally:
            with LOCK:self.active.discard(key)

    def public(self,key,name,*,customer_cta=False):
        if not re.fullmatch(r'[a-f0-9]{32}',key) or name not in ('93500.html','99000.html','thumbnail.jpg','sample.webp','hero.webp','checkout-photo.webp'):return 404,None,None
        managed=erp_invitation_library.public(self.checkout_root,key,name,customer_cta=customer_cta)
        if managed:return managed
        folder=self.root/'public'/key
        try:result=json.loads((folder/'result.json').read_text())
        except (OSError,ValueError):return 404,None,None
        if not all((folder/required).is_file() for required in ('93500.html','99000.html','sample.webp','thumbnail.jpg')):return 404,None,None
        if dt.datetime.now(render.SEOUL).date().isoformat()>result['expires']:return 410,None,None
        if name=='checkout-photo.webp':
            # Generated from a fixed, already-published local asset, never a caller URL.
            # Both price variants share the cache; immutable checkout snapshots stay intact.
            target=folder/name
            if not target.is_file():
                with LOCK:
                    if not target.is_file():
                        try:
                            import erp_wedding_photos
                            with Image.open(folder/'hero.webp') as source:
                                image=erp_wedding_photos.automatic_crop(source,(1380,915))
                            raw=render.image_bytes(image);temp=target.with_suffix('.tmp');temp.write_bytes(raw);temp.replace(target)
                        except (ValueError,OSError):return 422,'text/plain; charset=utf-8','주문서 사진 원본을 확인해 주세요.'.encode()
        try:raw=(folder/name).read_bytes()
        except OSError:return 404,None,None
        if name.endswith('.html'):
            slot=int(name.split('.')[0])
            order_url=next((item.get('orderUrl') for item in result['items'] if item.get('price')==slot),'')
            kind=result.get('kind')
            if kind not in ('wedding','event','memorial') and own_checkout_pricing.OWN_ORDER.search(order_url or ''):
                with self.db() as db:
                    job=db.execute("SELECT input FROM jobs WHERE public_id=? AND action='publish'",(key,)).fetchone()
                kind=json.loads(job['input']).get('kind') if job else None
            raw=own_checkout_pricing.public_product_price(own_checkout_pricing.public_copy(raw.decode(),slot,order_url,kind),self.root,order_url).encode()
            if result.get('jobId')==key:
                raw=erp_invitation_library.public_metadata(raw.decode(),key,name,{'id':key,'links':result.get('items')},customer_cta=customer_cta).encode()
        return 200,('text/html; charset=utf-8' if name.endswith('.html') else 'image/jpeg' if name.endswith('.jpg') else 'image/webp'),raw


def engine(root,origin,legacy,extract):
    root=Path(os.getenv('ERP_INVITATION_DATA') or root)
    key=str(Path(root).resolve())
    with LOCK:
        if key not in ENGINES:ENGINES[key]=Engine(root,origin,legacy,extract)
        return ENGINES[key]



# Exact template-owned copy from previously published wedding, memorial and event HTML.
_LEGACY_WREATH_COPY = frozenset((
    '쌀빛그림화환', '쌀빛그림화환 안내',
    '쌀빛그림화환은 신랑신부를 위한 웨딩액자 설치 후',
    '쌀빛그림화환은 고인을 추모하는 액자 설치 후',
    '쌀빛그림화환으로 함께해 주시면 감사하겠습니다.',
    '조문의 마음을 쌀빛그림화환으로 전해 주세요.',
    '쌀빛그림화환은 신랑신부를 위한 웨딩액자 설치 후 쌀로 교환하여 혼주님 명의로 도움이 필요한 곳에 쌀을 기부해드리는 친환경 기부화환입니다.',
    '쌀빛그림화환은 설치 후 쌀로 교환하여 주최 측 명의로 도움이 필요한 곳에 기부하는 친환경 기부화환입니다.',
))
_LEGACY_WREATH_ARIA = frozenset((
    '쌀빛그림화환 주문하기', '쌀빛그림화환 안내 및 주문하기',
))
_LEGACY_WREATH_ALT = frozenset((
    '쌀빛그림화환 안내 배너', '두 쌀빛그림화환 설치 예시',
    '덕유산 향적봉 일출과 해바라기 쌀빛그림화환 설치 예시',
    '일반 근조 A3 족자 · 쌀빛그림화환',
))


def normalize_published_wreath_copy(document):
    """Decorate allowlisted brand copy without reserializing persisted page content."""
    if '쌀빛그림화환' not in document:
        return document
    from bisect import bisect_right
    from html.parser import HTMLParser

    # Strip only large, quote-delimited raster data payloads from the parser view.
    # Prefix, quote, newlines and all output bytes remain unchanged. Offsets after
    # a stripped payload are mapped back to the original document before editing.
    chunks, cut_points, deltas = [], [], [0]
    cursor = 0
    mime = re.compile(r'data:image/(?:webp|png|jpeg|gif);base64,')
    raster = re.compile(r'[A-Za-z0-9+/=]{4096,}')
    search_from = 0
    while (position := document.find('data:image/', search_from)) != -1:
        search_from = position + len('data:image/')
        if position < 6 or document[position-6] not in ' \t\f\r\n':
            continue
        prefix = document[position-5:position]
        if prefix not in ("src='", 'src="'):
            continue
        marker = mime.match(document, position)
        if not marker:
            continue
        start = marker.end()
        end = document.find(prefix[-1], start)
        if end < start + 4096 or not raster.fullmatch(document, start, end):
            continue
        chunks.append(document[cursor:start])
        cut_points.append(start - deltas[-1])
        deltas.append(deltas[-1] + end - start)
        cursor = search_from = end
    chunks.append(document[cursor:])
    view = ''.join(chunks) if cut_points else document

    class PromotionCopy(HTMLParser):
        void = frozenset(('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
                          'link', 'meta', 'param', 'source', 'track', 'wbr'))

        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.stack = []
            self.edits = []
            self.offsets = [0, *(m.end() for m in re.finditer('\n', view))]

        def edit(self, start, value):
            end = start + len(value)
            original_start = start + deltas[bisect_right(cut_points, start)]
            original_end = end + deltas[bisect_right(cut_points, end)]
            if document[original_start:original_end] != value:
                raise ValueError('display text offsets do not match stored text')
            self.edits.append((original_start, original_end,
                               value.replace('쌀빛그림화환', '액자쌀화환')))

        def absolute(self):
            line, column = self.getpos()
            return self.offsets[line - 1] + column

        def attribute(self, name, values):
            raw = self.get_starttag_text()
            # Preserve unrelated attributes, whitespace and URLs byte for byte.
            for m in re.finditer(r"""(?:^|\s)""" + name + r"""\s*=\s*(["'])(.*?)\1""", raw):
                if m[2] in values:
                    self.edit(self.absolute() + m.start(2), m[2])
                    break

        def handle_starttag(self, tag, attrs):
            cls = frozenset((dict(attrs).get('class') or '').split())
            parent, parent_cls, _ = self.stack[-1] if self.stack else ('', frozenset(), False)
            own_layout = parent == 'main' or parent == 'article' and {'obituary', 'classic'} <= parent_cls
            root = own_layout and (tag in ('a', 'div') and 'wreath-promotion' in cls or
                                    tag in ('a', 'section') and bool(cls & {'shop', 'products'}))
            promo = root or bool(self.stack and self.stack[-1][2])
            if root:
                self.attribute('aria-label', _LEGACY_WREATH_ARIA)
            if promo and tag == 'img' and (cls & {'sample', 'scroll-render'} or
                                           not cls and parent in ('button', 'section')):
                self.attribute('alt', _LEGACY_WREATH_ALT)
            if tag not in self.void:
                self.stack.append((tag, cls, promo))

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)
            if tag not in self.void:
                self.handle_endtag(tag)

        def handle_endtag(self, tag):
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

        def handle_data(self, data):
            if not self.stack or not self.stack[-1][2]:
                return
            tag, _, _ = self.stack[-1]
            if tag not in ('h2', 'p', 'span'):
                return
            if tag == 'span' and not any('wreath-letter' in cls for _, cls, _ in self.stack):
                return
            if data.strip() in _LEGACY_WREATH_COPY:
                self.edit(self.absolute(), data)

    parser = PromotionCopy()
    try:
        parser.feed(view)
        parser.close()
    except (ValueError, IndexError, AssertionError):
        return document
    if not parser.edits:
        return document
    output = []
    cursor = 0
    for start, end, value in sorted(parser.edits):
        if start < cursor:
            return document
        output.extend((document[cursor:start], value))
        cursor = end
    output.append(document[cursor:])
    return ''.join(output)


def decorate_public_invitation(status, mime, raw):
    # Presentation-only at HTTP read time; persisted publication and order links are unchanged.
    if status != 200 or not mime or not mime.startswith('text/html') or not raw:
        return raw
    try:
        document = raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw
    if 'class="obituary classic"' in document:
        import erp_memorial_page
        document=erp_memorial_page.compact_header(erp_memorial_page.repair_published_directions(document))
    if not re.search(r'<(?:a|section|div)\b[^>]*\bclass\s*=\s*["\'](?:[^"\']*\s)?(?:wreath-promotion|shop|products)(?:\s[^"\']*)?["\']', document):
        return document.encode('utf-8')
    return render.add_rice_gift_dock(normalize_published_wreath_copy(document)).encode('utf-8')


def align_memorial_actions(raw):
    """Keep the original links, copy payload, images and checkout handler."""
    doc = raw.decode('utf-8')
    source = re.search(r'<p class="obit-notice"><a class="text-link" [^>]+>원본 부고장 보기 ↗</a></p>',doc)
    share = re.search(r'<div class="obit-share"><button [^>]+>부고 링크 복사</button><span class="copy-status" [^>]+></span></div>',doc)
    map_action = re.search(r'<a class="btn secondary" href="https://map\.naver\.com/p/search/[^"]+" [^>]+>지도에서 위치 보기 ↗</a>',doc)
    if source and share and map_action and map_action.end()<source.start() and source.end()==share.start():
        actions = '<div class="bv-hall-actions">'+map_action[0]+source[0]+share[0]+'</div>'
        doc = doc[:map_action.start()]+actions+doc[map_action.end():source.start()]+doc[share.end():]
    css = """<style id="bv-memorial-centering">
@media screen {
html{scroll-padding-bottom:calc(84px + env(safe-area-inset-bottom,0px))}
.obituary.classic .bv-hall-actions{display:flex;flex-direction:column;align-items:stretch;gap:10px;max-width:260px;margin:16px auto 0}
.obituary.classic .bv-hall-actions :is(.obit-notice,.obit-share){padding:0;margin:0;text-align:center}
.obituary.classic .bv-hall-actions :is(.btn,.text-link,button.copy),
.obituary.classic iframe + .btn.secondary{box-sizing:border-box;display:flex;align-items:center;justify-content:center;width:100%;max-width:260px;min-height:48px;margin:0 auto;padding:10px 12px;appearance:none;-webkit-appearance:none;border:1px solid #a5b99c;border-radius:10px;background:#dce9cf;color:#244631;cursor:pointer;font:700 16px/1.5 "Noto Sans KR",sans-serif;text-align:center;text-decoration:none;word-break:keep-all}
.obituary.classic .bv-hall-actions .btn.secondary,.obituary.classic iframe + .btn.secondary{background:#fff;border-color:#bacbbd}
.bv-hall-actions .copy-status:empty{display:none}
.bv-hall-actions .copy-status:not(:empty){margin-top:8px}
body .bv-gift-dock{position:fixed;left:0;right:0;top:auto;bottom:0;width:auto;max-width:none;box-sizing:border-box;transform:none;margin:0;padding:8px 16px;padding-inline:max(16px,env(safe-area-inset-left,0px),env(safe-area-inset-right,0px));padding-bottom:calc(8px + env(safe-area-inset-bottom,0px))}
body .bv-gift-dock:not([hidden]){display:flex;justify-content:center}
body .bv-gift-dock>a{box-sizing:border-box;flex:0 1 460px;width:100%;max-width:460px;min-width:0;margin:0;transform:none}
body .public-page{padding-bottom:calc(80px + env(safe-area-inset-bottom,0px))}
}
</style>"""
    return doc.replace('</head>',css+'</head>',1).encode('utf-8')


# Only single-place Google Share embeds with an explicit Korean place label.
_HALL_PIN = re.compile(
    r'https://www\.google\.com/maps/embed\?pb=!1m5!3m3!1m2!1s'
    r'(0x[0-9a-f]{1,16}%3A0x[0-9a-f]{1,16})!2z([A-Za-z0-9_-]{4,360})'
    r'!5e0!3m2!1sko!2skr!4v[0-9]{13}!5m2!1sko!2skr')
_HALL_ADDRESS = re.compile(r'[가-힣]{2,10} (?:[가-힣0-9]+ ){1,4}[가-힣0-9.·]+(?:대로|로|길) [0-9]{1,5}(?:-[0-9]{1,5})?')
_HALL_NAME = re.compile(r'[가-힣A-Za-z0-9 ()·.-]{2,75}(?:장례식장|장례문화원|장례문화센터|추모관)')
_HALL_SLOT = '<!--verified-hall-map-v1-->'


def hall_pin(name, address, url):
    if not all(isinstance(v,str) and v == ' '.join(v.split()) for v in (name,address,url)):
        raise ValueError
    match = _HALL_PIN.fullmatch(url)
    if not match or not _HALL_NAME.fullmatch(name) or not _HALL_ADDRESS.fullmatch(address):
        raise ValueError
    label = match[2]
    if base64.urlsafe_b64encode(name.encode()).decode().rstrip('=') != label:
        raise ValueError
    return match[1]


def seed_asan_hall(db):
    # Initial public place, verified on the existing published pair. Never overwrite another registration.
    name = '서울아산병원 장례식장'
    road = '서울 송파구 올림픽로43길 88'
    url = 'https://www.google.com/maps/embed?pb=!1m5!3m3!1m2!1s0x357ca56a3f5c178f%3A0x1fe3aee41305f258!2z7ISc7Jq47JWE7IKw67OR7JuQIOyepeuhgOyLneyepQ!5e0!3m2!1sko!2skr!4v1798081298817!5m2!1sko!2skr'
    pin = hall_pin(name, road, url)
    db.execute('INSERT OR IGNORE INTO memorial_halls(name,address,pin,embed,actor) VALUES(?,?,?,?,?)',
               (name,road,pin,url,'verified-place-migration-4b92e59f'))


def hall_admin(handler, method, worker, token):
    # The general automation and bridge tokens cannot maintain the registry.
    if not token or not hmac.compare_digest(handler.headers.get('Authorization',''), 'Bearer '+token):
        handler.send_json({'error':'ERP 전용 인증 필요'},403)
        return True
    try:
        with worker.db() as db:
            if method == 'GET':
                rows = db.execute('SELECT name,address FROM memorial_halls ORDER BY name').fetchall()
                handler.send_json({'items':[dict(r) for r in rows]})
                return True
            if method != 'POST':
                handler.send_json({'error':'지원하지 않는 요청'},405)
                return True
            size = int(handler.headers.get('Content-Length','0'))
            if not 0 < size <= 4096:
                raise ValueError
            data = json.loads(handler.rfile.read(size))
            if data['checked'] is not True or not re.fullmatch('[0-9a-f]{64}',data['actor']):
                raise ValueError
            name,address,url = data['name'],data['address'],data['embed']
            pin = hall_pin(name,address,url)
            db.execute('INSERT INTO memorial_halls(name,address,pin,embed,actor) VALUES(?,?,?,?,?)',
                       (name,address,pin,url,data['actor']))
        handler.send_json({'registered':True},201)
    except sqlite3.IntegrityError:
        handler.send_json({'error':'중복 시설'},409)
    except (KeyError,TypeError,ValueError):
        handler.send_json({'error':'시설 또는 지도 형식 오류'},422)
    except sqlite3.Error:
        handler.send_json({'error':'등록 상태 미확인'},503)
    return True


def hall_lookup(worker, venue, address):
    if not isinstance(venue,str) or not isinstance(address,str):
        return None
    name = re.sub(r' (?:특)?[0-9]{1,4}호실$', '', venue)
    try:
        with worker.db() as db:
            rows = db.execute('SELECT * FROM memorial_halls WHERE name=? AND address=?',
                              (name,address)).fetchall()
        if len(rows)==1 and hall_pin(name,address,rows[0]['embed'])==rows[0]['pin']:
            return rows[0]['embed']
    except (ValueError,sqlite3.Error):
        pass
    return None


def mark_hall(document, url):
    if not url or document.count('<div class="map-card">') != 1:
        return document
    return document.replace('<div class="map-card">',_HALL_SLOT+'<div class="map-card">',1)


def show_hall(worker, status, mime, raw):
    if status!=200 or not mime or not mime.startswith('text/html') or not raw:
        return raw,''
    if raw.count(_HALL_SLOT.encode())>1 or b'<iframe' in raw.lower() or b'<article class="obituary classic">' not in raw:
        return raw,''
    try:
        document = raw.decode()
    except UnicodeError:
        return raw,''
    matches = list(re.finditer(r'<h3>오시는 길</h3><strong>([^<]{1,100})</strong>'
                      r'<p class="muted preserve-lines">([^<]{1,150})</p>'
                      + '(?P<slot>(?:'+re.escape(_HALL_SLOT)+')?)' +
                      r'<div class="map-card"><span aria-hidden="true">⌖</span><p>\2</p>'
                      r'(?=<a class="btn secondary" href="https://map\.naver\.com/p/search/)',document))
    if len(matches)!=1:
        return raw,''
    match=matches[0]
    if document.count(_HALL_SLOT) != int(bool(match['slot'])):
        return raw,''
    url = hall_lookup(worker,match[1],match[2])
    if not url:
        return raw,''
    frame = ('<div><iframe title="장례식장 위치" src="'+url+'" referrerpolicy="no-referrer" '
             'loading="lazy" style="display:block;width:100%;height:280px;border:0;'
             'border-radius:12px;margin:12px 0"></iframe>')
    start = match.start('slot')
    return (document[:start]+frame+document[match.end():]).encode(), '; frame-src https://www.google.com/maps/embed'


def decorate_verified_venue(key, name, status, mime, raw):
    """Only the matched published pair. Keep the saved HTML and directions link intact."""
    if (status != 200 or not mime or not mime.startswith('text/html') or not raw
            or name not in ('93500.html', '99000.html')
            or hashlib.sha256(key.encode('ascii')).hexdigest() !=
            '7c0c92da4849c42907e0a2ebe3931c59758489356b29f264f04272d3dcf96315'):
        return raw, ''
    heading = ('<h3>오시는 길</h3><strong>서울아산병원 장례식장 4호실</strong>'
               '<p class="muted preserve-lines">서울 송파구 올림픽로43길 88</p>')
    card = ('<div class="map-card"><span aria-hidden="true">⌖</span>'
            '<p>서울 송파구 올림픽로43길 88</p>')
    anchor = '<a class="btn secondary" href="https://map.naver.com/p/search/'
    before = (heading + card + anchor).encode()
    if b'<article class="obituary classic">' not in raw or raw.count(before) != 1 or b'<iframe' in raw.lower():
        return raw, ''
    frame = ('<div><iframe title="서울아산병원 장례식장 위치" '
             'src="https://www.google.com/maps/embed?pb=!1m5!3m3!1m2!1s0x357ca56a3f5c178f%3A0x1fe3aee41305f258!2z7ISc7Jq47JWE7IKw67OR7JuQIOyepeuhgOyLneyepQ!5e0!3m2!1sko!2skr!4v1798081298817!5m2!1sko!2skr" '
             'referrerpolicy="no-referrer" loading="lazy" '
             'style="display:block;width:100%;height:280px;border:0;border-radius:12px;margin:12px 0"></iframe>')
    return raw.replace(before, (heading + frame + anchor).encode(), 1), '; frame-src https://www.google.com/maps/embed'


def same_wedding_own_product_redirect(worker, name):
    """One approved wedding and exact own-checkout price pair; no manifest writes."""
    if name not in ('93500.html', '99000.html'):
        return None
    if dt.datetime.now(render.SEOUL).date() > dt.date(2027, 1, 9):
        return None
    old_key = '825031a9a1ce74a4a701d8e949f2d9e9'
    target_key = 'c10012f36769ece9869e39da3dd9ba8c'
    checkout_key = '34176ac8d4dc70432cee847321f50ba3'
    try:
        manifest = erp_invitation_library.state(worker.checkout_root)
        old, target = manifest.get(old_key), manifest.get(target_key)
        if not old or old.get('id') != old_key or old.get('kind') != 'wedding' or old.get('external'):
            return None
        if (not target or target.get('id') != target_key or target.get('kind') != 'wedding'
                or target.get('date') != '2027-01-09' or target.get('external') or target.get('orderOnly')
                or not erp_invitation_library.status(target)['operating']
                or erp_invitation_library.status(target)['salesStopped']):
            return None
        links = target.get('links', [])
        if len(links) != 2:
            return None
        for price in (93500, 99000):
            expected_order = f'{worker.origin}/i/{checkout_key}/{price}/order'
            price_links = [v for v in links if v.get('price') == price]
            if len(price_links) != 1 or price_links[0].get('orderUrl') != expected_order:
                return None
            page_code, _, page = worker.public(target_key, f'{price}.html')
            if page_code != 200 or not page:
                return None
            hrefs = erp_invitation_library.html.fromstring(page).xpath('//a/@href')
            if hrefs.count(expected_order) != 1:
                return None
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    return f'/erp/i/{target_key}/{name}'


def letterb_source_review(handler, method, gallery=False):
    """Read visible public fields for staff review without creating a job or draft."""
    if method != 'POST':
        handler.send_json({'error': 'POST 요청이 필요합니다.'}, 405)
        return
    if os.getenv('LETTERB_RENDER_ENABLED') != '1':
        handler.send_json({'error': '공개 원본 검토가 비활성 상태입니다.'}, 503)
        return
    try:
        length = int(handler.headers.get('Content-Length', '0'))
        if not 0 < length <= 512:
            raise ValueError()
        body = json.loads(handler.rfile.read(length))
        source = body.get('source') if isinstance(body, dict) else None
        if not isinstance(source, str) or not re.fullmatch(r'https://letterb\.barunsoncard\.com/inv-[A-Za-z0-9_-]{1,64}/?', source):
            raise ValueError()
    except (TypeError, ValueError):
        handler.send_json({'error': '레터비 공개 청첩장 주소를 확인하세요.'}, 400)
        return
    peer = re.fullmatch(r'([a-z0-9][a-z0-9-]{0,62}):([1-9][0-9]{0,4})', os.getenv('LETTERB_RENDER_HOSTPORT', ''))
    token = os.getenv('LETTERB_RENDER_TOKEN', '')
    if not peer or int(peer[2]) > 65535 or not re.fullmatch(r'[!-~]{32,512}', token):
        handler.send_json({'error': '내부 검토 연결 준비가 필요합니다.'}, 503)
        return
    conn = http.client.HTTPConnection(peer[1], int(peer[2]), timeout=10 if gallery else 5)
    try:
        conn.request('POST', '/v1/public-gallery' if gallery else '/v1/public-fields', json.dumps({'url':source, **({'contract':'family-v1'} if body.get('contract')=='family-v1' else {})}), {
            'Content-Type':'application/json', 'Authorization':'Bearer '+token})
        response = conn.getresponse()
        if response.status != 200 or response.getheader('Content-Type','').split(';')[0] != 'application/json':
            raise ValueError()
        limit = 30000 if gallery else 8192
        raw = response.read(limit+1)
        if len(raw) > limit:
            raise ValueError()
        data = json.loads(raw)
        if gallery:
            urls=data.get('urls') if isinstance(data,dict) else None
            if not isinstance(urls,list) or not 4<=len(urls)<=24 or data.get('source')!=source or data.get('contract')!='visible-enlargement-v1':
                raise ValueError()
            if not all(isinstance(u,str) and len(u)<=1000 and re.fullmatch(r'https://cdn-letterb\.barunsoncard\.com/[^\s#\\]+',u) for u in urls) or len(set(urls))!=len(urls):
                raise ValueError()
            handler.send_json({'source':source,'urls':urls,'contract':'visible-enlargement-v1'})
            return
        fields = data.get('fields') if isinstance(data,dict) else None
        if not isinstance(fields,dict) or not ({'groom','bride','when','venue','address'} <= set(fields) <= ({'groom','bride','when','venue','address','name','groomParents','brideParents','groomRelation','brideRelation'} if body.get('contract')=='family-v1' else {'groom','bride','when','venue','address'})) or data.get('reviewRequired') is not True:
            raise ValueError()
        if not all(isinstance(v,str) and v.strip() and len(v)<=180 and not re.search(r'[<>\x00-\x1f]',v) for v in fields.values()):
            raise ValueError()
    except (OSError, ValueError, http.client.HTTPException):
        handler.send_json({'error': '공개 정보 대조가 필요합니다.'}, 502)
        return
    finally:
        conn.close()
    handler.send_json({'reviewRequired':True,'fields':fields})


def dispatch(handler,method,path,root,origin,legacy,extract):
    """Return True when consumed. Invoke before existing do_GET/do_POST routes."""
    from invitation_funnel import public_html, receive
    if path=='/erp/invitation-events':
        receive(handler,method,root)
        return True
    legacy_page=re.fullmatch(r'/i/([a-f0-9]{32})/(93500\.html|99000\.html)',path)
    if legacy_page and method in ('GET','HEAD'):
        worker=engine(root,origin,legacy,extract);reply=erp_invitation_library.public(root,*legacy_page.groups(),customer_cta=True)
        if reply:
            status,mime,raw=reply;raw=decorate_public_invitation(status,mime,raw)
            raw, frame_policy = show_hall(worker,status,mime,raw)
            raw=public_html(raw,status,mime,method,path,root)
            handler.send_response(status);handler.send_header('Content-Type',mime);handler.send_header('Cache-Control','no-store');handler.send_header('Content-Length',str(len(raw)));handler.end_headers()
            if method!='HEAD':handler.wfile.write(raw)
            return True
    if not path.startswith(('/erp/invitations/','/erp/i/','/erp/ai/')):return False
    public=re.fullmatch(r'/erp/i/([a-f0-9]{32})/(93500\.html|99000\.html|thumbnail\.jpg|sample\.webp|hero\.webp|checkout-photo\.webp)',path)
    if public and method in ('GET','HEAD'):
        worker=engine(root,origin,legacy,extract)
        key,name=public.groups()
        status,mime,raw=worker.public(key,name,customer_cta=True)
        if (status == 410 and key == '825031a9a1ce74a4a701d8e949f2d9e9'
                and name == '99000.html'
                and worker.origin == 'https://bellavita-taesan-test.onrender.com'):
            redirect = same_wedding_own_product_redirect(worker, name)
            if redirect:
                handler.send_response(302)
                handler.send_header('Location', redirect)
                handler.send_header('Cache-Control', 'no-store')
                handler.send_header('Referrer-Policy', 'no-referrer')
                handler.send_header('Content-Length','0')
                handler.end_headers()
                return True
        raw=decorate_public_invitation(status,mime,raw)
        raw, frame_policy = decorate_verified_venue(key, name, status, mime, raw)
        if frame_policy:
            raw = align_memorial_actions(raw)
        if (status == 200 and name in ('93500.html','99000.html') and raw
                and hashlib.sha256(key.encode('ascii')).hexdigest() ==
                '7c0c92da4849c42907e0a2ebe3931c59758489356b29f264f04272d3dcf96315'
                and b'class="wreath-promotion memorial-promotion"' in raw):
            from erp_memorial_auto import LEGACY_LETTER, MEMORIAL_LETTER
            if raw.count(LEGACY_LETTER.encode()) == 1:
                raw = raw.replace(LEGACY_LETTER.encode(), MEMORIAL_LETTER.encode(), 1)
        if not frame_policy and name in ('93500.html','99000.html'):
            raw, frame_policy = show_hall(worker,status,mime,raw)
            if frame_policy:
                raw = align_memorial_actions(raw)
        raw=public_html(raw,status,mime or '',method,path,root)
        handler.send_response(status);handler.send_header('Cache-Control','no-store')
        handler.send_header('Content-Security-Policy',"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'" + frame_policy);handler.send_header('X-Content-Type-Options','nosniff');handler.send_header('Referrer-Policy','no-referrer')
        if mime:handler.send_header('Content-Type',mime)
        handler.end_headers()
        if raw and method!='HEAD':handler.wfile.write(raw)
        return True
    # Distinct token: existing invitation API / Kakao credentials remain unchanged.
    token=os.getenv('ERP_INVITATION_TOKEN','')
    tokens=[v for v in (token,os.getenv('ERP_AUTOMATION_TOKEN',''),os.getenv('ERP_INVITATION_BRIDGE_TOKEN','')) if v]
    if not any(hmac.compare_digest(handler.headers.get('Authorization',''),'Bearer '+v) for v in tokens):
        handler.send_json({'error':'초대장 서버 인증이 필요합니다.'},401);return True
    if path=='/erp/invitations/private-design-check':
        from private_design_check import handle
        handle(handler, method)
        return True
    if path=='/erp/invitations/operator-normalize':
        from operator_normalizer import handle
        handle(handler, method)
        return True
    if path=='/erp/invitations/gallery-review':
        letterb_source_review(handler,method,gallery=True)
        return True
    if path=='/erp/invitations/source-review':
        letterb_source_review(handler,method)
        return True
    if path=='/erp/invitations/order-stats':
        from erp_invitation_stats import handle_read
        return handle_read(handler,method,path,root,origin)
    if path=='/erp/invitations/capabilities' and method=='GET':
        hashes={name:hashlib.sha256((render.ASSETS/name).read_bytes()).hexdigest() for name in TEMPLATE_HASHES if (render.ASSETS/name).is_file()}
        model=os.getenv('TAESAN_MODEL','')
        handler.send_json({'bridgeVersion':2,'oneClickPhotoSelection':True,'referenceLayout':'geonuk-jiwon','templatesReady':hashes==TEMPLATE_HASHES,'templateHashes':hashes,
                           'storagePersistent':Path(os.getenv('ERP_INVITATION_DATA') or root).resolve().is_relative_to(Path('/var/data')),'templateProductConfigured':bool(os.getenv('BLOGPAY_INVITATION_TEMPLATE_ID')),'autoCopyConfigured':os.getenv('BLOGPAY_INVITATION_AUTO_CREATE')=='1','openaiConfigured':bool(os.getenv('OPENAI_API_KEY')),'blogpayConfigured':bool(os.getenv('BLOGPAY_SHOP_ID') and os.getenv('BLOGPAY_API_TOKEN')),
                           'textModel':model if re.fullmatch(r'(?:gpt-|o[134])[a-zA-Z0-9_.:-]{1,90}',model) else '',
                           'transcriptionModel':os.getenv('TAESAN_TRANSCRIBE_MODEL') or 'gpt-4o-mini-transcribe'})
        return True
    if path=='/erp/invitations/templates' and method=='POST':
        try:
            size=int(handler.headers.get('Content-Length','0'))
            if not 0<size<=12*1024*1024:raise ValueError('설치 예시 크기를 확인하세요.')
            data=json.loads(handler.rfile.read(size));name=data.get('name');raw=base64.b64decode(data.get('data',''),validate=True)
            if name not in TEMPLATE_HASHES or hashlib.sha256(raw).hexdigest()!=TEMPLATE_HASHES[name]:raise ValueError('승인된 설치 예시 원본이 필요합니다.')
            with LOCK:
                render.ASSETS.mkdir(parents=True,exist_ok=True);target=render.ASSETS/name
                if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()!=TEMPLATE_HASHES[name]:raise ValueError('다른 템플릿 파일이 있습니다. 기존 파일을 확인하세요.')
                temp=render.ASSETS/(name+'.upload');temp.write_bytes(raw);temp.replace(target)
            handler.send_json({'stored':True,'name':name,'sha256':TEMPLATE_HASHES[name]},201)
        except (ValueError,TypeError,KeyError):handler.send_json({'error':'승인된 설치 예시 원본과 형식을 확인하세요.'},422)
        return True
    if erp_ai.dispatch(handler,method,path):return True
    worker=engine(root,origin,legacy,extract)
    if path=='/erp/invitations/halls':
        return hall_admin(handler, method, worker, token)
    if erp_invitation_library.dispatch(handler,method,path,root,worker):return True
    if erp_invitation_management.dispatch(handler,method,path,root,worker):return True
    try:
        if method=='GET' and path=='/erp/invitations/template-candidates':
            from blogpay import BlogPay
            client=BlogPay(os.getenv('BLOGPAY_SHOP_ID',''),os.getenv('BLOGPAY_API_TOKEN',''))
            configured=os.getenv('BLOGPAY_INVITATION_TEMPLATE_ID','').strip()
            if configured:items=[worker.template_check(configured,client)]
            else:
                items=[]
                for r in client.products(all_pages=True):
                    if '쌀빛그림화환' not in r.get('goodName','') or str(r.get('isShow'))!='0' or str(r.get('isRecommend'))!='0':continue
                    items.append({'productId':str(r['goodNum']),'name':r.get('goodName',''),'price':int(r.get('goodPrice') or 0),'hidden':True})
                    if len(items)>=12:break
                # Detailed image/settings fingerprints are fetched only for the selected source.
            handler.send_json({'items':items,'configured':configured or None});return True
        diagnostic=re.fullmatch(r'/erp/invitations/jobs/([\w-]{10,100})/diagnostics',path)
        if method=='GET' and diagnostic:
            with worker.db() as db:row=db.execute('SELECT * FROM jobs WHERE id=?',(diagnostic[1],)).fetchone()
            if not row:handler.send_json({'error':'작업 없음'},404);return True
            data=json.loads(row['input']);title=render.product_name(data['values'],data['kind'])
            copies=[];ledger=worker.root/'invitation_products.sqlite3'
            if ledger.is_file():
                with sqlite3.connect(ledger) as db:
                    for price in PRICES:
                        copy_key=hashlib.sha256(f'{title}\0{price}'.encode()).hexdigest()
                        record=db.execute('SELECT number,before FROM copies WHERE key=?',(copy_key,)).fetchone()
                        copies.append({'price':price,'recorded':bool(record),'productId':record[0] if record else None,'baselineProductCount':len(json.loads(record[1])) if record else None})
            if any(x['productId'] for x in copies):
                from blogpay import BlogPay
                client=BlogPay(os.getenv('BLOGPAY_SHOP_ID',''),os.getenv('BLOGPAY_API_TOKEN',''))
                template=client.detail(os.getenv('BLOGPAY_INVITATION_TEMPLATE_ID'))
                for entry in copies:
                    if not entry['productId']:continue
                    item=client.detail(entry['productId'])
                    entry['matches']={'name':item.get('goodName')==title,'price':int(item.get('goodPrice',0))==entry['price'],'settings':client.settings(item)==client.settings(template),'images':client.image_checksums(item)==client.image_checksums(template)}
                    entry['shippingPolicy']={'source':template.get('shipSubNum'),'copy':item.get('shipSubNum')}
                    entry['effectiveSettingsMatch']=client.same_settings(item,template)
                    entry['differentSettingKeys']=[k for k in template if k in item and item[k]!=template[k] and k not in ('goodNum','goodName','goodPrice','goodImgUri','goodImg','subImg1','subImg2','subImg3','subImg4','shortGoodUrl')]
                    keys=('isDeliveryPrice','isTodayShipUse','todayShipTime','isEvent','goodsCode','subtitleColor')
                    entry['settingChanges']={k:{'source':template.get(k),'copy':item.get(k)} for k in keys if template.get(k)!=item.get(k)}
                    def flags(row):
                        return {'normal':[[x.get('noRequire'),[[v.get(k) for k in ('noPrice','noInven','noSourcePrice','optionView')] for v in x.get('list',[])]] for x in row.get('normalOption') or []],'input':[[x.get('ioPrice'),x.get('ioRequire')] for x in row.get('inputOption') or []]}
                    entry['optionFlags']={'source':flags(template),'copy':flags(item)}
            handler.send_json({'requestId':diagnostic[1],'state':row['state'],'copies':copies,'templateConfigured':bool(os.getenv('BLOGPAY_INVITATION_TEMPLATE_ID'))});return True
        if method=='POST' and path=='/erp/invitations/template-check':
            size=int(handler.headers.get('Content-Length','0'))
            if not 0<size<=1000:raise ValueError('원본 상품 번호 입력을 확인하세요.')
            data=json.loads(handler.rfile.read(size));handler.send_json(worker.template_check(data.get('productId')));return True
        if method=='POST' and path=='/erp/invitations/jobs':
            size=int(handler.headers.get('Content-Length','0'))
            if not 0<size<=80000:raise ValueError('입력 크기 오류')
            data=json.loads(handler.rfile.read(size));result=worker.submit(data)
            handler.send_json(result,200 if result['status'] in ('done','error','cancelled') else 202);return True
        cancel_match=re.fullmatch(r'/erp/invitations/jobs/([\w-]{10,100})/cancel',path)
        if cancel_match:
            if method!='POST':handler.send_json({'error':'제작 중단은 POST 요청으로 처리합니다.'},405);return True
            size=int(handler.headers.get('Content-Length','0'))
            if not 0<=size<=4000:raise ValueError('제작 중단 요청 크기를 확인하세요.')
            payload=json.loads(handler.rfile.read(size)) if size else {}
            try:result=worker.cancel(cancel_match[1],payload)
            except CancellationConflict as error:
                handler.send_json({**error.result,'error':str(error)},409);return True
            if result is None:handler.send_json({'error':'중단할 작업을 찾지 못했습니다.'},404)
            else:handler.send_json(result)
            return True
        if method=='POST' and path=='/erp/invitations/uploads':
            size=int(handler.headers.get('Content-Length','0'))
            if not 0<size<=5*1024*1024:raise ValueError('사진 크기 오류')
            handler.send_json(worker.upload(handler.rfile.read(size)),201);return True
        order_preview=re.fullmatch(r'/erp/invitations/jobs/([\w-]{10,100})/order-preview/(93500|99000)',path)
        if method=='GET' and order_preview:
            with worker.db() as c:row=c.execute("SELECT * FROM jobs WHERE id=? AND action='preview' AND state='done'",(order_preview[1],)).fetchone()
            if not row:handler.send_json({'error':'검증된 주문서 없음'},404);return True
            file=worker.root/'private'/row['id']/'local-products.json'
            if not file.is_file():handler.send_json({'error':'자체 주문서가 아닙니다.'},409);return True
            product=json.loads(file.read_text())['products'][order_preview[2]]
            if json.loads(row['input'])['kind']=='wedding':product['wedding_photo']='https://preview.invalid/hero.webp'
            if product.get('kind')=='memorial':product['images']=[render.data_image((worker.root/'private'/row['id']/'sample.webp').read_bytes())]
            page=legacy.checkout.render(own_checkout_pricing.apply(product,order_preview[2]),'#',can_pay=False)
            hero=worker.root/'private'/row['id']/'hero.webp'
            if hero.is_file():page=page.replace('https://preview.invalid/hero.webp',render.data_image(hero.read_bytes()))
            raw=page.encode();handler.send_response(200);handler.send_header('Content-Type','text/html; charset=utf-8');handler.send_header('Cache-Control','no-store');handler.end_headers();handler.wfile.write(raw);return True
        match=re.fullmatch(r'/erp/invitations/jobs/([\w-]{10,100})(/preview)?',path)
        if method=='GET' and match:
            result=worker.get(match[1])
            if not result:handler.send_json({'error':'작업 없음'},404)
            elif match[2]:
                with worker.db() as db:row=db.execute("SELECT id FROM jobs WHERE id=? AND action='preview' AND state='done'",(match[1],)).fetchone()
                if not row:handler.send_json({'error':'미리보기 없음'},404)
                else:
                    raw=(worker.root/'private'/match[1]/'preview.html').read_bytes();handler.send_response(200);handler.send_header('Content-Type','text/html; charset=utf-8');handler.send_header('Cache-Control','no-store');handler.end_headers();handler.wfile.write(raw)
            else:handler.send_json(result)
            return True
        handler.send_json({'error':'Not found'},404)
    except (ValueError,TypeError,KeyError) as error:handler.send_json({'error':str(error)[:300]},422)
    except Exception:handler.send_json({'error':'기존 작업 ID로 상태를 확인해 주세요.'},503)
    return True
