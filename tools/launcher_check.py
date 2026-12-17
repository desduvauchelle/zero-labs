#!/usr/bin/env python3
"""Start the real launcher (run.sh / run.ps1) as a child process, wait for its READY line, call /api/status, stop it,
and confirm the server is gone. Stdlib only. Everything after `--` is the launcher command line, e.g.

    python tools/launcher_check.py --port 8765 --log-dir out -- ./run.sh --cpu --no-open --port 8765
    python tools/launcher_check.py --port 8765 --log-dir out -- powershell -NoProfile -ExecutionPolicy Bypass -File run.ps1 -Cpu -NoOpen -Port 8765
"""
import argparse
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--log-dir", default=".")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        ap.error("give the launcher command after --")
    log_dir = Path(a.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    err = open(log_dir / "launcher.err", "wb")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL, **kw)
    lines: list[str] = []
    ready = threading.Event()

    def pump():
        for raw in proc.stdout:  # type: ignore[union-attr]
            line = raw.decode("utf-8", "replace").rstrip()
            lines.append(line)
            print("launcher:", line, flush=True)
            if line.startswith("READY "):
                ready.set()

    threading.Thread(target=pump, daemon=True).start()
    ok = False
    try:
        deadline = time.time() + a.timeout
        while not ready.is_set():
            if proc.poll() is not None:
                raise SystemExit(f"FAIL: the launcher exited with code {proc.returncode} before READY")
            if time.time() > deadline:
                raise SystemExit(f"FAIL: no READY line within {a.timeout:.0f} s")
            time.sleep(0.5)
        info = json.loads(next(l for l in lines if l.startswith("READY "))[6:])
        if info["port"] != a.port:
            raise SystemExit(f"FAIL: expected port {a.port}, server reports {info['port']}")
        conn = http.client.HTTPConnection("127.0.0.1", a.port, timeout=30)
        conn.request("GET", f"/api/status?token={info['token']}")
        r = conn.getresponse()
        body = json.loads(r.read())
        if r.status != 200:
            raise SystemExit(f"FAIL: /api/status returned {r.status}: {body}")
        print(f"status ok: backend={body['backend']} model={body['model']['state']}", flush=True)
        ok = True
    finally:
        if proc.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                else:
                    os.killpg(proc.pid, signal.SIGINT)  # what Ctrl-C does
            except Exception as e:
                print("could not stop the launcher gracefully:", e, file=sys.stderr)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                print("FAIL: launcher still running 30 s after the stop signal; killing", file=sys.stderr)
                proc.kill()
                ok = False
        err.close()
    time.sleep(2)
    if port_open(a.port):
        print(f"FAIL: port {a.port} is still open after the launcher stopped (server left running)", file=sys.stderr)
        ok = False
    tail = (log_dir / "launcher.err").read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    print("---- launcher stderr (tail) ----\n" + "\n".join(tail))
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
