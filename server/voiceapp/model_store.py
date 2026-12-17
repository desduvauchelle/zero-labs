"""Model presence check and resumable background download from Hugging Face. Repos come from the backend."""

import os
import threading
from pathlib import Path

from .backends import Backend
from .errors import log


def _repo_dir(hf_home: Path, repo_id: str) -> Path:
    return hf_home / "hub" / ("models--" + repo_id.replace("/", "--"))


def set_offline() -> None:
    """Make every later Hugging Face call offline, including in an already imported huggingface_hub."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        from huggingface_hub import constants

        constants.HF_HUB_OFFLINE = True
    except Exception as e:  # loud, but non-fatal: the env var is still set
        log("set_offline_constants_failed", error=str(e))


class ModelStore:
    def __init__(self, hf_home: Path, backend: Backend):
        self.hf_home = hf_home
        self.backend = backend
        self._lock = threading.Lock()
        self._state = "missing"
        self._error: str | None = None
        self._downloaded = 0
        self._total = 0
        self.refresh()

    # ---- presence -------------------------------------------------------------------------
    def _repo_complete(self, repo_id: str) -> bool:
        repo = _repo_dir(self.hf_home, repo_id)
        refs = repo / "refs" / "main"
        if not refs.is_file():
            return False
        snap = repo / "snapshots" / refs.read_text(encoding="utf-8").strip()
        if not snap.is_dir() or not self.backend.check_snapshot(repo_id, snap):
            return False
        blobs = repo / "blobs"
        return not (blobs.is_dir() and any(p.name.endswith(".incomplete") for p in blobs.iterdir()))

    def refresh(self) -> None:
        with self._lock:
            if self._state == "downloading":
                return
            if all(self._repo_complete(r) for r in self.backend.repo_ids):
                self._state = "ready"
                self._error = None
                set_offline()
            elif self._state == "ready":
                self._state = "missing"  # files vanished underneath us: say so, do not pretend
                log("model_files_vanished", hf_home=str(self.hf_home))

    @property
    def ready(self) -> bool:
        self.refresh()
        return self._state == "ready"

    def snapshot(self) -> dict:
        self.refresh()
        with self._lock:
            if self._state == "ready":
                dl = total = self._total or sum(_dir_size(_repo_dir(self.hf_home, r) / "snapshots") for r in self.backend.repo_ids)
            else:
                dl, total = self._downloaded, self._total
            return {"id": self.backend.model_id, "state": self._state,
                    "downloaded_bytes": dl, "total_bytes": total, "error": self._error}

    # ---- download -------------------------------------------------------------------------
    def start_download(self) -> None:
        with self._lock:
            if self._state in ("downloading", "ready"):
                return
            self._state = "downloading"
            self._error = None
            self._downloaded = 0
            threading.Thread(target=self._run_download, name="model-download", daemon=True).start()

    def _fail(self, message: str) -> None:
        log("model_download_failed", error=message)
        with self._lock:
            self._state = "error"
            self._error = message

    def _run_download(self) -> None:
        try:
            # An offline flag set earlier must not block a repair download.
            os.environ.pop("HF_HUB_OFFLINE", None)
            from huggingface_hub import HfApi, constants, snapshot_download

            constants.HF_HUB_OFFLINE = False
            try:
                total = 0
                for repo in self.backend.repo_ids:
                    info = HfApi().model_info(repo, files_metadata=True)
                    total += sum((s.size or 0) for s in info.siblings)
            except Exception as e:
                self._fail(f"Could not reach Hugging Face to look up the model size ({type(e).__name__}: {e}). Check your internet connection and try again.")
                return
            with self._lock:
                self._total = total
            log("model_download_start", total_bytes=total, hf_home=str(self.hf_home))

            stop = threading.Event()

            def poll():
                while not stop.wait(0.5):
                    size = sum(_repo_bytes(_repo_dir(self.hf_home, r)) for r in self.backend.repo_ids)
                    with self._lock:
                        self._downloaded = min(size, total) if total else size

            threading.Thread(target=poll, daemon=True, name="model-download-poll").start()
            try:
                for repo in self.backend.repo_ids:
                    snapshot_download(repo, cache_dir=str(self.hf_home / "hub"))
            except Exception as e:
                self._fail(f"The model download stopped ({type(e).__name__}: {e}). Your progress is kept; start the download again to resume.")
                return
            finally:
                stop.set()

            with self._lock:
                self._state = "missing"  # let refresh() verify the files
            self.refresh()
            if not self.ready:
                self._fail("The download finished but the model files are incomplete. Start the download again to repair it.")
                return
            with self._lock:
                self._downloaded = self._total
            log("model_download_done")
        except Exception as e:  # never leave the state stuck on "downloading"
            self._fail(f"Unexpected download error ({type(e).__name__}: {e}).")


def _repo_bytes(repo: Path) -> int:
    """Bytes downloaded so far. Blobs (finished and .incomplete) plus real files in snapshots/.
    Where symlinks are unavailable (Windows without developer mode) Hugging Face moves finished blobs into
    snapshots/ as plain files, so counting blobs alone would make progress drop after every file."""
    total = _dir_size(repo / "blobs")
    snaps = repo / "snapshots"
    for root, _dirs, files in os.walk(snaps):
        for f in files:
            full = os.path.join(root, f)
            try:
                if not os.path.islink(full):
                    total += os.stat(full).st_size
            except OSError:
                pass
    return total


def _dir_size(path: Path) -> int:
    total = 0
    if not path.is_dir():
        return 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total
