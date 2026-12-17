#!/usr/bin/env bash
# Run the app from source in your default browser (macOS Apple Silicon, Linux, Intel Mac).
# First run creates a Python environment and installs everything (needs internet); later runs start in seconds.
#
# Usage: ./run.sh [--cpu | --gpu] [--no-open] [--port N] [--setup-only] [--reinstall] [--help]
#   --cpu         PyTorch on the CPU (Linux). Default when no NVIDIA GPU is found.
#   --gpu         PyTorch with CUDA (Linux, NVIDIA). Default when `nvidia-smi` works.
#   --no-open     do not open the browser
#   --port N      listen on port N (default: a free port)
#   --setup-only  install everything, check the imports, exit 0 without starting the server
#   --reinstall   delete the environment first and install from scratch
# Environment: VOICEAPP_DATA_DIR, VOICEAPP_TORCH_INDEX (e.g. https://download.pytorch.org/whl/cu128).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPEN_BROWSER=1; FLAVOUR=""; PORT_ARG=0; SETUP_ONLY=0; REINSTALL=0
CUDA_INDEX_DEFAULT="https://download.pytorch.org/whl/cu130"
CPU_INDEX="https://download.pytorch.org/whl/cpu"

die() { echo "Error: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --cpu) FLAVOUR=cpu ;;
    --gpu) FLAVOUR=cuda ;;
    --no-open) OPEN_BROWSER=0 ;;
    --setup-only) SETUP_ONLY=1 ;;
    --reinstall) REINSTALL=1 ;;
    --port) shift; [ $# -gt 0 ] || die "--port needs a number"; PORT_ARG="$1" ;;
    --port=*) PORT_ARG="${1#--port=}" ;;
    -h|--help) sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option '$1' (try --help)" ;;
  esac
  shift
done
case "$PORT_ARG" in ''|*[!0-9]*) die "--port must be a number" ;; esac

OS="$(uname -s)"; ARCH="$(uname -m)"
case "$OS" in
  Darwin|Linux) ;;
  *) die "unsupported system '$OS'. On Windows use ZeroLabs.bat (run.ps1)." ;;
esac

if ! command -v uv >/dev/null 2>&1; then
  {
    echo "Error: 'uv' (the Python package manager this app uses) was not found on your PATH."
    echo "Install it with the official one-liner, open a new terminal, and run this script again:"
    echo "    curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo "More options: https://docs.astral.sh/uv/getting-started/installation/"
  } >&2
  exit 1
fi

jsonval() { # <key> <file>  (flat string value from product.json, no python needed)
  sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" "$2" | head -1
}
SLUG="$(jsonval slug "$ROOT/product.json")"
[ -n "$SLUG" ] || die "cannot read the slug from $ROOT/product.json"

if [ -n "${VOICEAPP_DATA_DIR:-}" ]; then DATA_DIR="$VOICEAPP_DATA_DIR"
elif [ "$OS" = "Darwin" ]; then DATA_DIR="$HOME/Library/Application Support/$SLUG"
else DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$SLUG"; fi
VENV="$DATA_DIR/venv"
MARKER="$VENV/.setup-ok"
mkdir -p "$DATA_DIR"

# ---- which backend / requirement files ------------------------------------------------------------
if [ "$OS" = "Darwin" ] && [ "$ARCH" = "arm64" ]; then
  BACKEND=mlx
  [ -z "$FLAVOUR" ] || echo "Note: --cpu/--gpu only apply to the PyTorch backend; ignored on Apple Silicon." >&2
  FLAVOUR=mlx
  REQ_FILES=("$ROOT/requirements-mlx.lock")
else
  BACKEND=torch
  if [ "$OS" = "Darwin" ]; then echo "Warning: Intel Macs are not officially supported (PyTorch no longer ships wheels for them); trying anyway." >&2; fi
  HAS_NVIDIA=0
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then HAS_NVIDIA=1; fi
  if [ -z "$FLAVOUR" ]; then [ "$HAS_NVIDIA" = 1 ] && FLAVOUR=cuda || FLAVOUR=cpu; fi
  if [ "$FLAVOUR" = cuda ] && [ "$HAS_NVIDIA" = 0 ]; then
    die "--gpu was requested but 'nvidia-smi' does not work here (no NVIDIA driver/GPU found). Use --cpu, or install the NVIDIA driver."
  fi
  if [ "$FLAVOUR" = cuda ]; then TORCH_INDEX="${VOICEAPP_TORCH_INDEX:-$CUDA_INDEX_DEFAULT}"; else TORCH_INDEX="${VOICEAPP_TORCH_INDEX:-$CPU_INDEX}"; fi
  if [ "$OS" = "Linux" ] && [ "$ARCH" = "x86_64" ] && [ -f "$ROOT/requirements-torch-linux.lock" ]; then
    MAIN_REQ="$ROOT/requirements-torch-linux.lock"
  else
    MAIN_REQ="$ROOT/requirements-torch.txt"
  fi
  REQ_FILES=("$MAIN_REQ" "$ROOT/requirements-torch-nodeps.txt")
fi
for f in "${REQ_FILES[@]}"; do [ -f "$f" ] || die "missing requirements file $f"; done

hash_stdin() { if command -v sha256sum >/dev/null 2>&1; then sha256sum | cut -c1-16; else shasum -a 256 | cut -c1-16; fi; }
WANT_HASH="$(cat "${REQ_FILES[@]}" | hash_stdin)"
WANT_BUILD="$FLAVOUR ${TORCH_INDEX:-}"   # which torch build; changing it needs a fresh environment
WANT_MARKER="build=$WANT_BUILD
reqs=$WANT_HASH"

# ---- environment -----------------------------------------------------------------------------------
if [ "$REINSTALL" = 1 ] && [ -d "$VENV" ]; then
  echo "Removing the old environment in $VENV ..."; rm -rf "$VENV"
fi
if [ -f "$MARKER" ] && [ "$(sed -n 1p "$MARKER")" != "build=$WANT_BUILD" ]; then
  echo "The PyTorch build changed ($(sed -n 1p "$MARKER") -> build=$WANT_BUILD); recreating the environment ..."
  rm -rf "$VENV"
fi
VENV_PY="$VENV/bin/python"
if [ ! -x "$VENV_PY" ]; then
  echo "Creating Python 3.12 environment in $VENV ..."
  uv venv --python 3.12 "$VENV"
fi

if [ ! -f "$MARKER" ] || [ "$(cat "$MARKER")" != "$WANT_MARKER" ]; then
  rm -f "$MARKER"
  echo "Installing dependencies ($BACKEND, $FLAVOUR) - first run only, needs internet; this can take several minutes ..."
  if [ "$BACKEND" = mlx ]; then
    uv pip install --python "$VENV_PY" -r "${REQ_FILES[0]}"
    CHECK='import mlx.core, mlx_audio.tts.utils; print("mlx ok")'
  else
    uv pip install --python "$VENV_PY" "torch==2.11.0" "torchaudio==2.11.0" \
      --index-url "$TORCH_INDEX" --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match
    uv pip install --python "$VENV_PY" -r "${REQ_FILES[0]}"
    uv pip install --python "$VENV_PY" --no-deps -r "${REQ_FILES[1]}"
    CHECK='import torch, qwen_tts; print("torch", torch.__version__, "cuda available:", torch.cuda.is_available())'
  fi
  echo "Checking the installation ..."
  PYTHONUTF8=1 "$VENV_PY" -c "$CHECK" || die "the installed packages do not import (see above). Run again with --reinstall."
  echo "$WANT_MARKER" > "$MARKER"
  echo "Setup complete."
fi

if [ "$SETUP_ONLY" = 1 ]; then echo "Setup only: done. Environment: $VENV"; exit 0; fi

# ---- start the server --------------------------------------------------------------------------------
TMP="$(mktemp -d)"
export PYTHONUTF8=1 PYTHONUNBUFFERED=1 HF_HUB_DISABLE_SYMLINKS_WARNING=1
[ "$FLAVOUR" = cpu ] && [ "$BACKEND" = torch ] && export VOICEAPP_DEVICE="${VOICEAPP_DEVICE:-cpu}"
PYTHONPATH="$ROOT/server" "$VENV_PY" -m voiceapp --port "$PORT_ARG" --data-dir "$DATA_DIR" \
  --web-dir "$ROOT/web" --presets-dir "$ROOT/voices/presets" --product "$ROOT/product.json" \
  --no-stdin-watch >"$TMP/out" 2> >(tee "$TMP/err" >&2) &
PID=$!
cleanup() { kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true; rm -rf "$TMP"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

READY=""
for _ in $(seq 1 1800); do  # up to 3 minutes: importing PyTorch on a cold disk can be slow
  if ! kill -0 "$PID" 2>/dev/null; then die "the server exited before it was ready (see messages above)."; fi
  READY="$(grep -m1 '^READY ' "$TMP/out" || true)"
  [ -n "$READY" ] && break
  sleep 0.1
done
[ -n "$READY" ] || die "the server did not become ready within 3 minutes."

PORT="$(echo "$READY" | sed -n 's/.*"port": *\([0-9]*\).*/\1/p')"
TOKEN="$(echo "$READY" | sed -n 's/.*"token": *"\([^"]*\)".*/\1/p')"
URL="http://127.0.0.1:$PORT/?token=$TOKEN"
echo "$READY"
echo "Open: $URL   (Ctrl-C to stop)"
if [ "$OPEN_BROWSER" = 1 ]; then
  if [ "$OS" = "Darwin" ]; then open "$URL"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || echo "Could not open a browser; open the link above yourself." >&2
  else echo "xdg-open not found; open the link above in your browser."; fi
fi
wait "$PID"
