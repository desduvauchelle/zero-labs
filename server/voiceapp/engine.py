"""Lazy-loaded Qwen3-TTS Base engine: one generation at a time, per-sentence voice cloning, WAV assembly."""

import re
import threading
import time
import traceback

import numpy as np

from . import audio
from .errors import ApiError, log
from .backends import Backend
from .model_store import ModelStore
from .outputs import OutputStore
from .voices import Voice

MAX_CHARS = 5000
PAUSE_SECONDS = 0.25

_SENTENCE_END = re.compile(r"(?<=[.!?…。！？])[\"')\]”’]*\s+|\n+")


def split_sentences(text: str, max_len: int = 300) -> list[str]:
    """Split on sentence ends and line breaks; break overlong sentences at commas/spaces."""
    pieces = [p.strip() for p in _SENTENCE_END.split(text) if p and p.strip()]
    out: list[str] = []
    for p in pieces:
        while len(p) > max_len:
            cut = max(p.rfind(c, 0, max_len) for c in (", ", "; ", ": ", " – ", " - "))
            if cut < max_len // 3:
                cut = p.rfind(" ", 0, max_len)
            if cut < max_len // 3:
                cut = max_len
            out.append(p[: cut + 1].strip())
            p = p[cut + 1:].strip()
        if p:
            out.append(p)
    # Glue very short fragments ("Mr.", "Yes.") onto their neighbour so the model gets enough context.
    merged: list[str] = []
    for p in out:
        if merged and (len(merged[-1]) < 12) and len(merged[-1]) + 1 + len(p) <= max_len:
            merged[-1] = merged[-1] + " " + p
        else:
            merged.append(p)
    return merged


class Engine:
    def __init__(self, backend: Backend, models: ModelStore, outputs: OutputStore):
        self.backend = backend
        self.models = models
        self.outputs = outputs
        self._gen_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state = "idle"
        self._error: str | None = None
        self._loaded = False

    @property
    def busy(self) -> bool:
        return self._gen_lock.locked()

    def snapshot(self) -> dict:
        with self._state_lock:
            return {"state": self._state, "error": self._error}

    def _set(self, state: str, error: str | None = None) -> None:
        with self._state_lock:
            self._state, self._error = state, error

    def _load(self) -> None:
        self._set("loading")
        t = time.perf_counter()
        try:
            self.backend.load()
        except ApiError as e:  # e.g. backend_unavailable with a precise, actionable message
            log("engine_load_failed", code=e.code, error=e.message, trace=traceback.format_exc())
            self._set("error", e.message)
            raise
        except Exception as e:
            msg = f"The voice model could not be loaded ({type(e).__name__}: {e})."
            log("engine_load_failed", error=msg, trace=traceback.format_exc())
            self._set("error", msg)
            raise ApiError(500, "generation_failed", msg)
        self._loaded = True
        self._set("ready")
        log("engine_loaded", backend=self.backend.name, seconds=round(time.perf_counter() - t, 2))

    def generate(self, text: str, voice: Voice) -> dict:
        if not self._gen_lock.acquire(blocking=False):
            raise ApiError(409, "busy", "Another voice is being generated right now. Wait for it to finish.")
        try:
            return self._generate_locked(text, voice)
        finally:
            self._gen_lock.release()

    def _generate_locked(self, text: str, voice: Voice) -> dict:
        t0 = time.perf_counter()
        if not self.models.ready:
            raise ApiError(409, "model_missing", "The voice model is not downloaded yet. Download it first.")
        included_load = False
        if not self._loaded:
            self._load()
            included_load = True

        sentences = split_sentences(text)
        if not sentences:
            raise ApiError(400, "text_required", "There is no speakable text.")
        pause = np.zeros(int(PAUSE_SECONDS * audio.SAMPLE_RATE), dtype=np.float32)
        parts: list[np.ndarray] = []
        try:
            for i, sentence in enumerate(sentences):
                piece, rate = self.backend.synthesize(sentence, str(voice.reference_wav), voice.transcript)
                piece = audio.resample(np.asarray(piece, dtype=np.float32).reshape(-1), rate, audio.SAMPLE_RATE)
                piece = audio.trim_silence(piece, keep_ms=30)
                if len(piece) == 0 or audio.is_silent(piece):
                    raise RuntimeError(f"the model produced no audible speech for sentence {i + 1} of {len(sentences)}: {sentence[:80]!r}")
                if i:
                    parts.append(pause)
                parts.append(piece)
                log("sentence_done", n=i + 1, of=len(sentences), seconds=round(len(piece) / audio.SAMPLE_RATE, 2))
        except ApiError:
            raise
        except Exception as e:
            self._set("error", f"{type(e).__name__}: {e}")
            log("generation_failed", error=f"{type(e).__name__}: {e}", trace=traceback.format_exc())
            raise ApiError(500, "generation_failed", f"Generating the voice failed ({type(e).__name__}: {e}).")

        samples = np.concatenate(parts)
        out_id = self.outputs.new_id()
        audio.write_wav(self.outputs.wav_path(out_id), samples)
        self.outputs.write_meta(out_id, voice.id, voice.name)
        if self._state != "ready":
            self._set("ready")
        elapsed = time.perf_counter() - t0
        result = {
            "id": out_id,
            "voice_id": voice.id,
            "audio_url": f"/api/outputs/{out_id}.wav",
            "elapsed_seconds": round(elapsed, 3),
            "audio_seconds": round(len(samples) / audio.SAMPLE_RATE, 3),
            "sample_rate": audio.SAMPLE_RATE,
            "chars": len(text),
        }
        if included_load:
            result["included_model_load"] = True
        log("generated", **result)
        return result
