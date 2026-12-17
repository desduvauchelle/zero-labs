#!/usr/bin/env python3
"""End-to-end runtime check of the real app: starts the server, downloads the model, generates speech with every
preset and with an imported clone, exports the audio and validates it. Single source of truth for CI and humans.

Needs only the standard library and numpy; run it with the app's own venv python (the one the launcher created):

    <data dir>/venv/bin/python tools/smoke_test.py --out-dir smoke-out           (Windows: venv\\Scripts\\python.exe)

Exit code 0 only when every step passed. Writes smoke-report.json, copies the generated WAVs to --out-dir, and (when
$GITHUB_STEP_SUMMARY is set) appends a markdown table to it.
"""

import argparse
import base64
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SENTENCE = "The quick brown fox jumps over the lazy dog."
SILENCE_RMS = 10 ** (-50 / 20)
GENERATE_TIMEOUT = 1200.0


class Check(Exception):
    pass


# ---- WAV validation --------------------------------------------------------------------------------
def validate_wav(data: bytes, expect_rate: int = 24000, min_s: float = 0.5, max_s: float = 60.0) -> dict:
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise Check(f"not a RIFF/WAVE file (starts with {data[:12]!r})")
    import io

    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
    except Exception as e:
        raise Check(f"cannot parse WAV: {type(e).__name__}: {e}")
    if ch != 1:
        raise Check(f"expected mono, got {ch} channels")
    if width != 2:
        raise Check(f"expected 16-bit, got {width * 8}-bit")
    if rate != expect_rate:
        raise Check(f"expected {expect_rate} Hz, got {rate} Hz")
    seconds = n / rate
    if not (min_s <= seconds <= max_s):
        raise Check(f"duration {seconds:.2f} s is outside {min_s}-{max_s} s")
    pcm = np.frombuffer(raw, dtype="<i2")
    x = pcm.astype(np.float64) / 32768.0
    rms = float(np.sqrt(np.mean(x ** 2)))
    peak = float(np.max(np.abs(x)))
    if rms < SILENCE_RMS:
        raise Check(f"audio is silent (rms {20 * np.log10(max(rms, 1e-9)):.1f} dBFS)")
    clipped = float(np.mean(np.abs(pcm) >= 32760))
    if clipped > 0.005:
        raise Check(f"audio is clipped flat ({clipped * 100:.2f}% of samples at full scale)")
    if float(np.std(x)) < 1e-4:
        raise Check("audio is constant (no signal)")
    return {"seconds": round(seconds, 3), "rate": rate, "rms_dbfs": round(20 * np.log10(rms), 1),
            "peak_dbfs": round(20 * np.log10(max(peak, 1e-9)), 1), "clipped_fraction": round(clipped, 6)}


# ---- server handle ---------------------------------------------------------------------------------------
class Server:
    def __init__(self, python, data_dir: Path, err_path: Path, port: int, presets_dir: Path | None = None, extra_args: list[str] | None = None):
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(ROOT / "server"), os.environ.get("PYTHONPATH")])), PYTHONUTF8="1", PYTHONUNBUFFERED="1",
                   HF_HUB_DISABLE_SYMLINKS_WARNING="1")
        env.setdefault("VOICEAPP_FAULTHANDLER_SECONDS", "240")  # if the server hangs, its log gets a stack dump of every thread
        args = [python, "-m", "voiceapp", "--port", str(port), "--data-dir", str(data_dir), "--web-dir", str(ROOT / "web"),
                "--presets-dir", str(presets_dir or (ROOT / "voices" / "presets")), "--product", str(ROOT / "product.json")] + list(extra_args or [])
        self.err_path = err_path
        self.err_file = open(err_path, "wb")
        self.proc = subprocess.Popen(args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err_file)
        self.ready_line: str | None = None
        self.stdout_lines: list[str] = []
        self._ev = threading.Event()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        self.port = 0
        self.token = ""

    def _read_stdout(self):
        for raw in self.proc.stdout:  # type: ignore[union-attr]
            line = raw.decode("utf-8", "replace").rstrip()
            self.stdout_lines.append(line)
            if line.startswith("READY ") and self.ready_line is None:
                self.ready_line = line
                self._ev.set()
        self._ev.set()  # EOF

    def wait_ready(self, timeout: float):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._ev.wait(1.0):
                break
            if self.proc.poll() is not None:
                break
        if not self.ready_line:
            raise Check(f"server never printed READY (exit code {self.proc.poll()}, stdout so far: {self.stdout_lines[:5]})")
        info = json.loads(self.ready_line[6:])
        self.port, self.token = int(info["port"]), info["token"]

    def request(self, method, path, body=None, timeout=60.0, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            headers = {"X-Token": self.token}
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            payload = r.read()
        finally:
            conn.close()
        if raw:
            return r, payload
        try:
            return r.status, (json.loads(payload) if payload else None)
        except ValueError:
            return r.status, payload

    def stop(self) -> int | None:
        """Close stdin (the documented way to quit), wait for exit; kill if it does not exit."""
        try:
            self.proc.stdin.close()  # type: ignore[union-attr]
        except Exception:
            pass
        try:
            rc = self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            rc = None
        self.err_file.close()
        return rc


# ---- host facts and memory sampling -------------------------------------------------------------------
def cpu_model() -> str:
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        if sys.platform == "darwin":
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=10).stdout.strip()
        if sys.platform == "win32":
            return os.environ.get("PROCESSOR_IDENTIFIER", "") or platform.processor()
    except Exception:
        pass
    return platform.processor() or "unknown"


def lib_versions() -> dict:
    """Versions of the ML libraries visible to THIS python (the app's venv)."""
    out = {}
    try:
        import torch  # type: ignore

        out["torch"] = torch.__version__
        out["torch_cuda_available"] = bool(torch.cuda.is_available())
    except Exception as e:
        out["torch"] = f"not importable ({type(e).__name__})"
    try:
        import importlib.metadata as md

        for pkg in ("qwen-tts", "transformers", "mlx", "mlx-audio"):
            try:
                out[pkg] = md.version(pkg)
            except md.PackageNotFoundError:
                pass
    except Exception:
        pass
    return out


class RssSampler:
    """Peak resident memory of the server process tree (needs psutil, which the torch environment has)."""

    def __init__(self, pid: int):
        self.pid, self.peak, self.error = pid, 0, None
        self._stop = threading.Event()
        try:
            import psutil  # type: ignore

            self._ps = psutil
        except Exception as e:
            self._ps, self.error = None, f"psutil not importable ({type(e).__name__})"
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        ps = self._ps
        while not self._stop.is_set():
            try:
                p = ps.Process(self.pid)
                total = sum(c.memory_info().rss for c in [p] + p.children(recursive=True))
                self.peak = max(self.peak, total)
            except Exception:
                pass
            self._stop.wait(0.5)

    def stop(self):
        self._stop.set()


# ---- the run ------------------------------------------------------------------------------------------------
class Run:
    def __init__(self, a):
        self.a = a
        self.steps: list[dict] = []
        self.generations: list[dict] = []
        self.info: dict = {}
        self.texts: dict[str, str] = {}  # wav file name -> requested text (written to texts.json for transcribe_check.py)
        self.failed = False

    def step(self, name):
        run = self

        class Ctx:
            def __enter__(self):
                self.t = time.perf_counter()
                print(f"\n== {name}", flush=True)
                return self

            def __exit__(self, et, ev, tb):
                dt = round(time.perf_counter() - self.t, 2)
                if et is None:
                    run.steps.append({"step": name, "ok": True, "seconds": dt})
                    print(f"   PASS ({dt}s)", flush=True)
                    return False
                detail = str(ev) if isinstance(ev, Check) else f"{et.__name__}: {ev}"
                run.steps.append({"step": name, "ok": False, "seconds": dt, "error": detail})
                run.failed = True
                print(f"   FAIL: {detail}", flush=True)
                return True  # keep going; later steps decide whether they can run

        return Ctx()


def expect(cond, msg):
    if not cond:
        raise Check(msg)


def api_ok(resp, status, what):
    s, body = resp
    if s != status:
        raise Check(f"{what}: expected HTTP {status}, got {s}: {body if not isinstance(body, bytes) else body[:200]!r}")
    return body


def synthetic_reference(path: Path) -> str:
    """A 6 s speech-like signal used only when there are no preset voices."""
    rate = 24000
    t = np.arange(int(6 * rate)) / rate
    x = 0.3 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) + 0.1 * np.sin(2 * np.pi * 540 * t)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return "this is a synthetic test voice used for a smoke test"


def generate_and_check(run: Run, srv: Server, label: str, voice_id: str, out_dir: Path, text: str):
    t0 = time.perf_counter()
    body = api_ok(srv.request("POST", "/api/generate", {"text": text, "voice_id": voice_id}, timeout=GENERATE_TIMEOUT), 200, f"generate {label}")
    wall = time.perf_counter() - t0
    for k in ("id", "audio_url", "elapsed_seconds", "audio_seconds", "sample_rate"):
        expect(k in body, f"generate response lacks {k!r}: {body}")
    r, data = srv.request("GET", f"/api/outputs/{body['id']}.wav?download=1", raw=True)
    expect(r.status == 200, f"export download returned HTTP {r.status}")
    cd = r.getheader("Content-Disposition") or ""
    expect(cd.startswith("attachment") and ".wav" in cd, f"export lacks an attachment Content-Disposition: {cd!r}")
    stats = validate_wav(data)
    expect(abs(stats["seconds"] - body["audio_seconds"]) < 0.1,
           f"audio_seconds {body['audio_seconds']} disagrees with the WAV duration {stats['seconds']}")
    el = float(body["elapsed_seconds"])
    expect(abs(el - wall) <= 0.25 * wall + 0.3, f"elapsed_seconds {el:.2f} differs from measured wall time {wall:.2f} by more than 25%")
    out_dir.mkdir(parents=True, exist_ok=True)
    wav_path = out_dir / f"{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')}.wav"
    wav_path.write_bytes(data)
    rec = {"label": label, "voice_id": voice_id, "text": text, "elapsed_seconds": el, "wall_seconds": round(wall, 2),
           "audio_seconds": stats["seconds"], "rtf": round(el / stats["seconds"], 2), "rms_dbfs": stats["rms_dbfs"],
           "included_model_load": bool(body.get("included_model_load")), "file": wav_path.name}
    run.generations.append(rec)
    run.texts[wav_path.name] = text
    print(f"   {label}: {stats['seconds']} s of audio in {el:.1f} s (RTF {rec['rtf']}, model load included: {rec['included_model_load']})", flush=True)
    return wav_path


def transcribe(path: Path) -> str | None:
    try:
        import faster_whisper  # type: ignore

        model = faster_whisper.WhisperModel("tiny.en", device="cpu", compute_type="int8")
        segs, _ = model.transcribe(str(path), language="en")
        return " ".join(s.text for s in segs)
    except ImportError:
        pass
    try:
        import mlx_whisper  # type: ignore

        return mlx_whisper.transcribe(str(path))["text"]
    except ImportError:
        pass
    try:
        import whisper  # type: ignore

        return whisper.load_model("tiny.en").transcribe(str(path))["text"]
    except ImportError:
        return None


def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", s.lower())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data-dir", help="data directory for the server (default: a fresh temp dir, deleted afterwards)")
    ap.add_argument("--out-dir", default="smoke-out", help="where generated WAVs and the server log are copied")
    ap.add_argument("--report", help="path of smoke-report.json (default: <out-dir>/smoke-report.json)")
    ap.add_argument("--python", default=sys.executable, help="python used to start the server (default: this one)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--timeout-minutes", type=float, default=30, help="model download timeout")
    ap.add_argument("--allow-no-presets", action="store_true", help="do not fail when fewer than 2 preset voices exist yet")
    ap.add_argument("--clone-ref", help="reference WAV to import as a clone (default: the first preset's reference.wav)")
    ap.add_argument("--clone-text", help="text file with the transcript of --clone-ref")
    ap.add_argument("--text", default=SENTENCE, help="sentence to synthesise")
    ap.add_argument("--server-arg", action="append", default=[], help="extra argument for the server (repeatable), for diagnostics")
    ap.add_argument("--generate-timeout", type=float, default=1200, help="seconds to wait for one generation")
    ap.add_argument("--transcribe", action="store_true", help="transcribe outputs when a whisper package is importable")
    a = ap.parse_args()
    global GENERATE_TIMEOUT
    GENERATE_TIMEOUT = a.generate_timeout

    out_dir = Path(a.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = Path(a.report) if a.report else out_dir / "smoke-report.json"
    temp_data = None
    if a.data_dir:
        data_dir = Path(a.data_dir).resolve()
    else:
        temp_data = tempfile.mkdtemp(prefix="smoke-data-")
        data_dir = Path(temp_data)
    err_path = out_dir / "server.log"

    run = Run(a)
    run.info = {"platform": sys.platform, "platform_detail": platform.platform(), "machine": platform.machine(),
                "python": sys.version.split()[0], "python_executable": a.python, "data_dir": str(data_dir),
                "cpu_count": os.cpu_count(), "cpu_model": cpu_model(), "os_image": os.environ.get("ImageOS", "") + " " + os.environ.get("ImageVersion", ""),
                **lib_versions()}
    srv: Server | None = None
    rss: RssSampler | None = None
    exit_code: int | None = None
    wavs: list[tuple[str, Path, str]] = []
    try:
        with run.step("start server"):
            srv = Server(a.python, data_dir, err_path, a.port, extra_args=a.server_arg)
            srv.wait_ready(300)
            rss = RssSampler(srv.proc.pid)
            print(f"   READY on port {srv.port}")
    except Exception as e:
        run.failed = True
        print(f"   FAIL (could not start): {type(e).__name__}: {e}")

    voices: list[dict] = []
    if srv and srv.port:
        try:
            with run.step("status"):
                st = api_ok(srv.request("GET", "/api/status"), 200, "status")
                run.info.update({"backend": st["backend"]["name"], "device_planned": st["backend"]["device"],
                                 "model_id": st["backend"]["model_id"], "server_platform": st["platform"],
                                 "model_state_at_start": st["model"]["state"]})
                print(f"   product={st['product']['name']} backend={st['backend']['name']} device={st['backend']['device']} "
                      f"platform={st['platform']} model={st['model']['id']} state={st['model']['state']}")
                expect(st["engine"]["state"] == "idle", f"engine state at start is {st['engine']['state']!r}")

            with run.step("voices and previews"):
                voices = api_ok(srv.request("GET", "/api/voices"), 200, "voices")["voices"]
                presets = [v for v in voices if v["kind"] == "preset"]
                print(f"   {len(presets)} preset voice(s): {[v['id'] for v in presets]}")
                if len(presets) < 2 and not a.allow_no_presets:
                    raise Check(f"expected at least 2 preset voices, found {len(presets)}")
                for v in presets:
                    expect(v["preview_url"], f"preset {v['id']} has no preview_url")
                    r, data = srv.request("GET", v["preview_url"], raw=True)
                    expect(r.status == 200, f"preview of {v['id']} returned HTTP {r.status}")
                    validate_wav(data)
                    print(f"   preview {v['id']}: valid WAV")

            with run.step("model download"):
                s0 = api_ok(srv.request("GET", "/api/status"), 200, "status")["model"]
                run.info["model_cached_at_start"] = s0["state"] == "ready"
                print("   model already present (cache hit): ready immediately" if s0["state"] == "ready"
                      else "   model not present: downloading from Hugging Face")
                t0 = time.time()
                body = api_ok(srv.request("POST", "/api/model/download"), 202, "model download")
                last_print = 0.0
                deadline = t0 + a.timeout_minutes * 60
                while True:
                    m = api_ok(srv.request("GET", "/api/status"), 200, "status")["model"]
                    if m["state"] == "ready":
                        break
                    if m["state"] == "error":
                        raise Check(f"model download failed: {m['error']}")
                    if time.time() > deadline:
                        raise Check(f"model download did not finish within {a.timeout_minutes} minutes (state {m['state']}, "
                                    f"{m['downloaded_bytes']}/{m['total_bytes']} bytes)")
                    if time.time() - last_print >= 15:
                        last_print = time.time()
                        tot = m["total_bytes"] or 1
                        print(f"   {m['state']}: {m['downloaded_bytes'] / 1e6:.0f}/{m['total_bytes'] / 1e6:.0f} MB "
                              f"({100 * m['downloaded_bytes'] / tot:.0f}%), {time.time() - t0:.0f}s", flush=True)
                    time.sleep(2)
                run.info["model_download_seconds"] = round(time.time() - t0, 1)
                print(f"   model ready after {run.info['model_download_seconds']} s")

            presets = [v for v in voices if v["kind"] == "preset"]
            ref_wav, ref_txt = None, None
            if a.clone_ref:
                ref_wav = Path(a.clone_ref)
                ref_txt = Path(a.clone_text).read_text(encoding="utf-8").strip() if a.clone_text else None
                if ref_txt is None:
                    run.failed = True
                    print("   FAIL: --clone-ref needs --clone-text")
            elif presets:
                pdir = ROOT / "voices" / "presets" / presets[0]["id"]
                if (pdir / "reference.wav").is_file():
                    ref_wav, ref_txt = pdir / "reference.wav", (pdir / "reference.txt").read_text(encoding="utf-8").strip()
            synthetic_id = None
            if not presets:
                with run.step("synthetic reference voice (no presets exist)"):
                    sref = out_dir / "synthetic-reference.wav"
                    txt = synthetic_reference(sref)
                    b = api_ok(srv.request("POST", "/api/voices", {
                        "name": "Synthetic", "transcript": txt, "consent": True, "filename": "synthetic.wav",
                        "audio_base64": base64.b64encode(sref.read_bytes()).decode()}), 201, "import synthetic")
                    synthetic_id = b["voice"]["id"]
                    run.info["synthetic_reference"] = True
                if synthetic_id and ref_wav is None:
                    ref_wav, ref_txt = sref, txt

            if presets:
                for v in presets:
                    with run.step(f"generate with preset {v['id']}"):
                        p = generate_and_check(run, srv, f"preset {v['id']}", v["id"], out_dir, a.text)
                        wavs.append((f"preset {v['id']}", p, a.text))
            elif synthetic_id:
                with run.step("generate with the synthetic voice"):
                    p = generate_and_check(run, srv, "synthetic voice", synthetic_id, out_dir, a.text)
                    wavs.append(("synthetic voice", p, a.text))

            if ref_wav and ref_txt:
                clone_id = None
                with run.step("import clone from a sample"):
                    b = api_ok(srv.request("POST", "/api/voices", {
                        "name": "Smoke clone", "transcript": ref_txt, "consent": True, "filename": ref_wav.name,
                        "audio_base64": base64.b64encode(ref_wav.read_bytes()).decode()}, timeout=120), 201, "import clone")
                    clone_id = b["voice"]["id"]
                    expect(b["voice"]["kind"] == "clone", f"imported voice has kind {b['voice']['kind']!r}")
                    print(f"   imported {ref_wav.name} as {clone_id}")
                if clone_id:
                    with run.step("generate with the clone"):
                        p = generate_and_check(run, srv, "clone", clone_id, out_dir, a.text)
                        wavs.append(("clone", p, a.text))
                    with run.step("delete the clone"):
                        s, _ = srv.request("DELETE", f"/api/voices/{clone_id}")
                        expect(s == 204, f"DELETE returned HTTP {s}")
                        ids = [v["id"] for v in api_ok(srv.request("GET", "/api/voices"), 200, "voices")["voices"]]
                        expect(clone_id not in ids, "the clone is still listed after DELETE")
                        s2, _ = srv.request("DELETE", f"/api/voices/{clone_id}")
                        expect(s2 == 404, f"second DELETE returned HTTP {s2}, expected 404")
                        expect(not (data_dir / "voices" / clone_id).exists(), "the clone folder still exists on disk")
            elif not a.allow_no_presets or a.clone_ref:
                run.steps.append({"step": "clone import", "ok": False, "error": "no reference sample available"})
                run.failed = True
                print("\n== clone import\n   FAIL: no reference sample available")
            if synthetic_id:
                srv.request("DELETE", f"/api/voices/{synthetic_id}")

            st = api_ok(srv.request("GET", "/api/status"), 200, "status")
            run.info["device"] = st["backend"]["device"]
            run.info["engine_state_end"] = st["engine"]["state"]
            print(f"\n   device after load: {st['backend']['device']}  engine: {st['engine']['state']}")

            if a.transcribe:
                with run.step("transcription check"):
                    checked = 0
                    for label, p, text in wavs:
                        got = transcribe(p)
                        if got is None:
                            print("   transcription check skipped (no faster_whisper / mlx_whisper / whisper importable)")
                            break
                        want = words(text)
                        have = set(words(got))
                        overlap = sum(1 for w in want if w in have) / max(1, len(want))
                        print(f"   {label}: heard {got.strip()!r} (overlap {overlap:.0%})")
                        expect(overlap >= 0.6, f"{label}: word overlap {overlap:.0%} is below 60% (heard {got.strip()!r})")
                        checked += 1
        except Exception as e:  # a bug in this script or an unexpected failure outside a step
            run.failed = True
            run.steps.append({"step": "smoke test internal", "ok": False, "error": f"{type(e).__name__}: {e}"})
            print(f"   FAIL (unexpected): {type(e).__name__}: {e}")

    # ---- shutdown ---------------------------------------------------------------------------------------
    if srv:
        with run.step("shut the server down"):
            exit_code = srv.stop()
            run.info["server_exit_code"] = exit_code
            expect(exit_code is not None, "the server did not exit within 30 s of stdin EOF and had to be killed")
            expect(exit_code == 0, f"the server exited with code {exit_code}")
            print(f"   server exited with code {exit_code}")
        if run.failed and err_path.is_file():
            lines = err_path.read_text(encoding="utf-8", errors="replace").splitlines()
            print("\n---- server stderr (last 80 lines) ----")
            print("\n".join(lines[-80:]))
            print("---- end of server stderr ----")

    if rss:
        rss.stop()
        run.info["server_peak_rss_mb"] = round(rss.peak / 1e6) if rss.peak else None
        if rss.error:
            run.info["rss_note"] = rss.error
    (out_dir / "texts.json").write_text(json.dumps(run.texts, indent=2), encoding="utf-8")

    ok = not run.failed and bool(run.steps)
    report = {"ok": ok, **run.info, "steps": run.steps, "generations": run.generations,
              "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nReport written to {report_path}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### Smoke test: {run.info.get('platform')} / {run.info.get('backend')} / {run.info.get('device')}"
                    f" - {'PASS' if ok else 'FAIL'}\n\n")
            f.write(f"- OS image: {run.info.get('os_image', '').strip() or run.info.get('platform_detail')} ({run.info.get('platform_detail')})\n"
                    f"- CPU: {run.info.get('cpu_model')} ({run.info.get('cpu_count')} logical)\n"
                    f"- Python {run.info.get('python')}, torch {run.info.get('torch')}, qwen-tts {run.info.get('qwen-tts')}, mlx {run.info.get('mlx')}\n"
                    f"- Backend {run.info.get('backend')}, device {run.info.get('device')}, model {run.info.get('model_id')}\n"
                    f"- Model cached at start: {run.info.get('model_cached_at_start')}, download {run.info.get('model_download_seconds')} s\n"
                    f"- Server peak RSS: {run.info.get('server_peak_rss_mb')} MB {run.info.get('rss_note', '')}\n\n")
            f.write("| generation | elapsed s | audio s | RTF | includes model load |\n|---|---|---|---|---|\n")
            for g in run.generations:
                f.write(f"| {g['label']} | {g['elapsed_seconds']:.1f} | {g['audio_seconds']} | {g['rtf']} | {g['included_model_load']} |\n")
            bad = [s for s in run.steps if not s["ok"]]
            if bad:
                f.write("\nFailed steps:\n\n" + "\n".join(f"- {s['step']}: {s.get('error')}" for s in bad) + "\n")
            f.write("\n")

    if temp_data:
        shutil.rmtree(temp_data, ignore_errors=True)
    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
