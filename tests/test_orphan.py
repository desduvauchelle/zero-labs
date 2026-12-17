"""The server must exit when its parent is SIGKILLed (no graceful quit, so no stdin close by the app)."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# A parent that spawns the server with ALL three standard streams piped to itself, like the macOS app does, then
# reports the server pid and sleeps until killed. stderr piped to a dead parent was the real-world trigger: the
# stdin watcher's log line raised BrokenPipeError and the thread died before shutting the server down.
PARENT = r"""
import subprocess, sys, time
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
line = p.stdout.readline().decode()
print(line.split()[0], p.pid, flush=True)
time.sleep(600)
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie (not yet reaped, since init reaps it after the parent died) still counts as exited
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX only: SIGKILL of the parent and getppid re-parenting")
def test_server_exits_when_parent_is_sigkilled(tmp_path):
    (tmp_path / "web").mkdir()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "server"), VOICEAPP_HF_HOME=str(tmp_path / "hf"))
    server_cmd = [sys.executable, "-m", "voiceapp", "--port", "0", "--data-dir", str(tmp_path / "data"),
                  "--web-dir", str(tmp_path / "web"), "--product", str(ROOT / "product.json")]
    parent = subprocess.Popen([sys.executable, "-c", PARENT, *server_cmd], env=env, stdout=subprocess.PIPE, text=True)
    server_pid = None
    try:
        tag, pid = parent.stdout.readline().split()
        assert tag == "READY"
        server_pid = int(pid)
        assert alive(server_pid)
        parent.send_signal(signal.SIGKILL)
        parent.wait(timeout=5)
        deadline = time.time() + 5
        while alive(server_pid) and time.time() < deadline:
            time.sleep(0.1)
        assert not alive(server_pid), "server still running 5 s after its parent was SIGKILLed"
    finally:
        parent.kill()
        if server_pid and alive(server_pid):
            os.kill(server_pid, signal.SIGKILL)
