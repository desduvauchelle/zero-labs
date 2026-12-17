#!/usr/bin/env python3
"""Stand-in for `python -m voiceapp`, for testing the macOS shell only (stdlib).

Accepts the real CLI flags, prints `READY {"port":..,"token":..}`, serves a tiny page, exits on stdin EOF.
Env: FAKE_DIE_AFTER=<seconds> makes it crash (exit 3) to test the "engine stopped" overlay;
     FAKE_NO_READY=1 never prints READY (timeout path).
"""
import argparse, json, os, secrets, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=0)
ap.add_argument("--data-dir")
ap.add_argument("--web-dir")
ap.add_argument("--presets-dir")
ap.add_argument("--product")
ap.add_argument("--no-stdin-watch", action="store_true")
args = ap.parse_args()
token = secrets.token_hex(16)

PAGE = b"""<!doctype html><html><head><meta charset=utf-8><title>Fake Voice Page</title>
<style>body{font:16px -apple-system;margin:40px}</style></head><body>
<h1>Fake server is up</h1><p>Shell test page.</p><input type=file id=f>
<p><a href="https://example.com/" target="_blank">external link</a></p></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        sys.stderr.write("fake: " + fmt % a + "\n")
    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/"):
            if self.headers.get("X-Token") != token and parse_qs(u.query).get("token") != [token]:
                return self._json(401, {"error": {"code": "unauthorized", "message": "token"}})
            if u.path.endswith("/path"):
                f = os.path.join(args.data_dir or ".", "fake-output.wav")
                with open(f, "wb") as fh: fh.write(b"RIFF....WAVE")
                return self._json(200, {"path": f, "suggested_name": "fake-voice.wav"})
            return self._json(200, {"ok": True})
        self.send_response(200); self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE))); self.end_headers(); self.wfile.write(PAGE)

srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
port = srv.server_address[1]
sys.stderr.write("fake server args: %s\n" % sys.argv[1:])
if os.environ.get("FAKE_NO_READY") != "1":
    print("READY " + json.dumps({"port": port, "token": token}), flush=True)

def watch_stdin():
    sys.stdin.buffer.read()  # EOF when the app closes the pipe
    sys.stderr.write("fake: stdin EOF, exiting\n"); os._exit(0)
threading.Thread(target=watch_stdin, daemon=True).start()
if os.environ.get("FAKE_DIE_AFTER"):
    def die():
        time.sleep(float(os.environ["FAKE_DIE_AFTER"])); sys.stderr.write("fake: simulated crash\n"); os._exit(3)
    threading.Thread(target=die, daemon=True).start()
srv.serve_forever()
