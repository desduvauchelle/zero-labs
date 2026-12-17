"""Decoding of user-supplied audio files to 24 kHz mono float32. Platform specific, isolated here."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import audio
from .errors import ApiError, log

AFCONVERT = "/usr/bin/afconvert"


def supported_formats_text() -> str:
    if sys.platform == "darwin":
        return "wav, mp3, m4a, aiff, caf or flac"
    if shutil.which("ffmpeg"):
        return "wav, flac, ogg, mp3, m4a and most other formats"
    return "wav, flac, ogg or mp3 (install ffmpeg to also import m4a and others)"


def _unreadable() -> ApiError:
    return ApiError(400, "audio_unreadable", f"This audio file could not be decoded. Try a {supported_formats_text()} file.")


def decode_to_wav_24k_mono(path) -> np.ndarray:
    """Decode any supported audio file to 24 kHz mono float32 samples in [-1, 1]. Raises ApiError audio_unreadable."""
    path = Path(path)
    if sys.platform == "darwin":
        return _afconvert(path)
    return _portable(path)


def _afconvert(src: Path) -> np.ndarray:
    with tempfile.TemporaryDirectory(prefix="voiceapp-decode-") as td:
        dst = Path(td) / "out.wav"
        try:
            proc = subprocess.run([AFCONVERT, "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(src), str(dst)],
                                  capture_output=True, text=True, timeout=60)
        except FileNotFoundError:
            raise ApiError(500, "decoder_missing", f"{AFCONVERT} was not found; audio import needs it on macOS.")
        except subprocess.TimeoutExpired:
            raise ApiError(400, "audio_unreadable", "Decoding the audio took too long; the file may be damaged.")
        if proc.returncode != 0 or not dst.is_file():
            log("afconvert_failed", rc=proc.returncode, stderr=proc.stderr.strip()[:300])
            raise _unreadable()
        samples, rate = audio.read_wav(dst)
        if rate != audio.SAMPLE_RATE:
            raise ApiError(500, "decode_failed", f"Unexpected sample rate {rate} after conversion.")
        return samples


def _portable(src: Path) -> np.ndarray:
    errors = []
    try:  # plain 16-bit PCM WAV needs no third-party decoder
        data, rate = audio.read_wav(src)
        return audio.resample(data, rate, audio.SAMPLE_RATE)
    except Exception as e:
        errors.append(f"wav: {e}")
    try:
        import soundfile as sf

        data, rate = sf.read(str(src), dtype="float32", always_2d=True)
        return audio.resample(data.mean(axis=1), rate, audio.SAMPLE_RATE)
    except ImportError:
        errors.append("soundfile is not installed")
    except Exception as e:
        errors.append(f"soundfile: {e}")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        with tempfile.TemporaryDirectory(prefix="voiceapp-decode-") as td:
            dst = Path(td) / "out.wav"
            proc = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-ac", "1", "-ar", str(audio.SAMPLE_RATE),
                                   "-c:a", "pcm_s16le", str(dst)], capture_output=True, text=True, timeout=60)
            if proc.returncode == 0 and dst.is_file():
                samples, rate = audio.read_wav(dst)
                return audio.resample(samples, rate, audio.SAMPLE_RATE)
            errors.append(f"ffmpeg: {proc.stderr.strip()[:200]}")
    else:
        errors.append("ffmpeg not on PATH")
    log("decode_failed", file=str(src), errors=errors)
    raise _unreadable()
