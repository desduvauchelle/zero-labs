"""Entry point: python -m voiceapp --port 0 --data-dir D --web-dir W --presets-dir P --product product.json"""

import argparse
import json
import os
import secrets
import signal
import sys
import threading
from pathlib import Path


def default_data_dir(slug: str) -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / slug
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / slug
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / slug


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voiceapp")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--web-dir", required=True)
    ap.add_argument("--presets-dir", default=None)
    ap.add_argument("--product", required=True)
    ap.add_argument("--no-stdin-watch", action="store_true")
    args = ap.parse_args(argv)

    # Windows pipes default to the ANSI code page; log lines may contain any character (voice names, paths).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    from .errors import log

    # Diagnostics for hangs (used by CI): dump every thread's stack to stderr every N seconds.
    try:
        dump_every = float(os.environ.get("VOICEAPP_FAULTHANDLER_SECONDS", "0") or 0)
    except ValueError:
        dump_every = 0
    if dump_every > 0:
        import faulthandler

        faulthandler.dump_traceback_later(dump_every, repeat=True, file=sys.stderr)

    try:
        product = json.loads(Path(args.product).read_text(encoding="utf-8"))
        product["name"], product["slug"]
    except Exception as e:
        print(f"voiceapp: cannot read product file {args.product!r} with name and slug: {e}", file=sys.stderr)
        return 2

    data_dir = Path(args.data_dir or os.environ.get("VOICEAPP_DATA_DIR") or default_data_dir(product["slug"])).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    # HF_HOME must be set before huggingface_hub is imported anywhere.
    hf_home = Path(os.environ.get("VOICEAPP_HF_HOME") or data_dir / "models").expanduser()
    hf_home.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(hf_home)

    from .backends import select_backend
    from .engine import Engine
    from .errors import ApiError
    from .httpd import App, Server
    from .model_store import ModelStore
    from .outputs import OutputStore
    from .voices import VoiceStore

    try:
        backend = select_backend()
    except ApiError as e:
        print(f"voiceapp: {e.code}: {e.message}", file=sys.stderr)
        return 3

    token = secrets.token_hex(16)
    models = ModelStore(hf_home, backend)
    outputs = OutputStore(data_dir / "outputs", product["slug"])
    voices = VoiceStore(Path(args.presets_dir) if args.presets_dir else None, data_dir / "voices")
    engine = Engine(backend, models, outputs)
    try:
        httpd = Server(("127.0.0.1", args.port), None)  # type: ignore[arg-type]
    except OSError as e:
        print(f"voiceapp: cannot listen on 127.0.0.1:{args.port} ({e}). Another program may already use that port; "
              "pick another with --port (or 0 for any free port).", file=sys.stderr)
        return 4
    port = httpd.server_address[1]
    httpd.app = App(product=product, token=token, port=port, backend=backend, models=models, engine=engine,
                    voices=voices, outputs=outputs, web_dir=Path(args.web_dir))

    def shutdown(*_):
        log("shutdown")
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)

    if not args.no_stdin_watch:
        def watch():
            try:
                sys.stdin.buffer.read()  # blocks until the parent closes the pipe
            except Exception:
                pass
            log("stdin_closed")
            shutdown()

        threading.Thread(target=watch, daemon=True, name="stdin-watch").start()

    log("starting", backend=backend.name, model_ready=models.ready, data_dir=str(data_dir), hf_home=str(hf_home))
    print("READY " + json.dumps({"port": port, "token": token}), flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
