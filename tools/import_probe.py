#!/usr/bin/env python3
"""Diagnostic: which import combinations hang? Each probe runs in its own child python with a hard timeout and a
faulthandler stack dump. Run it with the app's venv python:  <venv python> tools/import_probe.py [--timeout 90]"""
import argparse
import subprocess
import sys
import time

PROBES = {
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
        r = subprocess.run([sys.executable, "-c", wrapped], capture_output=True, text=True, timeout=a.timeout)
        out = (r.stdout + r.stderr).strip()
        print(f"[{'OK' if r.returncode == 0 else 'FAIL rc=' + str(r.returncode)}] {name}: {time.time() - t:.1f} s\n    " + out[-1800:].replace("\n", "\n    "), flush=True)
    except subprocess.TimeoutExpired:
        print(f"[HANG] {name}: no result within {a.timeout} s", flush=True)
