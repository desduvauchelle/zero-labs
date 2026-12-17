"""WAV helpers: stdlib `wave` + numpy only."""

import wave

import numpy as np

SAMPLE_RATE = 24000
FRAME = SAMPLE_RATE // 50  # 20 ms analysis frames
SILENCE_DBFS = -50.0  # frames quieter than this (RMS) count as silence


def read_wav(path) -> tuple[np.ndarray, int]:
    """Return mono float32 samples in [-1, 1] and the sample rate. Only 16-bit PCM is supported."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"expected 16-bit PCM, got {w.getsampwidth() * 8}-bit")
        ch = w.getnchannels()
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    return data, rate


def write_wav(path, samples: np.ndarray, rate: int = SAMPLE_RATE) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).round().astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def _active_frames(samples: np.ndarray) -> np.ndarray:
    n = len(samples) // FRAME
    if n == 0:
        return np.zeros(0, dtype=bool)
    frames = samples[: n * FRAME].reshape(n, FRAME)
    rms = np.sqrt((frames.astype(np.float64) ** 2).mean(axis=1))
    return rms > 10 ** (SILENCE_DBFS / 20)


def is_silent(samples: np.ndarray) -> bool:
    return len(samples) == 0 or not _active_frames(samples).any()


def trim_silence(samples: np.ndarray, keep_ms: int = 80) -> np.ndarray:
    """Cut leading/trailing silence, keeping `keep_ms` of margin on each side."""
    active = _active_frames(samples)
    if not active.any():
        return samples
    idx = np.flatnonzero(active)
    keep = int(SAMPLE_RATE * keep_ms / 1000)
    start = max(0, idx[0] * FRAME - keep)
    end = min(len(samples), (idx[-1] + 1) * FRAME + keep)
    return samples[start:end]


def peak_normalise(samples: np.ndarray, dbfs: float = -1.0) -> np.ndarray:
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak <= 0:
        return samples
    return samples * (10 ** (dbfs / 20) / peak)


def resample(samples: np.ndarray, src_rate: int, dst_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Resample mono float audio. scipy's polyphase filter when installed, else linear interpolation."""
    if src_rate == dst_rate or len(samples) == 0:
        return samples.astype(np.float32, copy=False)
    try:
        from math import gcd

        from scipy.signal import resample_poly

        g = gcd(src_rate, dst_rate)
        return resample_poly(samples, dst_rate // g, src_rate // g).astype(np.float32)
    except ImportError:
        n = int(round(len(samples) * dst_rate / src_rate))
        x = np.linspace(0, len(samples) - 1, n)
        return np.interp(x, np.arange(len(samples)), samples).astype(np.float32)
