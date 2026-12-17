import subprocess
import sys

import numpy as np
import pytest
from conftest import b64_wav, tone
from voiceapp import audio


def err(resp, status, code):
    s, body = resp
    assert s == status, (s, body)
    assert body["error"]["code"] == code, body
    assert body["error"]["message"]


# ---- security -------------------------------------------------------------------------
def test_status_and_product(server):
    s, b = server.request("GET", "/api/status")
    assert s == 200
    assert b["product"] == {"name": "ZeroLabs", "slug": "zero-labs"}
    assert b["model"]["state"] == "missing" and b["engine"]["state"] == "idle" and b["busy"] is False
    import platform as _pf
    import sys as _sys
    mac_arm = _sys.platform == "darwin" and _pf.machine() == "arm64"
    assert b["backend"]["name"] == ("mlx" if mac_arm else "torch")
    assert b["platform"] == (_sys.platform if _sys.platform in ("darwin", "win32") else "linux")
    assert b["backend"]["device"]


def test_token_required(server):
    err(server.request("GET", "/api/status", token=False), 401, "unauthorized")
    err(server.request("GET", "/api/status", headers={"X-Token": "wrong"}), 401, "unauthorized")
    s, _ = server.request("GET", f"/api/status?token={server.token}", token=False)
    assert s == 200


def test_host_check(server):
    err(server.request("GET", "/api/status", host="evil.example.com"), 403, "bad_host")
    err(server.request("GET", "/", host="evil.example.com:80"), 403, "bad_host")
    s, _ = server.request("GET", "/api/status", host=f"localhost:{server.port}")
    assert s == 200
    err(server.request("GET", "/api/status", host="localhost:1"), 403, "bad_host")


def test_unknown_api(server):
    err(server.request("GET", "/api/nope"), 404, "not_found")


# ---- static ---------------------------------------------------------------------------
def test_static(server):
    r, body = server.request("GET", "/", token=False, raw=True)
    assert r.status == 200 and body == b"<h1>hi</h1>" and r.getheader("Content-Type").startswith("text/html")
    r, _ = server.request("GET", "/app.js", token=False, raw=True)
    assert r.getheader("Content-Type").startswith("text/javascript")
    r, _ = server.request("GET", "/style.css", token=False, raw=True)
    assert r.getheader("Content-Type").startswith("text/css")
    assert server.request("GET", "/missing.js", token=False)[0] == 404


@pytest.mark.parametrize("p", ["/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/%2e%2e%2fsecret.txt", "/a/../../secret.txt"])
def test_traversal(server, p):
    r, body = server.request("GET", p, token=False, raw=True)
    assert r.status in (400, 403, 404) and b"secret" not in body


def test_placeholder_when_no_index(tmp_path, empty_hf):
    from conftest import start_server, stop_server
    c = start_server(tmp_path, empty_hf, None, tmp_path / "emptyweb")
    try:
        r, body = c.request("GET", "/", token=False, raw=True)
        assert r.status == 200 and b"ZeroLabs" in body
    finally:
        stop_server(c)


# ---- voices ---------------------------------------------------------------------------
def clone_body(tmp_path, samples, **kw):
    body = {"name": "My voice", "transcript": "this is what I say in the clip", "consent": True,
            "filename": "me.wav", "audio_base64": b64_wav(tmp_path, samples)}
    body.update(kw)
    return body


def test_list_presets_and_preview(server):
    s, b = server.request("GET", "/api/voices")
    v = b["voices"][0]
    assert v["id"] == "demo" and v["kind"] == "preset" and v["preview_url"] == "/api/voices/demo/preview.wav"
    r, data = server.request("GET", "/api/voices/demo/preview.wav", raw=True)
    assert r.status == 200 and r.getheader("Content-Type") == "audio/wav" and data[:4] == b"RIFF"


def test_import_validation(server):
    t = server.tmp
    req = lambda body: server.request("POST", "/api/voices", body)  # noqa: E731
    err(req(clone_body(t, tone(6), consent=False)), 400, "consent_required")
    err(req(clone_body(t, tone(6), consent="true")), 400, "consent_required")
    err(req(clone_body(t, tone(6), name="")), 400, "name_required")
    err(req(clone_body(t, tone(6), name="x" * 41)), 400, "name_required")
    err(req(clone_body(t, tone(6), transcript="two words")), 400, "transcript_required")
    err(req(clone_body(t, tone(1.5))), 400, "audio_too_short")
    err(req(clone_body(t, tone(31))), 400, "audio_too_long")
    err(req(clone_body(t, tone(6, silent=True))), 400, "audio_silent")
    err(req(clone_body(t, tone(6), audio_base64="aGVsbG8gd29ybGQ=", filename="x.mp3")), 400, "audio_unreadable")
    err(req(clone_body(t, tone(6), audio_base64="")), 400, "audio_unreadable")
    big = "A" * (26 * 1024 * 1024 * 4 // 3)
    err(req(clone_body(t, tone(6), audio_base64=big)), 413, "file_too_large")
    assert len(server.request("GET", "/api/voices")[1]["voices"]) == 1  # nothing was stored


def test_import_valid_and_delete(server):
    t = server.tmp
    padded = np.concatenate([np.zeros(24000, np.float32), tone(6) * 0.2, np.zeros(24000, np.float32)])
    s, b = server.request("POST", "/api/voices", clone_body(t, padded))
    assert s == 201, b
    v = b["voice"]
    assert v["kind"] == "clone" and v["name"] == "My voice" and v["id"].startswith("my-voice-") and v["preview_url"] is None
    stored = list((t / "data" / "voices" / v["id"]).iterdir())
    assert {p.name for p in stored} == {"reference.wav", "reference.txt", "voice.json"}
    samples, rate = audio.read_wav(t / "data" / "voices" / v["id"] / "reference.wav")
    assert rate == 24000
    assert 6.0 < len(samples) / rate < 6.5  # 2 s of padding trimmed (small margin kept)
    assert abs(20 * np.log10(np.abs(samples).max()) - (-1.0)) < 0.1  # peak normalised to -1 dBFS
    assert [x["id"] for x in server.request("GET", "/api/voices")[1]["voices"]][-1] == v["id"]
    assert server.request("DELETE", f"/api/voices/{v['id']}")[0] == 204
    assert not (t / "data" / "voices" / v["id"]).exists()
    err(server.request("DELETE", f"/api/voices/{v['id']}"), 404, "voice_not_found")


@pytest.mark.skipif(sys.platform != "darwin", reason="builds an .m4a with macOS afconvert and decodes it with afconvert")
def test_import_m4a(server):
    t = server.tmp
    audio.write_wav(t / "a.wav", tone(6))
    subprocess.run(["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", str(t / "a.wav"), str(t / "a.m4a")], check=True, capture_output=True, timeout=60)
    import base64
    body = {"name": "M4A", "transcript": "some words in an m4a clip", "consent": True, "filename": "a.m4a",
            "audio_base64": base64.b64encode((t / "a.m4a").read_bytes()).decode()}
    s, b = server.request("POST", "/api/voices", body)
    assert s == 201, b


def test_preset_readonly(server):
    err(server.request("DELETE", "/api/voices/demo"), 403, "preset_readonly")
    err(server.request("DELETE", "/api/voices/nonexistent"), 404, "voice_not_found")
    assert server.request("GET", "/api/voices")[1]["voices"][0]["id"] == "demo"


# ---- generate errors ------------------------------------------------------------------
def test_generate_errors(server):
    gen = lambda body: server.request("POST", "/api/generate", body)  # noqa: E731
    err(gen({"text": "", "voice_id": "demo"}), 400, "text_required")
    err(gen({"voice_id": "demo"}), 400, "text_required")
    err(gen({"text": "x" * 5001, "voice_id": "demo"}), 400, "text_too_long")
    err(gen({"text": "hello there", "voice_id": "ghost"}), 404, "voice_not_found")
    err(gen({"text": "hello there", "voice_id": "demo"}), 409, "model_missing")
    r, _ = server.request("POST", "/api/generate", raw=True, headers={"Content-Type": "application/json"})
    assert r.status == 400


def test_model_download_endpoint_reports_state(server):
    # No network assumed: just check it accepts and the status reflects an active or failed attempt.
    s, _ = server.request("POST", "/api/model/download")
    assert s == 202
    st = server.request("GET", "/api/status")[1]["model"]["state"]
    assert st in ("downloading", "error", "missing")


# ---- outputs / range ------------------------------------------------------------------
def test_outputs_range_and_download(server):
    out = server.tmp / "data" / "outputs"
    out.mkdir(parents=True, exist_ok=True)
    audio.write_wav(out / "20260101000000abc123.wav", tone(2))
    (out / "20260101000000abc123.json").write_text('{"voice_id":"demo","voice_name":"Demo","created":"20260101-000000"}')
    oid = "20260101000000abc123"
    size = (out / f"{oid}.wav").stat().st_size
    r, full = server.request("GET", f"/api/outputs/{oid}.wav", raw=True)
    assert r.status == 200 and len(full) == size and r.getheader("Accept-Ranges") == "bytes"
    r, part = server.request("GET", f"/api/outputs/{oid}.wav", headers={"Range": "bytes=0-99"}, raw=True)
    assert r.status == 206 and part == full[:100] and r.getheader("Content-Range") == f"bytes 0-99/{size}"
    r, part = server.request("GET", f"/api/outputs/{oid}.wav", headers={"Range": "bytes=100-"}, raw=True)
    assert r.status == 206 and part == full[100:]
    r, part = server.request("GET", f"/api/outputs/{oid}.wav", headers={"Range": "bytes=-50"}, raw=True)
    assert r.status == 206 and part == full[-50:]
    r, _ = server.request("GET", f"/api/outputs/{oid}.wav", headers={"Range": f"bytes={size + 5}-"}, raw=True)
    assert r.status == 416
    r, _ = server.request("GET", f"/api/outputs/{oid}.wav?download=1", raw=True)
    assert r.getheader("Content-Disposition") == f'attachment; filename="zero-labs-demo-20260101-000000.wav"'
    s, b = server.request("GET", f"/api/outputs/{oid}/path")
    assert s == 200 and b["path"].endswith(f"{oid}.wav") and b["suggested_name"] == "zero-labs-demo-20260101-000000.wav"
    err(server.request("GET", "/api/outputs/nothere123.wav"), 404, "output_not_found")
    err(server.request("GET", "/api/outputs/..%2f..%2fx.wav"), 404, "output_not_found")


# ---- unit -----------------------------------------------------------------------------
def test_split_sentences():
    from voiceapp.engine import split_sentences
    assert split_sentences("Hello there. How are you? Fine!\nNew line here.") == ["Hello there.", "How are you?", "Fine! New line here."]  # short fragments are glued on
    long = ("word " * 200).strip() + "."
    assert all(len(p) <= 300 for p in split_sentences(long))


def test_resample_and_trim():
    x = tone(1, 16000)
    y = audio.resample(x, 16000, 24000)
    assert abs(len(y) - 24000) <= 2
    padded = np.concatenate([np.zeros(24000, np.float32), tone(1), np.zeros(24000, np.float32)])
    assert len(audio.trim_silence(padded)) < 24000 * 1.3


def test_model_download_runs_in_a_child_process_and_reports_errors(tmp_path):
    """The download worker is a separate process (so Hugging Face's pooled sockets die with it).
    An invalid repo id fails inside it before any network call; the failure must reach the model state."""
    import time

    import pytest

    pytest.importorskip("huggingface_hub")  # the unit CI job installs only the test requirements
    from voiceapp.model_store import ModelStore

    class StubBackend:
        repo_ids = ["not a valid repo id!!"]
        model_id = "stub"

        def check_snapshot(self, repo_id, snap):
            return True

    store = ModelStore(tmp_path, StubBackend())
    store.start_download()
    deadline = time.time() + 60
    while store.snapshot()["state"] == "downloading" and time.time() < deadline:
        time.sleep(0.2)
    snap = store.snapshot()
    assert snap["state"] == "error"
    assert "look up the model size" in snap["error"]
