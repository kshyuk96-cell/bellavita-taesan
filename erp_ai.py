"""Restricted ERP gateway using this service's existing OpenAI key. Never returns credentials."""
import base64
import hmac
import json
import os
import threading
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ACTIVE=threading.BoundedSemaphore(2)

def event_scene_upload(raw):
    data=json.loads(raw)
    if not isinstance(data,dict) or set(data)!={'reference','prompt'}:
        raise ValueError()
    reference,prompt=data['reference'],data['prompt']
    if not isinstance(reference,str) or not 0<len(reference)<=2500000 or not isinstance(prompt,str) or not 0<len(prompt)<=700:
        raise ValueError()
    jpeg=base64.b64decode(reference,validate=True)
    if not jpeg.startswith(b'\xff\xd8\xff') or not jpeg.endswith(b'\xff\xd9'):
        raise ValueError()
    boundary=uuid.uuid4().hex
    fields={'model':'gpt-image-1.5','size':'1536x1024','quality':'low','prompt':prompt}
    parts=[f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
           for name,value in fields.items()]
    parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="scene.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
                  jpeg,f'\r\n--{boundary}--\r\n'.encode()])
    return b''.join(parts),'multipart/form-data; boundary='+boundary

def dispatch(handler,method,path):
    if path=='/erp/ai/correction-local-geometry':
        from erp_correction_local_geometry import dispatch_local_geometry
        return dispatch_local_geometry(handler,method,path)
    routes={'/erp/ai/correction-review':'responses','/erp/ai/responses':'responses','/erp/ai/audio/transcriptions':'audio/transcriptions',
            '/erp/ai/images/edits':'images/edits'}
    if path not in routes and path!='/erp/ai/correction-model-readiness':return False
    if path=='/erp/ai/correction-model-readiness' and method!='GET':handler.send_json({'error':'Method not allowed'},405);return True
    if path!='/erp/ai/correction-model-readiness' and method!='POST':handler.send_json({'error':'Method not allowed'},405);return True
    key=os.getenv('OPENAI_API_KEY','').strip()
    if not key:handler.send_json({'error':'기존 AI 키 연결을 확인하세요.'},503);return True
    if path=='/erp/ai/correction-model-readiness':
        if method!='GET':handler.send_json({'error':'Method not allowed'},405);return True
        configured=os.getenv('TAESAN_MODEL','').strip()
        if not configured or len(configured)>120:
            handler.send_json({'ready':False,'status':'missing-configured-model'},200);return True
        allowed=('gpt-6.3-astra','gpt-6.2-astra','gpt-6-astra','gpt-6.1-terra','gpt-4.1')
        try:
            check=Request('https://api.openai.com/v1/models',headers={'Authorization':'Bearer '+key,'Accept':'application/json'},method='GET')
            with urlopen(check,timeout=8) as response:
                b=response.read(1048577)
            if len(b)>1048576:raise ValueError('catalog limit')
            data=json.loads(b)
            found={v.get('id') for v in data.get('data',[]) if isinstance(v,dict)}
            handler.send_json({'ready':configured in found,'status':'catalog-read','configuredListed':configured in found,
                               'visionCandidates':[m for m in allowed if m in found]},200)
        except HTTPError as err:
            handler.send_json({'ready':False,'status':'catalog-denied','upstreamStatus':err.code if err.code in (401,403,404,429) else 502},200)
        except (OSError,ValueError,TypeError,AttributeError):
            handler.send_json({'ready':False,'status':'catalog-unavailable'},200)
        return True
    if not ACTIVE.acquire(blocking=False):handler.send_json({'error':'AI 요청이 겹쳤습니다. 잠시 후 다시 요청하세요.'},429);return True
    try:
        size=int(handler.headers.get('Content-Length','0'))
        if not 0<size<=16*1024*1024:raise ValueError()
        raw=handler.rfile.read(size);mime=handler.headers.get('Content-Type','')
        upstream_path=routes[path]
        event_scene=path.endswith('/images/edits')
        if path.endswith('/responses') or path=='/erp/ai/correction-review':
            data=json.loads(raw)
            if isinstance(data,dict) and set(data)=={'event_scene'}:
                if size>3*1024*1024:raise ValueError()
                raw,mime=event_scene_upload(json.dumps(data['event_scene']))
                upstream_path='images/edits'
                event_scene=True
            else:
                if not isinstance(data,dict) or data.get('stream') or data.get('tools') or data.get('previous_response_id'):raise ValueError()
                if type(data.get('max_output_tokens')) is not int or not 1<=data['max_output_tokens']<=3000:raise ValueError()
                configured=os.getenv('TAESAN_MODEL','')
                if path=='/erp/ai/correction-review':
                    approval=os.getenv('ERP_CORRECTION_REVIEW_TOKEN','')
                    if len(approval)<32 or not hmac.compare_digest(handler.headers.get('X-Correction-Authorization',''), 'Bearer '+approval):
                        handler.send_json({'error':'correction-review-not-authorized'},403);return True
                    configured=os.getenv('ERP_CORRECTION_REVIEW_MODEL','').strip()
                    if configured not in ('gpt-6.3-astra','gpt-6.2-astra','gpt-6-astra','gpt-6.1-terra','gpt-4.1'):
                        handler.send_json({'error':'correction-review-not-configured'},503);return True
                    if size>3145728 or not isinstance(data.get('max_output_tokens'),int) or not 0<data['max_output_tokens']<=2200:
                        raise ValueError()
                    if not isinstance(data.get('input'),list) or len(data['input'])!=1:
                        raise ValueError()
                    content=data['input'][0].get('content') if isinstance(data['input'][0],dict) else None
                    if not isinstance(content,list) or not 1<=len(content)<=11:
                        raise ValueError()
                    for part in content:
                        if not isinstance(part,dict) or part.get('type') not in ('input_text','input_image'):
                            raise ValueError()
                        if part['type']=='input_image' and (not isinstance(part.get('image_url'),str) or
                            not part['image_url'].startswith(('data:image/png;base64,','data:image/jpeg;base64,'))):
                            raise ValueError()
                if data.get('model')!=configured:raise ValueError()
                data['store']=False;raw=json.dumps(data,ensure_ascii=False).encode();mime='application/json'
        elif event_scene:
            if not mime.startswith('application/json') or size>3*1024*1024:raise ValueError()
            raw,mime=event_scene_upload(raw)
        elif not mime.startswith('multipart/form-data;') or size>11*1024*1024:raise ValueError()
        request=Request('https://api.openai.com/v1/'+upstream_path,data=raw,headers={'Authorization':'Bearer '+key,'Content-Type':mime},method='POST')
        try:
            with urlopen(request,timeout=78 if event_scene else 50) as reply:
                payload=reply.read(8*1024*1024+1)
                if len(payload)>8*1024*1024:raise ValueError()
                value=json.loads(payload)
            handler.send_json(value)
        except HTTPError as error:
            status=error.code if error.code in (400,401,403,404,408,429) else 502
            code=parameter=None
            if event_scene or path=='/erp/ai/correction-review':
                try:
                    detail=json.loads(error.read(8192)).get('error',{})
                    reason=str(detail.get('code',''))
                    if reason in ('model_not_found','insufficient_quota','billing_hard_limit_reached','organization_verification_required','invalid_api_key','content_policy_violation','invalid_image','invalid_value'):
                        code=reason
                    field=detail.get('param')
                    if field in ('model','size','quality','image','image[]','image[0]','prompt','output_format'):
                        parameter=field
                except (OSError,ValueError,AttributeError):
                    pass
            handler.send_json({'error':'AI 공급자 연결 또는 모델 설정을 확인하세요.',
                               **({'code':code} if code else {}),**({'parameter':parameter} if parameter else {})},status)
        except (OSError,URLError):handler.send_json({'error':'AI 응답을 확인하지 못했습니다.'},502)
    except (ValueError,TypeError,UnicodeError):handler.send_json({'error':'지원하는 AI 요청 형식과 모델을 확인하세요.'},400)
    finally:ACTIVE.release()
    return True
