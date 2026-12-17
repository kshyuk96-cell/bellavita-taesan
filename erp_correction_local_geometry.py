"""Exact case-only landmark fallback. No provider call, byte persistence, or grade."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import threading
import time
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image

_ROUTE='/erp/ai/correction-local-geometry'
_CAP=512*1024
_TOTAL=2*((_CAP+2)//3)*4+8192
_MODEL_SHA='8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
_HEX=re.compile(r'[a-f0-9]{64}')
_ID=re.compile(r'[A-Za-z0-9_-]{1,120}')
_LOCK=threading.Lock()
_USED={}
_MODEL=Path(__file__).with_name('correction_yunet_2023mar.onnx.b64')

def _detect(rgb):
    import cv2
    import numpy as np
    if _MODEL.stat().st_size>512*1024:
        return None
    data=base64.b64decode(_MODEL.read_bytes().strip(),validate=True)
    if hashlib.sha256(data).hexdigest()!=_MODEL_SHA:
        return None
    with tempfile.NamedTemporaryFile(suffix='.onnx') as weights:
        weights.write(data)
        weights.flush()
        model=cv2.FaceDetectorYN.create(weights.name,'',rgb.size,.75,.3,5000)
        return model.detect(cv2.cvtColor(np.asarray(rgb),cv2.COLOR_RGB2BGR))[1]
def _face(row, width, height):
    if len(row) != 15 or not all(math.isfinite(float(v)) for v in row):
        return None
    x, y, w, h, *tail = [float(v) for v in row]
    points = list(zip(tail[:10:2], tail[1:10:2]))
    if tail[-1] < .90 or w < 30 or h < 36 or x <= 0 or y <= 0 or x+w >= width or y+h >= height:
        return None
    if not all(x < px < x+w and y < py < y+h for px, py in points):
        return None
    (lx, ly), (rx, ry) = sorted(points[:2])
    dx, dy = rx-lx, ry-ly
    span = math.hypot(dx, dy)
    if not (.24*w <= span <= .70*w) or abs(dy) / span > .28:
        return None
    cx, cy = (lx+rx)/2, (ly+ry)/2
    def project(p):
        px, py = p[0]-cx, p[1]-cy
        return (dx*px+dy*py)/span, (-dy*px+dx*py)/span
    nx, ny = project(points[2])
    (mx1, my1), (mx2, my2) = sorted(project(p) for p in points[3:])
    mx, my = (mx1+mx2)/2, (my1+my2)/2
    if not (.12*h <= ny <= .46*h and ny+.06*h <= my <= .76*h and .28*span <= mx2-mx1 <= 1.25*span):
        return None
    if abs(nx) <= .15*span and abs(nx-mx) <= .15*span:
        front = True
    elif abs(nx) >= .29*span and abs(nx-mx) >= .22*span and nx*(nx-mx) > 0:
        front = False
    else:
        return None
    return (x, y, x+w, y+h), front, round(w*h/(width*height), 8)



def _normalize(x,y,w,h,W,H):
    a,b=max(0,math.floor(x/W*1000)),max(0,math.floor(y/H*1000))
    c,d=min(1000,math.ceil((x+w)/W*1000)),min(1000,math.ceil((y+h)/H*1000))
    return (a,b,c-a,d-b)

def _iou(a,b):
    ax,ay,aw,ah=a; bx,by,bw,bh=b
    overlap=max(0,min(ax+aw,bx+bw)-max(ax,bx))*max(0,min(ay+ah,by+bh)-max(ay,by))
    den=aw*ah+bw*bh-overlap
    return overlap/den if den>0 else 0

def geometry(payload,detect=_detect):
    try:
        if not isinstance(payload,dict) or set(payload)!={'purpose','orderId','slot','jobId','source','corrected'} or payload['purpose']!='13725-local-face-mouth-geometry-v1' or payload['orderId']!='13725' or type(payload['slot']) is not int or payload['slot'] not in (1,2,3) or not _ID.fullmatch(payload['jobId']):
            return None
        cuts=[]; shapes=[]
        for role in ('source','corrected'):
            p=payload[role]
            if not isinstance(p,dict) or set(p)!={'png','version','sha256','width','height','size'} or not _ID.fullmatch(p['version']) or not _HEX.fullmatch(p['sha256']):
                return None
            w,h,n=p['width'],p['height'],p['size']
            if not all(type(d) is int and 256<=d<=480 for d in (w,h)) or type(n) is not int or not 45<=n<=_CAP or not isinstance(p['png'],str) or len(p['png'])!=4*((n+2)//3):
                return None
            b=base64.b64decode(p['png'],validate=True)
            if len(b)!=n or hashlib.sha256(b).hexdigest()!=p['sha256']:
                return None
            with Image.open(BytesIO(b),formats=('PNG',)) as im:
                if im.size!=(w,h) or getattr(im,'n_frames',1)!=1 or im.getexif().get(274,1)!=1:
                    return None
                shapes.append(im.size)
                with im.convert('RGB') as rgb:
                    rows=detect(rgb)
                    if rows is None or len(rows)!=2:return None
                    out=[]
                    for row in rows:
                        f=_face(row,w,h)
                        if f is None:return None
                        x,y,R,B=f[0]; fw,fh=R-x,B-y
                        (lx,ly),(rx,ry)=sorted([(float(row[10]),float(row[11])),(float(row[12]),float(row[13]))])
                        span=math.hypot(rx-lx,ry-ly)
                        face=_normalize(x,y,fw,fh,w,h)
                        mouth=_normalize(min(lx,rx)-.30*span,min(ly,ry)-.27*fh,abs(rx-lx)+.60*span,abs(ry-ly)+.49*fh,w,h)
                        if min(mouth[2:])<=0:return None
                        out.append((face,mouth))
                    out.sort(key=lambda f:f[0][0]+f[0][2]/2)
                    if _iou(out[0][0],out[1][0])>0 or out[1][0][0]-out[0][0][0]<100:return None
                    cuts.append(out)
            del b
        A,B=shapes
        if abs(A[0]*B[1]-B[0]*A[1])>max(A[0]*B[1],B[0]*A[1])*.015:
            return None
        if any(_iou(a[0],b[0])<.60 or _iou(a[1],b[1])<.45 for a,b in zip(*cuts)):
            return None
        return {'state':'local-face-mouth-geometry-only','coordinateSpace':'retained-overview-normalized-v1',
                'source':cuts[0],'corrected':cuts[1],'hands':'unsupported','teeth':'unsupported','qualityDecision':None,'gradeAllowed':False}
    except Exception:
        return None

def dispatch_local_geometry(handler,method,path,clock=time.time,inspect=geometry):
    if path!=_ROUTE:return False
    def reply(code,state):
        handler.send_json({'state':state,'gradeAllowed':False},code)
        return True
    secret=os.getenv('ERP_13725_GEOMETRY_SECRET','')
    if os.getenv('ERP_13725_GEOMETRY_ENABLED')!='1' or not _HEX.fullmatch(secret):
        return reply(404,'off')
    if method!='POST' or handler.headers.get('Content-Type','')!='application/json' or handler.headers.get('Cookie') or handler.headers.get('Origin'):
        return reply(403,'hold')
    size=handler.headers.get('Content-Length','')
    if not re.fullmatch(r'[0-9]{1,7}',size) or not 0<int(size)<=_TOTAL:
        return reply(400,'hold')
    proof=handler.headers.get('X-Local-Geometry-Proof','')
    m=re.fullmatch(r'([0-9]{13})\.([a-f0-9]{48})\.([a-f0-9]{64})',proof)
    now=int(clock()*1000)
    if not m or abs(int(m[1])-now)>30000:return reply(401,'hold')
    raw=handler.rfile.read(int(size))
    if len(raw)!=int(size):return reply(400,'hold')
    key=bytes.fromhex(secret)
    frame=json.dumps(['bellavita-13725-local-geometry-v1','POST',_ROUTE,int(m[1]),m[2],hashlib.sha256(raw).hexdigest()],separators=(',',':')).encode('ascii')
    if not hmac.compare_digest(hmac.new(key,frame,hashlib.sha256).hexdigest(),m[3]):return reply(401,'hold')
    if not _LOCK.acquire(blocking=False):return reply(409,'busy')
    try:
        for n,t in tuple(_USED.items()):
            if now-t>90000:_USED.pop(n,None)
        if m[2] in _USED or len(_USED)>=64:return reply(409,'hold')
        _USED[m[2]]=now
        try:
            got=inspect(json.loads(raw))
        except Exception:
            return reply(409,'held')
        if got is None:return reply(409,'held')
        handler.send_json(got,200)
        return True
    finally:
        _LOCK.release()
