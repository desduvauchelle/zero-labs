"""Generated WAV files in <data-dir>/outputs, with a small JSON sidecar for download names."""

import json
import re
import secrets
import time
from pathlib import Path

from .errors import ApiError

OUTPUT_ID_RE = re.compile(r"^[a-z0-9]{6,32}$")


class OutputStore:
    def __init__(self, directory: Path, product_slug: str):
        self.dir = directory
        self.slug = product_slug
        self.dir.mkdir(parents=True, exist_ok=True)

    def new_id(self) -> str:
        return time.strftime("%Y%m%d%H%M%S") + secrets.token_hex(3)

    def wav_path(self, output_id: str) -> Path:
        return self.dir / f"{output_id}.wav"

    def write_meta(self, output_id: str, voice_id: str, voice_name: str) -> None:
        (self.dir / f"{output_id}.json").write_text(json.dumps(
            {"voice_id": voice_id, "voice_name": voice_name, "created": time.strftime("%Y%m%d-%H%M%S")}), encoding="utf-8")

    def get(self, output_id: str) -> Path:
        if not OUTPUT_ID_RE.match(output_id or ""):
            raise ApiError(404, "output_not_found", "No generated audio with that id exists.")
        p = self.wav_path(output_id)
        if not p.is_file():
            raise ApiError(404, "output_not_found", "No generated audio with that id exists.")
        return p

    def suggested_name(self, output_id: str) -> str:
        meta = {}
        try:
            meta = json.loads((self.dir / f"{output_id}.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        voice = re.sub(r"[^a-z0-9]+", "-", str(meta.get("voice_name") or meta.get("voice_id") or "voice").lower()).strip("-") or "voice"
        stamp = meta.get("created") or time.strftime("%Y%m%d-%H%M%S")
        return f"{self.slug}-{voice}-{stamp}.wav"
