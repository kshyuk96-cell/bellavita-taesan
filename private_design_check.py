"""Internal authenticated gateway handler. No caller-controlled renderer inputs."""
import time
import os
import subprocess
import sys
import threading
from pathlib import Path

_lock = threading.Lock()
_result = None

def handle(handler, method):
    global _result
    if time.time() >= 1798702800:  # 2026-12-31 07:40 UTC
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
                _result = 'verified' if p.returncode == 0 else 'not_verified'
            except (OSError, subprocess.TimeoutExpired):
                _result = 'not_verified'
        result = _result
    finally:
        _lock.release()
    handler.send_json({'status':result,'verifiedPrices':[93500,99000] if result=='verified' else []},
                      200 if result=='verified' else 503)
