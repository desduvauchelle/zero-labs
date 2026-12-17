"""Preset voices (read-only, bundled) and user clones (data dir): listing, import pipeline, delete."""

import base64
import binascii
import json
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from . import audio, audio_io
from .errors import ApiError, log

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MIN_SECONDS = 3.0
MAX_SECONDS = 30.0
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (s[:30].strip("-")) or "voice"


class Voice:
    def __init__(self, id, name, description, kind, directory: Path, created_at=None, transcript=""):
        self.id = id
        self.name = name
        self.description = description
        self.kind = kind
        self.dir = directory
        self.created_at = created_at
        self.transcript = transcript

    @property
    def reference_wav(self) -> Path:
        return self.dir / "reference.wav"

    @property
    def preview_path(self) -> Path:
        return self.dir / "preview.wav"

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "preview_url": f"/api/voices/{self.id}/preview.wav" if self.kind == "preset" and self.preview_path.is_file() else None,
            "created_at": self.created_at,
        }


class VoiceStore:
    def __init__(self, presets_dir: Path | None, data_voices_dir: Path):
        self.presets_dir = presets_dir
        self.clones_dir = data_voices_dir
        self.clones_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # ---- reading --------------------------------------------------------------------------
    def _load_dir(self, d: Path, kind: str) -> Voice | None:
        meta_file = d / "voice.json"
        if not (d.is_dir() and meta_file.is_file() and (d / "reference.wav").is_file() and (d / "reference.txt").is_file()):
            if d.is_dir() and not d.name.startswith("."):
                log("voice_skipped_incomplete", dir=str(d), kind=kind,
                    need="voice.json, reference.wav, reference.txt")
            return None
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            return Voice(
                id=meta.get("id") or d.name,
                name=meta.get("name") or d.name,
                description=meta.get("description") or "",
                kind=kind,
                directory=d,
                created_at=meta.get("created_at"),
                transcript=(d / "reference.txt").read_text(encoding="utf-8").strip(),
            )
        except Exception as e:
            log("voice_skipped_unreadable", dir=str(d), error=f"{type(e).__name__}: {e}")
            return None

    def list(self) -> list[Voice]:
        out: list[Voice] = []
        if self.presets_dir and self.presets_dir.is_dir():
            for d in sorted(self.presets_dir.iterdir()):
                v = self._load_dir(d, "preset")
                if v:
                    out.append(v)
        clones = []
        for d in self.clones_dir.iterdir():
            v = self._load_dir(d, "clone")
            if v:
                clones.append(v)
        clones.sort(key=lambda v: v.created_at or "", reverse=True)
        return out + clones

    def get(self, voice_id: str) -> Voice | None:
        if not isinstance(voice_id, str) or not ID_RE.match(voice_id):
            return None
        for v in self.list():
            if v.id == voice_id:
                return v
        return None

    # ---- import ---------------------------------------------------------------------------
    def import_clone(self, body: dict) -> Voice:
        if body.get("consent") is not True:
            raise ApiError(400, "consent_required", "You must confirm that you have the right to clone this voice (consent must be true).")
        name = body.get("name")
        if not isinstance(name, str) or not (1 <= len(name.strip()) <= 40):
            raise ApiError(400, "name_required", "Give the voice a name of 1 to 40 characters.")
        name = name.strip()
        transcript = body.get("transcript")
        if not isinstance(transcript, str) or len(transcript.split()) < 3:
            raise ApiError(400, "transcript_required", "Type exactly what is said in the recording (at least 3 words); the model needs it to copy the voice.")
        transcript = " ".join(transcript.split())
        b64 = body.get("audio_base64")
        if not isinstance(b64, str) or not b64:
            raise ApiError(400, "audio_unreadable", "No audio was sent (audio_base64 is missing or empty).")
        if len(b64) > MAX_UPLOAD_BYTES * 4 // 3 + 16:
            raise ApiError(413, "file_too_large", "The audio file is larger than 25 MB. Use a shorter clip.")
        try:
            raw = base64.b64decode(b64, validate=False)
        except (binascii.Error, ValueError):
            raise ApiError(400, "audio_unreadable", "The audio data is not valid base64.")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise ApiError(413, "file_too_large", "The audio file is larger than 25 MB. Use a shorter clip.")
        if not raw:
            raise ApiError(400, "audio_unreadable", "The audio file is empty.")

        samples = self._decode(raw, body.get("filename"))
        seconds = len(samples) / audio.SAMPLE_RATE
        if seconds < MIN_SECONDS:
            raise ApiError(400, "audio_too_short", f"The recording is {seconds:.1f} s long; it needs to be at least {MIN_SECONDS:.0f} s.")
        if seconds > MAX_SECONDS:
            raise ApiError(400, "audio_too_long", f"The recording is {seconds:.1f} s long; the maximum is {MAX_SECONDS:.0f} s.")
        if audio.is_silent(samples):
            raise ApiError(400, "audio_silent", "The recording is silent (no speech was detected). Check the file and try again.")
        samples = audio.peak_normalise(audio.trim_silence(samples), -1.0)

        voice_id = f"{slugify(name)}-{secrets.token_hex(2)}"
        created = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        tmp = Path(tempfile.mkdtemp(prefix=".import-", dir=self.clones_dir))
        try:
            audio.write_wav(tmp / "reference.wav", samples)
            (tmp / "reference.txt").write_text(transcript + "\n", encoding="utf-8")
            (tmp / "voice.json").write_text(json.dumps(
                {"id": voice_id, "name": name, "description": "Your voice clone", "origin": "clone", "created_at": created}, indent=2), encoding="utf-8")
            with self._lock:
                final = self.clones_dir / voice_id
                tmp.rename(final)
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            log("voice_store_failed", error=f"{type(e).__name__}: {e}")
            raise ApiError(500, "store_failed", f"The voice could not be saved to the data folder ({type(e).__name__}: {e}).")
        log("voice_imported", id=voice_id, seconds=round(len(samples) / audio.SAMPLE_RATE, 2))
        return self.get(voice_id)  # type: ignore[return-value]

    def _decode(self, raw: bytes, filename) -> np.ndarray:
        suffix = ""
        if isinstance(filename, str):
            m = re.search(r"\.([A-Za-z0-9]{1,5})$", filename)
            if m:
                suffix = "." + m.group(1).lower()
        with tempfile.TemporaryDirectory(prefix="voiceapp-import-") as td:
            src = Path(td) / f"in{suffix or '.audio'}"
            src.write_bytes(raw)
            return audio_io.decode_to_wav_24k_mono(src)

    # ---- delete ---------------------------------------------------------------------------
    def delete(self, voice_id: str) -> None:
        v = self.get(voice_id)
        if v is None:
            raise ApiError(404, "voice_not_found", "No voice with that id exists.")
        if v.kind == "preset":
            raise ApiError(403, "preset_readonly", "Built-in voices cannot be deleted.")
        with self._lock:
            shutil.rmtree(v.dir)
        log("voice_deleted", id=voice_id)
