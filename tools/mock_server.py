#!/usr/bin/env python3
"""Mock of the local voice API (docs/architecture.md) for developing web/ without the real engine.

Standard library only. Usage: python3 tools/mock_server.py [--port 0] [--state missing|ready]
"""
import argparse
import base64
import binascii
import io
import json
import math
import mimetypes
import re
import secrets
import struct
import sys
import threading
import time
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
PRODUCT = json.loads((ROOT / "product.json").read_text())
TOTAL_BYTES = 2_100_000_000
DOWNLOAD_SECONDS = 8.0

TOKEN = secrets.token_hex(16)
LOCK = threading.Lock()
STATE = {
    "model_state": "missing",
    "download_started": 0.0,
    "engine_state": "idle",
    "busy": False,
    "fail_next_download": True,  # first download attempt fails once at ~50% to exercise Retry
}
VOICES = {
    "aria": {"id": "aria", "name": "Aria", "description": "Warm, clear and unhurried. Good for narration.",
             "kind": "preset", "freq": 330, "created_at": None},
    "noah": {"id": "noah", "name": "Noah", "description": "Low and steady, with a friendly edge.",
             "kind": "preset", "freq": 196, "created_at": None},
}
OUTPUTS = {}
BACKEND = {"name": "mlx", "device": "mps", "model_id": "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit"}
PLATFORM = "darwin"


def tone_wav(seconds, freq, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        n = int(seconds * rate)
        for i in range(n):
            t = i / rate
            env = min(1.0, t * 20, (seconds - t) * 20)
            wob = 1 + 0.3 * math.sin(2 * math.pi * 3 * t)
            v = 0.3 * env * math.sin(2 * math.pi * freq * wob * t)
            frames += struct.pack("<h", int(v * 32767))
        w.writeframes(bytes(frames))
    return buf.getvalue()


def model_view():
    with LOCK:
        if STATE["model_state"] == "downloading":
            frac = (time.time() - STATE["download_started"]) / DOWNLOAD_SECONDS
            if STATE["fail_next_download"] and frac >= 0.5:
                STATE["fail_next_download"] = False
                STATE["model_state"] = "error"
                STATE["model_error"] = "Could not reach Hugging Face. Check your internet connection and try again."
                STATE["downloaded"] = int(TOTAL_BYTES * 0.5)
            elif frac >= 1:
                STATE["model_state"] = "ready"
                STATE["downloaded"] = TOTAL_BYTES
            else:
                STATE["downloaded"] = int(TOTAL_BYTES * frac)
        st = STATE["model_state"]
        if st == "ready":
            done = TOTAL_BYTES
        elif st == "missing":
            done = 0
        else:
            done = STATE.get("downloaded", 0)
        return {
            "id": "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit",
            "state": st,
            "downloaded_bytes": done,
            "total_bytes": TOTAL_BYTES,
            "error": STATE.get("model_error") if st == "error" else None,
        }


def voice_public(v):
    out = {k: v[k] for k in ("id", "name", "description", "kind", "created_at")}
    out["preview_url"] = f"/api/voices/{v['id']}/preview.wav" if v["kind"] == "preset" else None
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("mock: " + fmt % args + "\n")

    # helpers
    def send_json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def err(self, status, code, message):
        self.send_json(status, {"error": {"code": code, "message": message}})

    def send_bytes(self, data, ctype, extra=None):
        rng = self.headers.get("Range")
        status = 200
        headers = {"Accept-Ranges": "bytes"}
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                total = len(data)
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else total - 1
                end = min(end, total - 1)
                headers["Content-Range"] = f"bytes {start}-{end}/{total}"
                data = data[start:end + 1]
                status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in {**headers, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def authed(self, query):
        tok = self.headers.get("X-Token") or (query.get("token") or [None])[0]
        return tok == TOKEN

    def host_ok(self):
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def body_bytes(self):
        if not hasattr(self, "_raw"):
            n = int(self.headers.get("Content-Length") or 0)
            self._raw = self.rfile.read(n) if n else b""
        return self._raw

    def read_json(self):
        raw = self.body_bytes()
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return None

    # routing
    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method):
        self._raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method != "GET" else b""
        if not self.host_ok():
            return self.err(403, "forbidden_host", "Unexpected Host header.")
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path
        if path.startswith("/api/"):
            if not self.authed(q):
                return self.err(401, "unauthorized", "Missing or wrong token.")
            return self.api(method, path, q)
        if method != "GET":
            return self.err(405, "method_not_allowed", "Not allowed.")
        return self.static(path)

    def static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        f = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in f.parents and f != WEB_DIR.resolve() or not f.is_file():
            return self.err(404, "not_found", "Not found.")
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if f.suffix == ".js":
            ctype = "text/javascript"
        self.send_bytes(f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""),
                        {"Cache-Control": "no-store"})

    def api(self, method, path, q):
        if method == "GET" and path == "/api/status":
            return self.send_json(200, {
                "product": {"name": PRODUCT["name"], "slug": PRODUCT["slug"]},
                "model": model_view(),
                "engine": {"state": STATE["engine_state"], "error": None},
                "busy": STATE["busy"],
                "backend": BACKEND,
                "platform": PLATFORM,
            })
        if method == "POST" and path == "/api/model/download":
            with LOCK:
                if STATE["model_state"] in ("missing", "error"):
                    STATE["model_state"] = "downloading"
                    STATE["download_started"] = time.time()
                    STATE.pop("model_error", None)
            return self.send_json(202, {"ok": True})
        if method == "GET" and path == "/api/voices":
            return self.send_json(200, {"voices": [voice_public(v) for v in VOICES.values()]})
        m = re.fullmatch(r"/api/voices/([\w-]+)/preview\.wav", path)
        if method == "GET" and m:
            v = VOICES.get(m.group(1))
            if not v or v["kind"] != "preset":
                return self.err(404, "voice_not_found", "That voice does not exist.")
            return self.send_bytes(tone_wav(1.6, v["freq"]), "audio/wav")
        if method == "POST" and path == "/api/voices":
            return self.clone_voice()
        m = re.fullmatch(r"/api/voices/([\w-]+)", path)
        if method == "DELETE" and m:
            v = VOICES.get(m.group(1))
            if not v:
                return self.err(404, "voice_not_found", "That voice does not exist.")
            if v["kind"] == "preset":
                return self.err(403, "preset_readonly", "Built-in voices cannot be deleted.")
            del VOICES[m.group(1)]
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "POST" and path == "/api/generate":
            return self.generate()
        m = re.fullmatch(r"/api/outputs/([\w-]+)\.wav", path)
        if method == "GET" and m:
            o = OUTPUTS.get(m.group(1))
            if not o:
                return self.err(404, "not_found", "That recording no longer exists.")
            extra = {}
            if q.get("download"):
                extra["Content-Disposition"] = f'attachment; filename="{PRODUCT["slug"]}-{o["voice"]}-mock.wav"'
            return self.send_bytes(o["wav"], "audio/wav", extra)
        m = re.fullmatch(r"/api/outputs/([\w-]+)/path", path)
        if method == "GET" and m and m.group(1) in OUTPUTS:
            return self.send_json(200, {"path": f"/tmp/{m.group(1)}.wav", "suggested_name": f"{m.group(1)}.wav"})
        return self.err(404, "not_found", "Unknown endpoint.")

    def clone_voice(self):
        b = self.read_json()
        if b is None:
            return self.err(400, "bad_request", "The request body was not valid JSON.")
        if b.get("consent") is not True:
            return self.err(400, "consent_required", "Please confirm this is your own voice or you have permission.")
        name = (b.get("name") or "").strip()
        if not 1 <= len(name) <= 40:
            return self.err(400, "name_required", "Give the voice a name of 1 to 40 characters.")
        if len((b.get("transcript") or "").split()) < 3:
            return self.err(400, "transcript_required", "Type what is said in the clip, at least 3 words.")
        fn = (b.get("filename") or "").lower()
        try:
            raw = base64.b64decode(b.get("audio_base64") or "", validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        if len(raw) > 25 * 1024 * 1024:
            return self.err(413, "file_too_large", "That file is larger than 25 MB.")
        if not raw or "bad" in fn:
            return self.err(400, "audio_unreadable", "The audio file could not be decoded.")
        if "short" in fn:
            return self.err(400, "audio_too_short", "The clip is shorter than 3 seconds.")
        if "long" in fn:
            return self.err(400, "audio_too_long", "The clip is longer than 30 seconds.")
        if "silent" in fn:
            return self.err(400, "audio_silent", "The clip is silent.")
        vid = "clone-" + uuid.uuid4().hex[:8]
        VOICES[vid] = {"id": vid, "name": name, "description": "Your own cloned voice.", "kind": "clone",
                       "freq": 262, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        return self.send_json(201, {"voice": voice_public(VOICES[vid])})

    def generate(self):
        b = self.read_json() or {}
        text = (b.get("text") or "").strip()
        if not text:
            return self.err(400, "text_required", "Type some text to say first.")
        if len(text) > 5000:
            return self.err(400, "text_too_long", "That text is longer than 5000 characters.")
        if model_view()["state"] != "ready":
            return self.err(409, "model_missing", "The voice model is not downloaded yet.")
        v = VOICES.get(b.get("voice_id"))
        if not v:
            return self.err(404, "voice_not_found", "That voice does not exist.")
        with LOCK:
            if STATE["busy"]:
                return self.err(409, "busy", "Another voice is being generated. Try again in a moment.")
            STATE["busy"] = True
        try:
            t0 = time.time()
            first = STATE["engine_state"] != "ready"
            if first:
                STATE["engine_state"] = "loading"
                time.sleep(1.5)
                STATE["engine_state"] = "ready"
            time.sleep(2.0)
            if "fail" in text.lower():
                return self.err(500, "generation_failed", "The engine could not generate this text (mock failure).")
            seconds = max(1.0, min(30.0, len(text) / 14))
            oid = uuid.uuid4().hex[:12]
            OUTPUTS[oid] = {"wav": tone_wav(seconds, v["freq"]), "voice": v["id"]}
            res = {"id": oid, "voice_id": v["id"], "audio_url": f"/api/outputs/{oid}.wav",
                   "elapsed_seconds": round(time.time() - t0, 2), "audio_seconds": round(seconds, 2),
                   "sample_rate": 24000, "chars": len(text)}
            if first:
                res["included_model_load"] = True
            return self.send_json(200, res)
        finally:
            with LOCK:
                STATE["busy"] = False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--state", choices=["missing", "ready"], default="missing")
    ap.add_argument("--platform", choices=["darwin", "win32", "linux"], default="darwin")
    ap.add_argument("--backend", choices=["mlx", "torch-cpu", "torch-cuda"], default="mlx")
    args = ap.parse_args()
    global PLATFORM
    PLATFORM = args.platform
    if args.backend != "mlx":
        BACKEND.update(name="torch", device="cpu" if args.backend == "torch-cpu" else "cuda")
    STATE["model_state"] = args.state
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    print("READY " + json.dumps({"port": port, "token": TOKEN}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
