"""Internal authenticated gateway handler. No caller-controlled renderer inputs."""
import time
import os
import subprocess
import sys
import threading
from pathlib import Path

_lock = threading.Lock()
_result = None
_STAGE = {10:'module_pin',11:'layout_pin',12:'cgroup_read',13:'headroom',14:'limits',15:'image_runtime',16:'production_import',17:'fixture',18:'scroll_composition',19:'component_decode',20:'page_93500',21:'page_99000',-9:'process_killed',-14:'wall_timeout',-24:'cpu_limit'}

def handle(handler, method):
    global _result
    if time.time() >= 1798702800:
        handler.send_json({'status':'expired'}, 410)
        return
    if method != 'POST':
        handler.send_json({'status':'method_not_allowed'}, 405)
        return
    if handler.headers.get('Transfer-Encoding') or handler.headers.get('Content-Length', '0') != '0':
        handler.send_json({'status':'empty_body_required'}, 400)
        return
    if not _lock.acquire(blocking=False):
        handler.send_json({'status':'busy'}, 409)
        return
    try:
        if _result is None:
            root = Path(__file__).resolve().parent
            env = {k: os.environ[k] for k in ('PATH','LANG','ERP_WEDDING_SCROLL_ASSETS','ERP_INVITATION_ASSETS') if k in os.environ}
            try:
                p = subprocess.run([sys.executable, '-B', str(root/'verify_private_design.py')],
                                   cwd=root, env=env, timeout=35, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                _result = 'verified' if p.returncode == 0 else _STAGE.get(p.returncode, 'unclassified')
            except subprocess.TimeoutExpired:
                _result = 'wall_timeout'
            except OSError:
                _result = 'not_verified'
        result = _result
    finally:
        _lock.release()
    handler.send_json({'status':'verified' if result=='verified' else 'not_verified','stage':result,'verifiedPrices':[93500,99000] if result=='verified' else []},
                      200 if result=='verified' else 503)
