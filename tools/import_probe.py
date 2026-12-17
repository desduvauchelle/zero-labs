#!/usr/bin/env python3
"""Diagnostic: which import combinations hang? Each probe runs in its own child python with a hard timeout and a
faulthandler stack dump. Run it with the app's venv python:  <venv python> tools/import_probe.py [--timeout 90]"""
import argparse
import subprocess
import sys
import time

WATCH = "import threading, sys, time\nthreading.Thread(target=lambda: sys.stdin.buffer.read(), daemon=True).start()\ntime.sleep(1)\n"
PROBES = {
    "stdin-watch thread + main-thread import of torch, scipy.linalg.blas": WATCH + "import torch; import scipy.linalg.blas",
    "stdin-watch thread + worker-thread import of torch, scipy.linalg.blas": WATCH + "import torch\ndef f():\n    import scipy.linalg.blas\nt = threading.Thread(target=f); t.start(); t.join()",
    "stdin-watch thread + worker-thread import of qwen_tts": WATCH + "def f():\n    import torch, qwen_tts\nt = threading.Thread(target=f); t.start(); t.join()",
    "scipy.linalg.blas alone": "import scipy.linalg.blas",
    "torch then scipy.linalg.blas": "import torch; import scipy.linalg.blas",
    "scipy.linalg.blas then torch": "import scipy.linalg.blas; import torch",
    "torch then scipy.linalg.blas in a thread": "import torch, threading\ndef f():\n    import scipy.linalg.blas\nt = threading.Thread(target=f); t.start(); t.join()",
    "sklearn": "import sklearn",
    "torch then transformers.generation": "import torch; import transformers.generation.candidate_generator",
    "torch then qwen_tts": "import torch; import qwen_tts",
    "qwen_tts alone": "import qwen_tts",
}

ap = argparse.ArgumentParser()
ap.add_argument("--timeout", type=int, default=90)
a = ap.parse_args()
print("python", sys.version, flush=True)
for name, code in PROBES.items():
    wrapped = f"import faulthandler; faulthandler.dump_traceback_later({a.timeout - 10}, exit=True)\n{code}\nprint('imported ok')"
    t = time.time()
    try:
        # stdin is an open pipe, like the server's (the parent closes it to ask the server to quit)
        p = subprocess.Popen([sys.executable, "-c", wrapped], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            out, _ = p.communicate(timeout=a.timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            raise
        out = (out or "").strip()
        print(f"[{'OK' if p.returncode == 0 else 'FAIL rc=' + str(p.returncode)}] {name}: {time.time() - t:.1f} s\n    " + out[-1800:].replace("\n", "\n    "), flush=True)
    except subprocess.TimeoutExpired:
        print(f"[HANG] {name}: no result within {a.timeout} s", flush=True)
