#!/usr/bin/env python3
"""Proves generated WAVs contain the requested speech: transcribes each WAV with faster-whisper (CPU, int8) and
compares the transcript with the text that was requested.

Run it with a SEPARATE python that has faster-whisper installed (never the app's venv):

    python tools/transcribe_check.py --dir smoke-out [--model base.en] [--min-match 0.6]

Reads <dir>/texts.json ({"file.wav": "requested text"}), writes <dir>/transcripts.json, appends a markdown table to
$GITHUB_STEP_SUMMARY when set, and exits 1 when any file matches fewer than --min-match of the requested words.
"""

import argparse
import difflib
import json
import os
import re
import sys
import time
from pathlib import Path


def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", s.lower().replace("’", "'"))


def match_score(want: str, heard: str) -> float:
    """Fraction of the requested words found, in order, in the transcript (sequence alignment, not a bag of words)."""
    w, h = words(want), words(heard)
    if not w:
        return 0.0
    sm = difflib.SequenceMatcher(a=w, b=h, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks()) / len(w)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", required=True, help="directory with the WAVs and texts.json")
    ap.add_argument("--model", default="base.en")
    ap.add_argument("--min-match", type=float, default=0.6)
    ap.add_argument("--title", default="Transcription check")
    a = ap.parse_args()

    d = Path(a.dir)
    texts = json.loads((d / "texts.json").read_text(encoding="utf-8"))
    if not texts:
        print("FAIL: texts.json is empty, nothing was generated")
        return 1
    from faster_whisper import WhisperModel

    t0 = time.time()
    model = WhisperModel(a.model, device="cpu", compute_type="int8")
    print(f"loaded {a.model} in {time.time() - t0:.1f} s")
    rows, bad = [], []
    for name, want in texts.items():
        p = d / name
        if not p.is_file():
            rows.append({"file": name, "want": want, "heard": "", "score": 0.0, "error": "missing WAV"})
            bad.append(name)
            continue
        segs, info = model.transcribe(str(p), language="en", beam_size=5)
        heard = " ".join(s.text.strip() for s in segs).strip()
        score = match_score(want, heard)
        rows.append({"file": name, "want": want, "heard": heard, "score": round(score, 3), "audio_seconds": round(info.duration, 2)})
        print(f"{name}: score {score:.0%}\n   want : {want}\n   heard: {heard}")
        if score < a.min_match:
            bad.append(name)
    (d / "transcripts.json").write_text(json.dumps({"model": a.model, "min_match": a.min_match, "results": rows}, indent=2), encoding="utf-8")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### {a.title} (faster-whisper {a.model}, need >= {a.min_match:.0%} of words)\n\n| wav | match | transcript |\n|---|---|---|\n")
            for r in rows:
                f.write(f"| {r['file']} | {r['score']:.0%} | {r['heard'].replace('|', '/')} |\n")
            f.write(f"\n{'FAIL: ' + ', '.join(bad) if bad else 'All files matched.'}\n\n")
    if bad:
        print(f"\nFAIL: below {a.min_match:.0%}: {bad}")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
