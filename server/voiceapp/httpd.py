"""HTTP layer: routing, Host + token checks, JSON API, static files, Range support."""

import hmac
import json
import mimetypes
import re
import socketserver
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import engine as engine_mod
from .errors import ApiError, log

MAX_BODY = 40 * 1024 * 1024  # 25 MB audio as base64 plus slack

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".wav": "audio/wav",
        ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8",
        ".webmanifest": "application/manifest+json", ".map": "application/json"}

PLACEHOLDER = """<!doctype html><meta charset="utf-8"><title>{name}</title>
<body style="font-family:system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem">
<h1>{name}</h1><p>The server is running, but there is no web interface in the web folder yet
(<code>index.html</code> is missing).</p></body>"""


class App:
    """Everything the handler needs; built in __main__."""

    def __init__(self, *, product, token, port, backend, models, engine, voices, outputs, web_dir):
        self.product, self.token, self.port = product, token, port
        self.backend, self.models, self.engine = backend, models, engine
        self.voices, self.outputs, self.web_dir = voices, outputs, web_dir


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, so only enable it elsewhere.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, addr, app: App):
        self.app = app
        super().__init__(addr, Handler)

    def server_bind(self):
        # http.server.HTTPServer.server_bind calls socket.getfqdn(), a reverse DNS lookup that took 35 s on the
        # hosted macOS CI runner (and can stall on any machine with slow DNS) before the server could start.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VoiceApp"

    def log_message(self, fmt, *args):  # route access logs to our stderr logger
        log("http", line=fmt % args)

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    # ---- dispatch -------------------------------------------------------------------------
    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_DELETE(self): self._dispatch("DELETE")
    def do_HEAD(self): self._dispatch("GET", head=True)
    def do_PUT(self): self._dispatch("PUT")
    def do_PATCH(self): self._dispatch("PATCH")

    def _dispatch(self, method: str, head: bool = False):
        self._head = head
        try:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            self._check_host()
            if path.startswith("/api/") or path == "/api":
                self._check_token(query)
                self._api(method, path, query)
            elif method == "GET":
                self._static(path)
            else:
                raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path}.")
        except ApiError as e:
            self._send_error(e)
        except ConnectionError:  # BrokenPipe/Reset/Aborted (Windows raises ConnectionAbortedError)
            pass
        except Exception as e:
            log("internal_error", path=self.path, error=f"{type(e).__name__}: {e}", trace=traceback.format_exc())
            self._send_error(ApiError(500, "internal_error", f"Unexpected server error ({type(e).__name__}: {e})."))

    # ---- security -------------------------------------------------------------------------
    def _check_host(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.app.port
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise ApiError(403, "bad_host", f"Requests must use host 127.0.0.1:{port} or localhost:{port}.")

    def _check_token(self, query):
        supplied = self.headers.get("X-Token") or (query.get("token") or [""])[0]
        if not supplied or not hmac.compare_digest(supplied.encode(), self.app.token.encode()):
            raise ApiError(401, "unauthorized", "Missing or wrong access token.")

    # ---- responses ------------------------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not self._head and status != 204:
            self.wfile.write(body)

    def _json(self, status: int, obj):
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _send_error(self, e: ApiError):
        if e.status >= 400:
            log("api_error", status=e.status, code=e.code, message=e.message, path=self.path)
        try:
            self._json(e.status, {"error": {"code": e.code, "message": e.message}})
        except ConnectionError:
            pass

    def _file(self, path: Path, ctype: str, extra: dict | None = None):
        """Serve a file with Range support (single range)."""
        size = path.stat().st_size
        rng = self.headers.get("Range")
        start, end, status = 0, size - 1, 200
        headers = {"Accept-Ranges": "bytes", **(extra or {})}
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m or (m.group(1) == "" and m.group(2) == ""):
                raise ApiError(416, "range_not_satisfiable", "The Range header is not valid.")
            if m.group(1) == "":
                n = int(m.group(2))
                start, end = max(0, size - n), size - 1
            else:
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self._head:
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # ---- static ---------------------------------------------------------------------------
    def _static(self, path: str):
        root = self.app.web_dir.resolve()
        rel = unquote(path)
        if "\x00" in rel or "\\" in rel:
            raise ApiError(400, "bad_path", "Invalid path.")
        rel = rel.lstrip("/") or "index.html"
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ApiError(403, "forbidden", "That path is outside the web folder.")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if rel == "index.html":
                body = PLACEHOLDER.format(name=self.app.product["name"]).encode()
                return self._send(200, body, "text/html; charset=utf-8")
            raise ApiError(404, "not_found", f"No such file: /{rel}")
        ctype = MIME.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self._file(target, ctype)

    # ---- API ------------------------------------------------------------------------------
    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_request", "Invalid Content-Length.")
        if n > MAX_BODY:
            # drain nothing; the connection is closed after the error
            self.close_connection = True
            raise ApiError(413, "file_too_large", "The request is too large (the audio file must be under 25 MB).")
        raw = self.rfile.read(n) if n else b""
        try:
            obj = json.loads(raw or b"{}")
        except ValueError as e:
            raise ApiError(400, "bad_request", f"The request body is not valid JSON ({e}).")
        if not isinstance(obj, dict):
            raise ApiError(400, "bad_request", "The request body must be a JSON object.")
        return obj

    def _api(self, method: str, path: str, query):
        a = self.app
        if path == "/api/status" and method == "GET":
            return self._json(200, {
                "product": {"name": a.product["name"], "slug": a.product["slug"]},
                "backend": {"name": a.backend.name, "device": a.backend.device, "model_id": a.backend.model_id},
                "platform": sys.platform if sys.platform in ("darwin", "win32") else "linux",
                "model": a.models.snapshot(),
                "engine": a.engine.snapshot(),
                "busy": a.engine.busy,
            })
        if path == "/api/model/download" and method == "POST":
            a.models.start_download()
            return self._json(202, a.models.snapshot())
        if path == "/api/voices":
            if method == "GET":
                return self._json(200, {"voices": [v.to_json() for v in a.voices.list()]})
            if method == "POST":
                return self._json(201, {"voice": a.voices.import_clone(self._body()).to_json()})
        m = re.fullmatch(r"/api/voices/([^/]+)/preview\.wav", path)
        if m and method == "GET":
            v = a.voices.get(m.group(1))
            if v is None or v.kind != "preset" or not v.preview_path.is_file():
                raise ApiError(404, "voice_not_found", "No preview exists for that voice.")
            return self._file(v.preview_path, "audio/wav")
        m = re.fullmatch(r"/api/voices/([^/]+)", path)
        if m and method == "DELETE":
            a.voices.delete(m.group(1))
            return self._send(204, b"", "application/json")
        if path == "/api/generate" and method == "POST":
            return self._generate(self._body())
        m = re.fullmatch(r"/api/outputs/([^/]+)\.wav", path)
        if m and method == "GET":
            p = a.outputs.get(m.group(1))
            extra = {}
            if (query.get("download") or [""])[0] in ("1", "true"):
                extra["Content-Disposition"] = f'attachment; filename="{a.outputs.suggested_name(m.group(1))}"'
            return self._file(p, "audio/wav", extra)
        m = re.fullmatch(r"/api/outputs/([^/]+)/path", path)
        if m and method == "GET":
            p = a.outputs.get(m.group(1))
            return self._json(200, {"path": str(p.resolve()), "suggested_name": a.outputs.suggested_name(m.group(1))})
        known = re.fullmatch(r"/api/(status|model/download|voices|generate|voices/[^/]+(/preview\.wav)?|outputs/[^/]+(/path|\.wav))", path)
        if known:
            raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path}.")
        raise ApiError(404, "not_found", f"No such API endpoint: {path}")

    def _generate(self, body: dict):
        a = self.app
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text_required", "Type some text to speak.")
        if len(text) > engine_mod.MAX_CHARS:
            raise ApiError(400, "text_too_long", f"The text has {len(text)} characters; the maximum is {engine_mod.MAX_CHARS}.")
        voice_id = body.get("voice_id")
        voice = a.voices.get(voice_id) if isinstance(voice_id, str) else None
        if voice is None:
            raise ApiError(404, "voice_not_found", "No voice with that id exists.")
        if not a.models.ready:
            raise ApiError(409, "model_missing", "The voice model is not downloaded yet. Download it first.")
        self._json(200, a.engine.generate(text.strip(), voice))
