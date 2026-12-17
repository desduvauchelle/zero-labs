#!/usr/bin/env python3
"""Builds the bundled preset voices, fully synthetic (no real speaker is involved), and their preview clips.

  1. Qwen3-TTS 1.7B VoiceDesign (Apache-2.0) synthesises one reference clip per voice from a text description.
     Up to 3 takes (different seeds) per voice; the take whose faster-whisper transcript best matches the text
     and whose duration is 6-14 s is kept. Fails loudly when no take qualifies.
  2. Writes voices/presets/<id>/{reference.wav, reference.txt, voice.json}.
  3. Starts the real app server (torch backend, Base model) on those presets and generates each preview.wav the
     way the app does (POST /api/generate), then validates and transcribes it.

Run with the APP's python (the venv the launcher built: torch + qwen-tts), plus a separate python that has
faster-whisper installed:

    <app venv python> tools/make_presets.py --out voices/presets --whisper-python <whisper venv python> --report report.json
"""

import argparse
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tools"))
from voiceapp import audio  # noqa: E402

import smoke_test  # noqa: E402  (Server, validate_wav, helpers)

DESIGN_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
ORIGIN = "Synthetic voice generated from a text description with Qwen3-TTS 1.7B VoiceDesign (Apache-2.0). No real speaker."
MIN_S, MAX_S = 6.0, 14.0
MIN_SCORE = 0.85  # a take must be transcribed at least this well to be kept
GOOD_ENOUGH = 0.97  # stop trying more takes once one is this good

VOICES = [
    {"id": "juno", "name": "Juno", "description": "Warm and clear. Good for narration.",
     "design": "A warm, clear woman in her thirties with a neutral American accent. Calm, friendly, unhurried narration with gentle energy.",
     "text": "On quiet mornings I like to open the window, make a pot of tea, and watch the light slowly move across the garden while the neighborhood wakes up."},
    {"id": "atlas", "name": "Atlas", "description": "Deep and steady. Good for documentaries.",
     "design": "A deep, relaxed man in his forties with a neutral American accent. Steady, reassuring documentary narrator, slow and grounded.",
     "text": "Long before the first road was built, the river carved a wide valley through the hills, and every spring the water returned to the same stones."},
    {"id": "pixel", "name": "Pixel", "description": "Bright and playful. Good for upbeat clips.",
     "design": "A bright, upbeat young woman in her twenties. Quick, playful and energetic, smiling as she speaks.",
     "text": "Okay, so I just found out that the bakery down the street makes fresh cinnamon rolls every Saturday, and honestly, I think we should go there right now!"},
    {"id": "sage", "name": "Sage", "description": "Soft and thoughtful. Good for stories.",
     "design": "An older man in his sixties with a soft British accent. Gentle, thoughtful storyteller, slightly gravelly, measured pace.",
     "text": "When I was a boy, my grandfather would sit beside the fire and tell us about the winter the lake froze solid."},
]
PREVIEW = "Hi, I'm {name}. Type anything you like and I'll read it out loud, right here on your own computer."


def log(msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def disk_report(path: str) -> dict:
    u = shutil.disk_usage(path)
    return {"path": path, "free_gb": round(u.free / 1e9, 1), "total_gb": round(u.total / 1e9, 1)}


def transcribe(whisper_python: str, wav: Path, text: str, model: str = "base.en") -> dict:
    """Score one WAV against its text with tools/transcribe_check.py running in the separate whisper venv."""
    with tempfile.TemporaryDirectory(prefix="tc-") as d:
        d = Path(d)
        shutil.copy(wav, d / wav.name)
        (d / "texts.json").write_text(json.dumps({wav.name: text}), encoding="utf-8")
        r = subprocess.run([whisper_python, str(ROOT / "tools" / "transcribe_check.py"), "--dir", str(d), "--model", model,
                            "--min-match", "0", "--title", f"Preset take {wav.name}"], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"transcribe_check failed ({r.returncode}):\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
        res = json.loads((d / "transcripts.json").read_text(encoding="utf-8"))["results"][0]
        return {"heard": res["heard"], "score": res["score"]}


def design_references(a, report: dict) -> dict:
    """Step 1+2: synthesise the reference clips with VoiceDesign and write the preset folders."""
    import torch
    from qwen_tts import Qwen3TTSModel

    hf_home = Path(os.environ.get("HF_HOME") or (Path.home() / ".cache" / "huggingface"))
    hf_home.mkdir(parents=True, exist_ok=True)
    log(f"disk before the model download: {disk_report(str(hf_home))}")
    t = time.time()
    from huggingface_hub import snapshot_download

    path = snapshot_download(DESIGN_MODEL)
    report["design_model_download_seconds"] = round(time.time() - t, 1)
    log(f"{DESIGN_MODEL} downloaded in {report['design_model_download_seconds']} s -> {path}")
    t = time.time()
    model = Qwen3TTSModel.from_pretrained(path, device_map="cpu", dtype=torch.float32)
    report["design_model_load_seconds"] = round(time.time() - t, 1)
    log(f"VoiceDesign model loaded on CPU in {report['design_model_load_seconds']} s")

    out_root = Path(a.out)
    takes_dir = Path(a.takes_dir)
    takes_dir.mkdir(parents=True, exist_ok=True)
    chosen = {}
    for v in VOICES:
        rec = {"id": v["id"], "text": v["text"], "design": v["design"], "takes": []}
        report["voices"].append(rec)
        best = None
        for take in range(1, a.takes + 1):
            seed = a.seed_base + take
            torch.manual_seed(seed)
            t = time.time()
            with torch.no_grad():
                wavs, sr = model.generate_voice_design(text=v["text"], language="English", instruct=v["design"])
            gen_s = time.time() - t
            x = wavs[0]
            if hasattr(x, "detach"):
                x = x.detach().float().cpu().numpy()
            x = np.asarray(x, dtype=np.float32).reshape(-1)
            x = audio.resample(x, int(sr), audio.SAMPLE_RATE)
            x = audio.peak_normalise(audio.trim_silence(x, keep_ms=150), -1.0)
            dur = len(x) / audio.SAMPLE_RATE
            wav_path = takes_dir / f"{v['id']}-take{take}.wav"
            audio.write_wav(wav_path, x)
            sc = transcribe(a.whisper_python, wav_path, v["text"], a.whisper_model)
            ok = MIN_S <= dur <= MAX_S and sc["score"] >= MIN_SCORE
            t_rec = {"take": take, "seed": seed, "sample_rate_model": int(sr), "duration_s": round(dur, 2), "gen_seconds": round(gen_s, 1),
                     "score": sc["score"], "heard": sc["heard"], "qualifies": ok}
            rec["takes"].append(t_rec)
            log(f"{v['id']} take {take} (seed {seed}): {dur:.1f} s audio in {gen_s:.0f} s, match {sc['score']:.0%}, qualifies={ok}\n    heard: {sc['heard']}")
            if ok and (best is None or sc["score"] > best[1]["score"] or (sc["score"] == best[1]["score"] and abs(dur - 9.5) < abs(best[2] - 9.5))):
                best = (x, t_rec, dur)
            if ok and sc["score"] >= GOOD_ENOUGH:
                break
        if best is None:
            raise SystemExit(f"FAIL: no take for voice {v['id']!r} had a duration of {MIN_S}-{MAX_S} s and a transcript match of at least "
                             f"{MIN_SCORE:.0%}. Takes: {json.dumps(rec['takes'], indent=2)}")
        x, t_rec, dur = best
        d = out_root / v["id"]
        d.mkdir(parents=True, exist_ok=True)
        audio.write_wav(d / "reference.wav", x)
        (d / "reference.txt").write_text(v["text"] + "\n", encoding="utf-8")
        (d / "voice.json").write_text(json.dumps({"id": v["id"], "name": v["name"], "description": v["description"], "origin": ORIGIN},
                                                 indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        rec["kept"] = t_rec
        chosen[v["id"]] = t_rec
        log(f"kept take {t_rec['take']} for {v['id']} ({dur:.1f} s, match {t_rec['score']:.0%})")
    del model
    gc.collect()
    return chosen


def make_previews(a, report: dict):
    """Step 3: previews through the real server, Base model, same request the UI sends."""
    out_root = Path(a.out)
    work = Path(tempfile.mkdtemp(prefix="previews-"))
    srv = smoke_test.Server(sys.executable, work / "data", work / "server.log", 0, presets_dir=out_root)
    previews = []
    try:
        srv.wait_ready(300)
        log(f"app server ready on port {srv.port}")
        st = smoke_test.api_ok(srv.request("GET", "/api/status"), 200, "status")
        report["app_backend"] = {"backend": st["backend"]["name"], "device": st["backend"]["device"], "model": st["backend"]["model_id"]}
        smoke_test.api_ok(srv.request("POST", "/api/model/download"), 202, "model download")
        t0 = time.time()
        while True:
            m = smoke_test.api_ok(srv.request("GET", "/api/status"), 200, "status")["model"]
            if m["state"] == "ready":
                break
            if m["state"] == "error":
                raise SystemExit(f"FAIL: Base model download failed: {m['error']}")
            if time.time() - t0 > 40 * 60:
                raise SystemExit("FAIL: Base model download timed out")
            time.sleep(3)
        report["base_model_download_seconds"] = round(time.time() - t0, 1)
        listed = {x["id"] for x in smoke_test.api_ok(srv.request("GET", "/api/voices"), 200, "voices")["voices"]}
        missing = {v["id"] for v in VOICES} - listed
        if missing:
            raise SystemExit(f"FAIL: the server does not list the new presets {sorted(missing)}; server log: {(work / 'server.log').read_text(errors='replace')[-2000:]}")
        for v in VOICES:
            text = PREVIEW.format(name=v["name"])
            t = time.time()
            body = smoke_test.api_ok(srv.request("POST", "/api/generate", {"text": text, "voice_id": v["id"]}, timeout=1200), 200, f"generate preview {v['id']}")
            r, data = srv.request("GET", f"/api/outputs/{body['id']}.wav?download=1", raw=True)
            if r.status != 200:
                raise SystemExit(f"FAIL: downloading the preview of {v['id']} returned HTTP {r.status}")
            stats = smoke_test.validate_wav(data)
            dest = out_root / v["id"] / "preview.wav"
            dest.write_bytes(data)
            sc = transcribe(a.whisper_python, dest, text, a.whisper_model)
            rec = {"id": v["id"], "text": text, "elapsed_s": body["elapsed_seconds"], "audio_s": stats["seconds"],
                   "rtf": round(body["elapsed_seconds"] / stats["seconds"], 2), "score": sc["score"], "heard": sc["heard"],
                   "model_load_included": bool(body.get("included_model_load")), "wall_s": round(time.time() - t, 1)}
            previews.append(rec)
            log(f"preview {v['id']}: {stats['seconds']} s, match {sc['score']:.0%}, heard: {sc['heard']}")
            if sc["score"] < 0.8:
                raise SystemExit(f"FAIL: preview of {v['id']} only matched {sc['score']:.0%} of its words: {sc['heard']!r}")
    finally:
        rc = srv.stop()
        log(f"app server exited with {rc}")
        report["previews"] = previews
        shutil.copy(work / "server.log", Path(a.report).with_name("preview-server.log")) if (work / "server.log").is_file() else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "voices" / "presets"))
    ap.add_argument("--whisper-python", required=True, help="python of a venv with faster-whisper (NOT the app's venv)")
    ap.add_argument("--whisper-model", default="base.en")
    ap.add_argument("--report", default="presets-report.json")
    ap.add_argument("--takes", type=int, default=3)
    ap.add_argument("--seed-base", type=int, default=1000)
    ap.add_argument("--takes-dir", default="presets-takes", help="every take is kept here for the report/artifact")
    a = ap.parse_args()

    report = {"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "design_model": DESIGN_MODEL, "origin": ORIGIN, "voices": [],
              "platform": sys.platform, "cpu_model": smoke_test.cpu_model(), "cpu_count": os.cpu_count(), "python": sys.version.split()[0],
              **smoke_test.lib_versions(), "disk_at_start": disk_report(".")}
    Path(a.report).parent.mkdir(parents=True, exist_ok=True)

    def save():
        report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        Path(a.report).write_text(json.dumps(report, indent=2), encoding="utf-8")

    try:
        design_references(a, report)
        make_previews(a, report)
    finally:
        save()
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### Preset voices\n\n")
            f.write(f"- torch {report.get('torch')}, qwen-tts {report.get('qwen-tts')}, {report.get('cpu_model')}\n")
            f.write(f"- VoiceDesign model download {report.get('design_model_download_seconds')} s, load {report.get('design_model_load_seconds')} s\n\n")
            f.write("| voice | kept take | seed | duration s | reference match | preview audio s | preview match |\n|---|---|---|---|---|---|---|\n")
            pv = {p["id"]: p for p in report.get("previews", [])}
            for rec in report["voices"]:
                k = rec.get("kept", {})
                p = pv.get(rec["id"], {})
                f.write(f"| {rec['id']} | {k.get('take')} | {k.get('seed')} | {k.get('duration_s')} | {k.get('score', 0):.0%} | {p.get('audio_s')} | {p.get('score', 0):.0%} |\n")
    log("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
