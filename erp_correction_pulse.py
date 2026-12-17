"""Optional, app-owned ERP pulse. Never receives image bodies, order IDs, or provider keys."""
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

ORIGIN = "https://bellavita-erp-workbench.shrewdmaxim1.chatgpt.site"
PATH = "/api/internal/correction/new-registration-pulse"
_LOCK = threading.Lock()
_THREAD = None

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None

def _run(key, opener):
    delay = 12
    connected = False
    while True:
        time.sleep(delay)
        stamp = int(time.time() * 1000)
        nonce = secrets.token_hex(24)
        frame = json.dumps(["bellavita-new-correction-pulse-v1", ORIGIN, "POST", PATH, stamp, nonce], separators=(",", ":")).encode("ascii")
        sig = hmac.new(key, frame, hashlib.sha256).hexdigest()
        request = urllib.request.Request(ORIGIN+PATH, method="POST", headers={"X-BV-New-Pulse-Proof": f"{stamp}.{nonce}.{sig}", "Accept": "application/json", "Content-Length": "0"})
        try:
            with opener.open(request, timeout=45) as response:
                raw = response.read(4097)
                if len(raw) > 4096 or response.getcode() != 200:
                    raise ValueError("unexpected status")
                summary = json.loads(raw)
                if not isinstance(summary, dict) or summary.get("state") != "pulse-processed":
                    raise ValueError("unexpected response")
                counts = [summary.get(k) for k in ("checked", "prepared", "statusRecorded")]
                if any(type(n) is not int or not 0 <= n <= 2 for n in counts):
                    raise ValueError("unexpected summary")
                if not connected:
                    print("ERP_CORRECTION_PULSE connected", flush=True)
                    connected = True
                if any(counts):
                    print("ERP_CORRECTION_PULSE completed", counts, flush=True)
                delay = 55 + random.random()*10
        except (urllib.error.URLError, ValueError, TimeoutError, OSError) as err:
            connected = False
            status = getattr(err, "code", 0)
            print("ERP_CORRECTION_PULSE held", status if type(status) is int else 0, flush=True)
            delay = min(360, max(90, delay * 1.5)) + random.random()*8

def start():
    if os.getenv("ERP_NEW_CORRECTION_PULSE_ENABLED") != "1":
        return
    secret = os.getenv("ERP_NEW_CORRECTION_PULSE_SECRET", "")
    if not re.fullmatch(r"[a-f0-9]{64}", secret):
        return
    global _THREAD
    with _LOCK:
        if _THREAD is None:
            _THREAD = threading.Thread(target=_run, args=(bytes.fromhex(secret), urllib.request.build_opener(NoRedirect())), daemon=True, name="erp-correction-pulse")
            _THREAD.start()
