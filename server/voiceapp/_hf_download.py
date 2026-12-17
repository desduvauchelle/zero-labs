"""Model download worker. Run as a script in its own short-lived process by model_store.py:

    python -I _hf_download.py <cache_dir> <repo_id> [<repo_id> ...]

Why a separate process: huggingface_hub keeps a pooled HTTP session (and, with Xet, its own pool) open
after a download, so the server was left holding ~10 idle sockets to Hugging Face CDN hosts until it
restarted. Neither huggingface-hub 0.36 (torch) nor 2.x (MLX) can close all of them, but the OS closes
every socket when this process exits.

Protocol on stdout, one line each (everything else, such as progress bars, goes to stderr):
    ZL:TOTAL <bytes>          all repos looked up, download starting
    ZL:ERR_SIZE <message>     could not look up the model size (exit 2)
    ZL:ERR_DL <message>       the download stopped (exit 3)
    ZL:DONE                   every repo downloaded (exit 0)
The parent keeps our stdin open; end-of-file there means the server died, so we exit too.
"""

import os
import sys
import threading


def _exit_when_parent_dies() -> None:
    try:
        while os.read(0, 4096):  # raw fd read: a buffered sys.stdin read would abort interpreter shutdown
            pass
    except OSError:
        pass
    os._exit(1)


def _say(line: str) -> None:
    sys.stdout.write("ZL:" + line.replace("\n", " ") + "\n")
    sys.stdout.flush()


def main() -> int:
    cache_dir, repos = sys.argv[1], sys.argv[2:]
    threading.Thread(target=_exit_when_parent_dies, daemon=True).start()
    os.environ.pop("HF_HUB_OFFLINE", None)
    from huggingface_hub import HfApi, constants, snapshot_download

    constants.HF_HUB_OFFLINE = False
    try:
        total = 0
        for repo in repos:
            info = HfApi().model_info(repo, files_metadata=True)
            total += sum((s.size or 0) for s in info.siblings)
    except Exception as e:
        _say(f"ERR_SIZE {type(e).__name__}: {e}")
        return 2
    _say(f"TOTAL {total}")
    try:
        for repo in repos:
            snapshot_download(repo, cache_dir=cache_dir)
    except Exception as e:
        _say(f"ERR_DL {type(e).__name__}: {e}")
        return 3
    _say("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
