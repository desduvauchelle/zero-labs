# Architecture and local API

The product name lives in exactly one place, `product.json` at the repo root; the server, the web UI
(via `/api/status`) and the macOS build script all read it from there. Never hard-code the name elsewhere.

## Pieces

- `server/` Python 3.12 package `voiceapp`. Standard-library HTTP server (no web framework) bound to 127.0.0.1.
  Holds the Qwen3-TTS Base model (`mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit`) through `mlx-audio`.
  Every voice, preset or cloned, is a reference clip + its exact transcript fed to the Base model.
- `web/` static UI (plain HTML, CSS, JS, no build step, no CDN, no network), served by the server at `/`.
- `voices/presets/<id>/` bundled default voices: `reference.wav` (24 kHz mono 16-bit), `reference.txt`,
  `voice.json` (`{"id","name","description","origin"}`), `preview.wav`.
- `macos/` Swift app shell: a window with a WKWebView on the local server, a native first-run setup
  screen, and a build script that produces `<Name>.app`. It bundles `uv`, `server/`, `web/`, `voices/`,
  `requirements.txt`, `product.json` in `Contents/Resources`.
- `run.sh` runs the same thing from source in the default browser (needs `uv`).

## Platforms and backends

The server and web UI are the same on every OS; only the speech backend and the launcher differ.

| OS | Backend (`server/voiceapp/backends/`) | Model | Launcher |
|---|---|---|---|
| macOS, Apple Silicon | `mlx_backend` (mlx-audio, Apple GPU) | `mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit` | the `.app`, or `./run.sh` |
| Linux x86_64 | `torch_backend` (official `qwen-tts` package on PyTorch; CPU, or NVIDIA GPU with CUDA) | `Qwen/Qwen3-TTS-12Hz-0.6B-Base` | `./run.sh` |
| Windows 10/11 x86_64 | `torch_backend` (same) | same | `ZeroLabs.bat` (calls `run.ps1`) |

A backend implements `load()` and `synthesize(text, ref_wav_path, ref_text) -> (float32 mono samples, sample_rate)`.
`VOICEAPP_BACKEND=mlx|torch` and `VOICEAPP_DEVICE=cpu|cuda|mps` override the automatic choice.
Dependencies are split: `requirements-mlx.{txt,lock}` and `requirements-torch.{txt,lock}`; launchers install the
lock for their platform into `<data dir>/venv` with `uv`. `/api/status` reports `backend` and `platform`.
Torch launch details: `run.sh` / `run.ps1` take `--cpu|--gpu` (`-Cpu|-Gpu`), `--no-open`, `--port N`, `--setup-only`,
`--reinstall`. First run creates `<data dir>/venv` with uv, installs `torch==2.11.0` + `torchaudio==2.11.0` from the
PyTorch index (CPU, or `cu130` when `nvidia-smi` works), then `requirements-torch-<os>.lock` (or `requirements-torch.txt`),
then `qwen-tts` with `--no-deps` (`requirements-torch-nodeps.txt`; its `gradio` dependency is demo-only). A marker
`<data dir>/venv/.setup-ok` (torch build + hash of the requirement files) skips reinstalling. The model is loaded from the
local Hugging Face snapshot (`Qwen/Qwen3-TTS-12Hz-0.6B-Base`); `/api/status` `backend.device` is `cpu` or `cuda`.
Runtime verification for every OS is `tools/smoke_test.py`; CI is `.github/workflows/ci.yml`.

Data directory per OS: macOS `~/Library/Application Support/<slug>`, Windows `%LOCALAPPDATA%\<slug>`,
Linux `$XDG_DATA_HOME/<slug>` (default `~/.local/share/<slug>`).

## Data directory

`~/Library/Application Support/<slug>/` (override with env `VOICEAPP_DATA_DIR`):
`venv/`, `models/` (used as `HF_HOME`), `voices/<id>/` (the user's imported clones: `reference.wav`,
`reference.txt`, `voice.json`), `outputs/<id>.wav`. Nothing in here is ever uploaded. The only network
use in the whole app is the first-run dependency install and the model download from Hugging Face.
After the model is present the server sets `HF_HUB_OFFLINE=1`.

## Server command

`<venv>/bin/python -m voiceapp --port 0 --data-dir <dir> --web-dir <dir> --presets-dir <dir> --product <product.json>`

On start it prints exactly one line to stdout: `READY {"port": 51234, "token": "<random hex>"}` and then
only logs to stderr. It exits when stdin reaches EOF (the app closes the pipe on quit) or on SIGTERM.
On POSIX it also exits within about a second when its parent process disappears (re-parenting is detected with
`getppid()`), as a second line of defence for a hard-killed app. `--no-stdin-watch` disables both (used by `run.sh`).

Security: requests whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` get 403. Every
`/api/` request must carry the token, as header `X-Token` or query `?token=` (needed for `<audio src>`);
otherwise 401. The UI is opened as `http://127.0.0.1:<port>/?token=<token>` and reads the token from the URL.

## API (JSON unless noted; errors are `{"error": {"code": "...", "message": "human sentence"}}` with a 4xx/5xx status)

- `GET /api/status` →
  `{"product": {"name","slug"}, "model": {"id","state","downloaded_bytes","total_bytes","error"}, "engine": {"state","error"}, "busy": bool}`
  - `model.state`: `missing | downloading | ready | error`
  - `engine.state`: `idle | loading | ready | error` (model loaded in memory)
- `POST /api/model/download` → 202. Starts (or resumes) the model download in the background; poll status.
- `GET /api/voices` → `{"voices": [{"id","name","description","kind": "preset"|"clone","preview_url": str|null,"created_at": str|null}]}`
  Preset previews work before the model is downloaded.
- `GET /api/voices/<id>/preview.wav` → audio/wav (presets only).
- `POST /api/voices` (clone import) body `{"name": str, "transcript": str, "consent": true, "filename": "me.m4a", "audio_base64": str}`
  → 201 `{"voice": {...}}`. Works without the model. Rules, each with its own error code:
  `consent_required` (consent must be literally true), `name_required` (1 to 40 chars), `transcript_required`
  (at least 3 words), `audio_unreadable` (cannot be decoded; decoding is done with macOS `afconvert`, so wav, mp3,
  m4a, aiff, caf, flac work), `audio_too_short` (< 3 s), `audio_too_long` (> 30 s), `audio_silent`,
  `file_too_large` (> 25 MB). The sample is converted to 24 kHz mono 16-bit WAV, leading/trailing silence
  trimmed, peak-normalised to -1 dBFS, and stored only in the data directory.
- `DELETE /api/voices/<id>` → 204 (clones only; presets give 403 `preset_readonly`). Removes the sample and transcript.
- `POST /api/generate` body `{"text": str, "voice_id": str}` → 200
  `{"id","voice_id","audio_url": "/api/outputs/<id>.wav","elapsed_seconds": float,"audio_seconds": float,"sample_rate": 24000,"chars": int}`
  Synchronous. `elapsed_seconds` is real wall-clock time measured around the whole generation (including model
  load when it was not loaded yet; then `"included_model_load": true`). Text is split into sentences, generated
  in order and joined with short pauses. Limits: 1 to 5000 chars (`text_required`, `text_too_long`). Errors:
  `model_missing` (409), `busy` (409, one generation at a time), `voice_not_found` (404), `generation_failed` (500).
- `GET /api/outputs/<id>.wav` → audio/wav, supports `Range`. With `?download=1` adds
  `Content-Disposition: attachment; filename="<slug>-<voice>-<timestamp>.wav"`.
- `GET /api/outputs/<id>/path` → `{"path": "/abs/file.wav", "suggested_name": "..."}` (used by the macOS shell's save panel).

## Web UI ↔ macOS shell bridge

When `window.webkit?.messageHandlers?.native` exists the UI is inside the app:
- export: `native.postMessage({"type":"export","id":"<output id>"})` → the shell shows a save panel and copies the WAV,
  then calls `window.nativeExportResult({"ok": bool, "path": str|null, "display": str|null, "cancelled": bool})`
  (`display` is `path` with the home directory shown as `~`; the UI prints it).
- import: the UI uses a normal `<input type="file" accept="audio/*">` (the shell implements the WKWebView open panel).
In a plain browser, export is a link to `/api/outputs/<id>.wav?download=1&token=...`.
