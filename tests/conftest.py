import base64
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
from voiceapp import audio  # noqa: E402


class Client:
    def __init__(self, proc, port, token):
        self.proc, self.port, self.token = proc, port, token

    def request(self, method, path, body=None, headers=None, token=True, host=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=600)
        h = dict(headers or {})
        if token:
            h.setdefault("X-Token", self.token)
        if host:
            h["Host"] = host
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        if raw:
            return r, payload
        try:
            return r.status, (json.loads(payload) if payload else None)
        except ValueError:
            return r.status, payload


def start_server(tmp_path, hf_home, presets_dir=None, web_dir=None):
    data = tmp_path / "data"
    web = web_dir or (tmp_path / "web")
    web.mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "server"), VOICEAPP_HF_HOME=str(hf_home))
    env.pop("HF_HUB_OFFLINE", None)
    args = [sys.executable, "-m", "voiceapp", "--port", "0", "--data-dir", str(data), "--web-dir", str(web),
            "--product", str(ROOT / "product.json")]
    if presets_dir:
        args += ["--presets-dir", str(presets_dir)]
    errf = open(tmp_path / "server.err", "w")
    proc = subprocess.Popen(args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf, text=True)
    line = proc.stdout.readline()
    assert line.startswith("READY "), f"no READY line, got {line!r}; stderr: {(tmp_path / 'server.err').read_text()}"
    info = json.loads(line[6:])
    return Client(proc, info["port"], info["token"])


def stop_server(c):
    c.proc.stdin.close()  # EOF on stdin must stop the server
    try:
        c.proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        c.proc.kill()
        raise AssertionError("server did not exit on stdin EOF")


def make_preset(presets_dir: Path, pid: str, samples: np.ndarray, transcript: str):
    d = presets_dir / pid
    d.mkdir(parents=True)
    audio.write_wav(d / "reference.wav", samples)
    audio.write_wav(d / "preview.wav", samples)
    (d / "reference.txt").write_text(transcript + "\n")
    (d / "voice.json").write_text(json.dumps({"id": pid, "name": pid.title(), "description": "test preset", "origin": "test"}))


def tone(seconds, rate=24000, noise=True, silent=False):
    n = int(seconds * rate)
    t = np.arange(n) / rate
    if silent:
        return np.zeros(n, dtype=np.float32)
    # speech-ish: amplitude-modulated harmonic tone plus a little noise
    x = 0.3 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) + 0.1 * np.sin(2 * np.pi * 540 * t)
    if noise:
        x = x + 0.02 * np.random.default_rng(0).standard_normal(n)
    return x.astype(np.float32)


def b64_wav(tmp_path: Path, samples, name="clip.wav") -> str:
    p = tmp_path / name
    audio.write_wav(p, samples)
    return base64.b64encode(p.read_bytes()).decode()


@pytest.fixture
def empty_hf(tmp_path):
    d = tmp_path / "hf-empty"
    d.mkdir()
    return d


@pytest.fixture
def server(tmp_path, empty_hf):
    presets = tmp_path / "presets"
    make_preset(presets, "demo", tone(5), "this is a demo preset voice")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>hi</h1>")
    (web / "app.js").write_text("console.log(1)")
    (web / "style.css").write_text("body{}")
    (tmp_path / "secret.txt").write_text("secret")
    c = start_server(tmp_path, empty_hf, presets, web)
    c.tmp = tmp_path
    yield c
    stop_server(c)


def pytest_configure(config):
    config.addinivalue_line("markers", "real: runs the real model (slow, needs the cached model); run with -m real")


def pytest_collection_modifyitems(config, items):
    if "real" not in (config.getoption("-m") or ""):
        skip = pytest.mark.skip(reason="real-model test; run with -m real")
        for it in items:
            if "real" in it.keywords:
                it.add_marker(skip)
