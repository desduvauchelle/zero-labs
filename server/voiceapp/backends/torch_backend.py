"""Windows / Linux / Intel-Mac backend: the official `qwen-tts` package on PyTorch (CPU, or NVIDIA GPU with CUDA).

Everything heavy (torch, qwen_tts) is imported lazily inside load()/synthesize(); importing this module is cheap.
Environment overrides: VOICEAPP_DEVICE=cpu|cuda|cuda:N|mps, VOICEAPP_THREADS=N (CPU threads),
VOICEAPP_LANGUAGE=<name> (default: "Auto" when the model supports it, else "English").
"""

import os
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

from .. import audio
from ..errors import ApiError, log
from . import Backend

TOKENS_PER_SECOND = 12.5  # the 12 Hz codec of Qwen3-TTS
PROMPT_CACHE_SIZE = 8

# Files that must exist in the Hugging Face snapshot (listed from the repo's file index).
_REQUIRED = [
    "config.json", "generation_config.json", "merges.txt", "vocab.json", "tokenizer_config.json",
    "preprocessor_config.json", "model.safetensors",
    "speech_tokenizer/config.json", "speech_tokenizer/configuration.json",
    "speech_tokenizer/model.safetensors", "speech_tokenizer/preprocessor_config.json",
]

_IMPORT_HINT = ("The app's Python environment is incomplete. Run the launcher again with --reinstall "
                "(Windows: -Reinstall) or delete <data folder>/venv/.setup-ok to repair it.")


def parse_device(value: str) -> str:
    """Validate a VOICEAPP_DEVICE value. Returns the normalised string or raises ApiError."""
    v = (value or "").strip().lower()
    if v in ("cpu", "cuda", "mps") or (v.startswith("cuda:") and v[5:].isdigit()):
        return v
    raise ApiError(500, "backend_unavailable", f"VOICEAPP_DEVICE={value!r} is not valid; use cpu, cuda, cuda:N or mps.")


def physical_cores() -> int:
    env = os.environ.get("VOICEAPP_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    try:
        import psutil  # installed with accelerate

        n = psutil.cpu_count(logical=False)
        if n:
            return int(n)
    except Exception:
        pass
    return max(1, (os.cpu_count() or 2) // 2)


class TorchBackend(Backend):
    name = "torch"
    model_id = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
    repo_ids = [model_id]

    def __init__(self):
        self._model = None
        self._torch = None
        self._prompts: "OrderedDict[tuple, object]" = OrderedDict()
        self._lock = threading.Lock()
        self._language: str | None = None
        self.device = self._planned_device()

    # ---- device ---------------------------------------------------------------------------
    @staticmethod
    def _planned_device() -> str:
        """The device we intend to use. Imports torch (a few seconds) so cuda availability is real, not guessed."""
        forced = os.environ.get("VOICEAPP_DEVICE", "").strip()
        if forced:
            return parse_device(forced)
        t = time.perf_counter()
        try:
            import torch

            dev = "cuda" if torch.cuda.is_available() else "cpu"
            log("torch_probe", torch=getattr(torch, "__version__", "?"), cuda_available=dev == "cuda",
                seconds=round(time.perf_counter() - t, 2))
            return dev
        except Exception as e:  # loud now, and load() fails with the full explanation
            log("torch_import_failed", error=f"{type(e).__name__}: {e}")
            return "cpu"

    def _resolve_device(self, torch) -> str:
        device = self.device
        if device.startswith("cuda") and not torch.cuda.is_available():
            raise ApiError(500, "backend_unavailable",
                           f"CUDA was requested ({device}) but PyTorch cannot see an NVIDIA GPU "
                           f"(torch {torch.__version__}, cuda build: {torch.version.cuda}). Set VOICEAPP_DEVICE=cpu to run on the CPU, "
                           "or reinstall with the GPU option if you have an NVIDIA card.")
        if device == "mps":
            ok = getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available()
            if not ok:
                raise ApiError(500, "backend_unavailable", "VOICEAPP_DEVICE=mps was requested but MPS is not available here. Use cpu.")
        return device

    # ---- model files ----------------------------------------------------------------------
    def check_snapshot(self, repo_id: str, snapshot_dir: Path) -> bool:
        return all((snapshot_dir / rel).is_file() for rel in _REQUIRED)

    # ---- load -----------------------------------------------------------------------------
    def load(self) -> None:
        t0 = time.perf_counter()
        log("torch_load_begin")
        try:
            import torch
        except Exception as e:
            raise ApiError(500, "backend_unavailable",
                           f"PyTorch could not be imported ({type(e).__name__}: {e}). Pip package: torch==2.11.0. {_IMPORT_HINT}")
        try:
            from qwen_tts import Qwen3TTSModel
        except Exception as e:
            raise ApiError(500, "backend_unavailable",
                           f"The Qwen3-TTS package could not be imported ({type(e).__name__}: {e}). "
                           f"Pip package: qwen-tts==0.1.1 (plus its dependencies). {_IMPORT_HINT}")
        log("torch_imports_done", seconds=round(time.perf_counter() - t0, 2))
        from huggingface_hub import snapshot_download

        device = self._resolve_device(torch)
        self.device = device
        if device == "cpu":
            n = physical_cores()
            torch.set_num_threads(n)
            log("torch_threads", threads=n, logical=os.cpu_count())
        dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
        device_map = "cuda:0" if device == "cuda" else device
        path = snapshot_download(self.model_id, local_files_only=True)
        log("torch_loading", model=self.model_id, path=path, device=device, dtype=str(dtype))
        try:
            self._model = Qwen3TTSModel.from_pretrained(path, device_map=device_map, dtype=dtype)
        except Exception as e:
            raise self._translate(e, "loading the model")
        self._language = self._pick_language()
        log("torch_loaded", device=device, language=self._language, seconds=round(time.perf_counter() - t0, 2))

    def _pick_language(self) -> str:
        forced = os.environ.get("VOICEAPP_LANGUAGE", "").strip()
        if forced:
            return forced
        try:
            supported = self._model.get_supported_languages()
        except Exception as e:
            log("torch_language_probe_failed", error=f"{type(e).__name__}: {e}")
            supported = None
        if supported is None:
            return "Auto"  # the package's own default when no list is exposed
        lowered = {str(s).lower(): str(s) for s in supported}
        for want in ("auto", "english"):
            if want in lowered:
                return lowered[want]
        raise RuntimeError(f"the model supports {sorted(lowered.values())} but neither 'Auto' nor 'English'; set VOICEAPP_LANGUAGE")

    # ---- errors ---------------------------------------------------------------------------
    def _translate(self, e: Exception, doing: str) -> Exception:
        """Turn low-level errors into messages that say what to do. Never swallows: always returns an exception to raise."""
        text = f"{type(e).__name__}: {e}"
        low = text.lower()
        if "out of memory" in low or isinstance(e, MemoryError):
            where = "GPU memory" if "cuda" in low else "memory"
            tip = " Set VOICEAPP_DEVICE=cpu to run on the CPU instead." if "cuda" in low else " Close other programs and try a shorter text."
            return RuntimeError(f"Ran out of {where} while {doing} ({text}).{tip}")
        if "cuda" in low or "cudnn" in low or "cublas" in low:
            return RuntimeError(f"A CUDA error occurred while {doing} ({text}). Set VOICEAPP_DEVICE=cpu to run on the CPU instead.")
        return e

    # ---- synthesis ------------------------------------------------------------------------
    def _prompt_for(self, ref_wav_path: str, ref_text: str):
        p = Path(ref_wav_path)
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size, ref_text)
        with self._lock:
            hit = self._prompts.get(key)
            if hit is not None:
                self._prompts.move_to_end(key)
                return hit
        ref, rate = audio.read_wav(p)  # a (waveform, rate) tuple avoids the package's path/URL sniffing (breaks on "C:\...")
        t = time.perf_counter()
        prompt = self._model.create_voice_clone_prompt(ref_audio=(ref, rate), ref_text=ref_text, x_vector_only_mode=False)
        log("voice_prompt_encoded", ref=p.name, seconds=round(time.perf_counter() - t, 2))
        with self._lock:
            self._prompts[key] = prompt
            while len(self._prompts) > PROMPT_CACHE_SIZE:
                self._prompts.popitem(last=False)
        return prompt

    def synthesize(self, text: str, ref_wav_path: str, ref_text: str) -> tuple[np.ndarray, int]:
        torch = self._torch or __import__("torch")
        self._torch = torch
        max_new_tokens = int(TOKENS_PER_SECOND * (6 + 0.2 * len(text)))
        try:
            with torch.no_grad():
                prompt = self._prompt_for(ref_wav_path, ref_text)
                wavs, sr = self._model.generate_voice_clone(
                    text=text, language=self._language, voice_clone_prompt=prompt, max_new_tokens=max_new_tokens)
        except Exception as e:
            raise self._translate(e, "generating speech")
        if not wavs:
            raise RuntimeError("the model returned no audio")
        wav = wavs[0]
        if hasattr(wav, "detach"):  # tolerate a tensor result
            wav = wav.detach().float().cpu().numpy()
        return np.asarray(wav, dtype=np.float32).reshape(-1), int(sr)
