"""Apple Silicon backend: Qwen3-TTS Base through mlx-audio (voice cloning from reference clip + transcript)."""

import json
from pathlib import Path

import numpy as np

from .. import audio
from . import Backend

TOKENS_PER_SECOND = 12.5  # the 12 Hz codec of Qwen3-TTS

_REQUIRED = [
    "config.json", "generation_config.json", "merges.txt", "vocab.json", "tokenizer_config.json",
    "preprocessor_config.json", "model.safetensors.index.json",
    "speech_tokenizer/config.json", "speech_tokenizer/model.safetensors", "speech_tokenizer/preprocessor_config.json",
]


class MlxBackend(Backend):
    name = "mlx"
    model_id = "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit"
    repo_ids = [model_id]
    device = "Apple GPU (Metal)"

    def __init__(self):
        self._model = None

    def check_snapshot(self, repo_id: str, snapshot_dir: Path) -> bool:
        if any(not (snapshot_dir / rel).exists() for rel in _REQUIRED):
            return False
        try:
            shards = set(json.loads((snapshot_dir / "model.safetensors.index.json").read_text()).get("weight_map", {}).values())
        except Exception:
            return False
        return bool(shards) and all((snapshot_dir / s).exists() for s in shards)

    def load(self) -> None:
        # mlx-audio call used: mlx_audio.tts.utils.load_model(<local snapshot Path>) -> Qwen3TTS model
        from huggingface_hub import snapshot_download
        from mlx_audio.tts.utils import load_model

        path = snapshot_download(self.model_id, local_files_only=True)
        self._model = load_model(Path(path))

    def synthesize(self, text: str, ref_wav_path: str, ref_text: str) -> tuple[np.ndarray, int]:
        import mlx.core as mx

        ref, rate = audio.read_wav(ref_wav_path)
        ref = audio.resample(ref, rate, audio.SAMPLE_RATE)
        max_tokens = int(TOKENS_PER_SECOND * (6 + 0.2 * len(text)))
        chunks = []
        # mlx_audio/tts/models/qwen3_tts/qwen3_tts.py: Model.generate(... ref_audio=mx.array, ref_text=str ...)
        # takes the in-context-learning (ICL) cloning path of the Base model.
        for r in self._model.generate(text=text, ref_audio=mx.array(ref), ref_text=ref_text,
                                      lang_code="auto", max_tokens=max_tokens):
            chunks.append(np.asarray(r.audio, dtype=np.float32).reshape(-1))
        mx.clear_cache()
        out = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        return out, int(self._model.sample_rate)
