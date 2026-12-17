"""Real-model tests. Run with:  VOICEAPP_HF_HOME=$HOME/.cache/huggingface pytest -m real -s"""
import base64
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest
from conftest import make_preset, start_server, stop_server
from voiceapp import audio

pytestmark = pytest.mark.real

SENTENCE = "The quick brown fox jumps over the lazy dog near the quiet river bank today."
TEXT = "Good morning everyone. The weather is lovely and the garden looks beautiful."
HF = Path(os.environ.get("VOICEAPP_HF_HOME") or Path.home() / ".cache/huggingface")
# Optional: a directory of "*.json" lease files ({"expires_at_ms": <epoch ms>}) written by another GPU-heavy app.
# While any lease is unexpired the real tests wait, so they never slow that app down. Unset: no waiting.
LEASES = os.environ.get("VOICEAPP_BUSY_LEASE_DIR")


def wait_for_no_call(max_wait=40 * 60):
    """Wait while another app holds an unexpired GPU lease (see LEASES)."""
    if not LEASES:
        return
    deadline = time.time() + max_wait
    while True:
        live = []
        for f in Path(LEASES).glob("*.json"):
            try:
                if json.loads(f.read_text()).get("expires_at_ms", 0) > time.time() * 1000:
                    live.append(f)
            except Exception:
                pass
        if not live:
            return
        if time.time() > deadline:
            pytest.skip("the GPU lease stayed live for 40 minutes; real tests NOT run")
        print("GPU lease live; waiting 60 s ...", file=sys.stderr, flush=True)
        time.sleep(60)


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("real")
    ref = tmp / "ref.aiff"
    subprocess.run(["say", "-o", str(ref), SENTENCE], check=True)  # writes a file, plays nothing
    wav = tmp / "ref.wav"
    subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(ref), str(wav)], check=True)
    samples, _ = audio.read_wav(wav)
    presets = tmp / "presets"
    make_preset(presets, "sayvoice", samples, SENTENCE)
    wait_for_no_call()
    c = start_server(tmp, HF, presets)
    c.tmp, c.ref_wav = tmp, wav
    st = c.request("GET", "/api/status")[1]
    assert st["model"]["state"] == "ready", f"model not found in {HF}: {st}"
    yield c
    stop_server(c)


def check_output(c, text, voice_id):
    wait_for_no_call()
    t = time.perf_counter()
    s, b = c.request("POST", "/api/generate", {"text": text, "voice_id": voice_id})
    measured = time.perf_counter() - t
    assert s == 200, b
    r, data = c.request("GET", b["audio_url"], raw=True)
    assert r.status == 200
    path = c.tmp / f"{b['id']}.wav"
    path.write_bytes(data)
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
        dur = w.getnframes() / w.getframerate()
    assert 1.0 < dur < 30.0
    x, _ = audio.read_wav(path)
    rms = float(np.sqrt((x ** 2).mean()))
    assert rms > 0.01, rms
    assert abs(b["audio_seconds"] - dur) < 0.05
    assert b["elapsed_seconds"] > 0
    assert abs(b["elapsed_seconds"] - measured) <= 0.2 * measured, (b["elapsed_seconds"], measured)
    print(f"\n[{voice_id}] elapsed={b['elapsed_seconds']:.2f}s (test measured {measured:.2f}s) audio={dur:.2f}s "
          f"RTF={b['elapsed_seconds'] / dur:.2f} included_model_load={b.get('included_model_load', False)}")
    return x, b


def words(s):
    return re.findall(r"[a-z']+", s.lower())


def assert_transcribes(x, text):
    wait_for_no_call()
    import mlx_whisper
    pcm16 = audio.resample(x, 24000, 16000).astype(np.float32)
    res = mlx_whisper.transcribe(pcm16, path_or_hf_repo="mlx-community/whisper-small-mlx", language="en")
    heard = set(words(res["text"]))
    want = words(text)
    hit = sum(1 for w in want if w in heard)
    print(f"whisper heard: {res['text'].strip()!r}  ({hit}/{len(want)} words)")
    assert hit / len(want) >= 0.7, (res["text"], text)


def test_preset_voice(real):
    x, b = check_output(real, TEXT, "sayvoice")
    assert b["included_model_load"] is True
    assert_transcribes(x, TEXT)


def test_cloned_voice(real):
    body = {"name": "Say clone", "transcript": SENTENCE, "consent": True, "filename": "ref.wav",
            "audio_base64": base64.b64encode(real.ref_wav.read_bytes()).decode()}
    s, b = real.request("POST", "/api/voices", body)
    assert s == 201, b
    x, g = check_output(real, TEXT, b["voice"]["id"])
    assert "included_model_load" not in g
    assert_transcribes(x, TEXT)
