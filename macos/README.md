# macOS app shell

A Swift package (no Xcode project): AppKit window + SwiftUI + WKWebView. Requires macOS 14+, Apple Silicon.
Name, slug, bundle id and version come from the repo's `product.json`; nothing is hard-coded.

## Build

    ./build-app.sh                       # ad-hoc signed -> build/<Name>.app
    ./build-app.sh --sign "Developer ID Application: ..."   # hardened runtime + timestamp
    ./package.sh                         # build/<Name>-macos-arm64.zip + SHA-256

The script bundles `server/`, `web/`, `voices/`, `requirements-mlx.txt`, `requirements-mlx.lock` (if present),
`product.json`, `LICENSE*`, `THIRD_PARTY_NOTICES*`, and a pinned `uv` (version and SHA-256 are at the top of
`build-app.sh`; the tarball is checked against both the pinned hash and the published `.sha256`, cached in
`build/cache/`). Notarization is not done here.

## What it does

1. If `<data>/venv/.setup-ok` does not contain the SHA-256 of the bundled `requirements-mlx.lock`, it shows the
   native setup screen and runs: `uv venv --python 3.12 <data>/venv`, then
   `uv pip install --python <data>/venv/bin/python -r requirements-mlx.lock` (falls back to
   `requirements-mlx.txt` with a log note if the lock is absent). uv runs with `UV_PYTHON_INSTALL_DIR=<data>/python`,
   `UV_CACHE_DIR=<data>/uv-cache`, `UV_PYTHON_PREFERENCE=only-managed`, `UV_NO_CONFIG=1`. Failures show the failing
   step, last 20 log lines, "Try again" and "Copy details".
2. Starts `<data>/venv/bin/python -m voiceapp --port 0 ...` (see `docs/architecture.md`), keeps stdin open,
   waits up to 60 s for `READY {...}`, loads `http://127.0.0.1:<port>/?token=<token>`.
3. If the server dies, an overlay shows its stderr tail with a Restart button. Quit/SIGTERM/SIGINT/SIGHUP stop the
   child (stdin closed, then SIGTERM, then SIGKILL).

Data dir: `~/Library/Application Support/<slug>/`, or `VOICEAPP_DATA_DIR`.
The server's stderr is also kept in `<data>/logs/server.log` (cut down to the last ~1 MB at each start; the "engine stopped" screen names this path).

## Debug / test environment variables

| Variable | Effect |
|---|---|
| `VOICEAPP_DATA_DIR` | data directory override |
| `VOICEAPP_FAKE_SERVER=/path/fake_server.py` | run that script with `/usr/bin/python3` (or `VOICEAPP_FAKE_PYTHON`) instead of the venv server, and skip setup (unless `VOICEAPP_FORCE_SETUP=1`) |
| `VOICEAPP_REQUIREMENTS` | install from this file instead of the bundled lock (setup tests) |
| `VOICEAPP_RESOURCES`, `VOICEAPP_UV` | use another Resources dir / uv binary |
| `VOICEAPP_DEBUG=1` | enable the web inspector |
| `VOICEAPP_TEST_HOOK=1` | enable the test hook below |
| `VOICEAPP_TEST_EXPORT_DIR=/dir` | only with `VOICEAPP_TEST_HOOK=1`: "Export WAV" skips the save panel and copies into this directory (same copy + `nativeExportResult` path) |

Env vars reach an app started with `open` via `open -g -n --env KEY=VALUE ... <App>.app`.
`Tests/fake_server.py` is a stdlib stand-in server (`FAKE_DIE_AFTER=<s>` crashes it, `FAKE_NO_READY=1` never says READY).

Headless setup check (no UI): `<App>.app/Contents/MacOS/<slug> --selftest-setup` with `VOICEAPP_DATA_DIR` and
`VOICEAPP_REQUIREMENTS` set; prints each step and exits 0/1.

## Test hook (off by default)

With `VOICEAPP_TEST_HOOK=1` the app polls `<data>/test-hook/` every 0.4 s:
- write JS to `in.js` -> it is evaluated in the web view (`await eval(...)`, promises are awaited) and the JSON
  `{"ok":true,"result":...}` / `{"ok":false,"error":...}` appears in `out.json`;
- `touch snap` -> `snapshot.png` (web view snapshot at 2x pixels when running, window contents otherwise);
- write `burst.json` (`{"name","count","interval_ms","width"}`) -> frames `burst/<name>/f00001.png` + `index.txt` (`n epoch_ms`) on a timer, `burst-stop` ends it; used to record real UI animation;
- `state.json` is rewritten on every phase change: phase, window number (for `screencapture -l`), error text, setup steps.

In test-hook mode the web view also ignores window occlusion and WebKit's hidden-page timer throttling, so a background (covered) window keeps real-time timers and painting.

## Note

The page origin includes the random server port, so `localStorage` does not persist between launches.
