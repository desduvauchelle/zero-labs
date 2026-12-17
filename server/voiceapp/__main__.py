"""Entry point: python -m voiceapp --port 0 --data-dir D --web-dir W --presets-dir P --product product.json"""

import argparse
import json
import os
import secrets
import signal
import sys
import threading
import time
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
        def watch_windows_pipe() -> bool:
            """Windows: wait for the parent to close the stdin pipe WITHOUT a blocking read. A thread blocked in
            ReadFile on stdin made the first model load hang forever inside the loading of a scipy DLL on the
            GitHub Windows runner (stack dump + A/B run in the CI history). Returns False when stdin is no pipe."""
            import ctypes
            import msvcrt
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetFileType.argtypes = [wintypes.HANDLE]
            k32.GetFileType.restype = wintypes.DWORD
            k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                          ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            k32.PeekNamedPipe.restype = wintypes.BOOL
            fd = sys.stdin.fileno()
            handle = msvcrt.get_osfhandle(fd)
            if k32.GetFileType(handle) != 3:  # FILE_TYPE_PIPE
                return False
            avail = wintypes.DWORD(0)
            while True:
                if not k32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                    return True  # broken pipe: the parent closed its end (or exited)
                if avail.value:
                    os.read(fd, min(avail.value, 65536))  # nothing is expected on stdin; discard it
                else:
                    time.sleep(0.25)

        def watch():
            done = False
            if sys.platform == "win32":
                try:
                    done = watch_windows_pipe()
                except Exception as e:
                    log("stdin_watch_fallback", error=f"{type(e).__name__}: {e}")
            if not done:
                try:
                    sys.stdin.buffer.read()  # blocks until the parent closes the pipe
                except Exception:
                    pass
            try:
                log("stdin_closed")
            finally:
                shutdown()

        threading.Thread(target=watch, daemon=True, name="stdin-watch").start()

        if os.name == "posix":
            # Second line of defence: if the parent dies without closing our stdin (or something else holds the
            # pipe's write end open), we are re-parented (to launchd/init) and getppid() changes.
            parent = os.getppid()

            def watch_parent():
                while True:
                    time.sleep(1.0)
                    if os.getppid() != parent:
                        try:
                            log("parent_gone", old_ppid=parent, new_ppid=os.getppid())
                        finally:
                            shutdown()
                        return

            threading.Thread(target=watch_parent, daemon=True, name="parent-watch").start()

    log("starting", backend=backend.name, model_ready=models.ready, data_dir=str(data_dir), hf_home=str(hf_home))
    print("READY " + json.dumps({"port": port, "token": token}), flush=True)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
