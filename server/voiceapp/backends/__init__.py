"""Synthesis backends. A backend turns (text, reference clip, reference transcript) into audio.

All backend-specific imports (mlx, torch, ...) happen lazily inside the backend module, never here.
"""

import os
import platform
import sys
from pathlib import Path

import numpy as np

from ..errors import ApiError


class Backend:
    name: str = ""
    model_id: str = ""  # primary model repo (shown in /api/status)
    device: str = ""
    repo_ids: list[str] = []  # every Hugging Face repo that must be present (downloaded in order)

    def check_snapshot(self, repo_id: str, snapshot_dir: Path) -> bool:
        """True when `snapshot_dir` holds every file needed from `repo_id`."""
        raise NotImplementedError

    def load(self) -> None:
        """Load the weights into memory from the local Hugging Face cache (offline)."""
        raise NotImplementedError

    def synthesize(self, text: str, ref_wav_path: str, ref_text: str) -> tuple[np.ndarray, int]:
        """Speak `text` in the voice of the reference clip. Returns float32 mono samples and their sample rate."""
        raise NotImplementedError


def select_backend() -> Backend:
    choice = os.environ.get("VOICEAPP_BACKEND", "").strip().lower()
    if not choice:
        # Apple Silicon Mac -> MLX; everything else (Linux, Windows, Intel Mac) -> PyTorch.
        choice = "mlx" if (sys.platform == "darwin" and platform.machine() == "arm64") else "torch"
    if choice == "mlx":
        if not (sys.platform == "darwin" and platform.machine() == "arm64"):
            raise ApiError(500, "backend_unavailable", "The MLX backend needs an Apple Silicon Mac (macOS, arm64).")
        from .mlx_backend import MlxBackend

        return MlxBackend()
    if choice == "torch":
        try:
            from .torch_backend import TorchBackend
        except ImportError as e:
            raise ApiError(500, "backend_unavailable", f"The PyTorch backend could not be imported ({e}).")
        return TorchBackend()
    raise ApiError(500, "backend_unavailable", f"Unknown VOICEAPP_BACKEND {choice!r}; use 'mlx' or 'torch'.")
