"""One pinned operator input. The caller authenticates before dispatch."""
import hashlib
import io
import pathlib
import subprocess
import sys
import threading

RAW = "d1af85a5aa7c5562daead96fc5c5611fc3085a525faf09eba0df603fbcfcbf95"
RGB = "d9e63380fd30397ca822bfd2a60429d6630d62c2c1278b4f945fe6e3e0e16567"
PNG = "40827c2cd58f4053f7de3db920dcc1b602f26d95d65412bf9175dc2d5b9fafc4"
slot = threading.BoundedSemaphore(1)

def digest(data):
    return hashlib.sha256(data).hexdigest()

def convert(data, raw_digest, rgb_digest, png_digest, size):
    from PIL import Image
    if digest(data) != raw_digest:
        raise ValueError("source")
    with Image.open(io.BytesIO(data)) as im:
        if (im.format, im.mode, im.size, im.n_frames) != ("WEBP", "RGB", size, 1):
            raise ValueError("format")
        if digest(im.tobytes()) != rgb_digest:
            raise ValueError("pixels")
        output = io.BytesIO()
        rgb = Image.frombytes("RGB", size, im.tobytes())
        rgb.save(output, "PNG", compress_level=6)
        result = output.getvalue()
        if digest(result) != png_digest:
            raise ValueError("png")
        return result

def headroom():
    try:
        root = pathlib.Path("/sys/fs/cgroup")
        return int((root / "memory.max").read_text()) - int((root / "memory.current").read_text()) >= 208 * 1024**2
    except (ValueError, OSError):
        return False

def handle(handler, method):
    def answer(status, data=b""):
        handler.send_response(status)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(data)))
        if status in (200, 204):
            handler.send_header("X-Operator-Codec", "pillow-rgb-v1")
        if data:
            handler.send_header("Content-Type", "image/png")
        handler.end_headers()
        if data:
            handler.wfile.write(data)
    if method == "GET":
        return answer(204 if headroom() else 503)
    h = handler.headers
    if method != "POST" or h.get("Content-Length") != "477032" or h.get("Content-Type") != "image/webp" or h.get("Transfer-Encoding") or h.get("Content-Encoding"):
        return answer(400)
    if not slot.acquire(blocking=False):
        return answer(503)
    try:
        if not headroom():
            return answer(503)
        previous_timeout = handler.connection.gettimeout()
        try:
            handler.connection.settimeout(4)
            data = handler.rfile.read(477032)
        finally:
            handler.connection.settimeout(previous_timeout)
        if len(data) != 477032 or digest(data) != RAW:
            return answer(422)
        child = subprocess.run([sys.executable, "-I", __file__], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=False)
        if child.returncode or len(child.stdout) != 4601800 or digest(child.stdout) != PNG:
            return answer(422)
        return answer(200, child.stdout)
    except (TimeoutError, OSError, subprocess.TimeoutExpired):
        return answer(503)
    finally:
        slot.release()

if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (176 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
    sys.stdout.buffer.write(convert(sys.stdin.buffer.read(477033), RAW, RGB, PNG, (1920, 1440)))
