#!/bin/bash
# Builds macos/build/<Name>.app (arm64, macOS 14+). Usage: build-app.sh [--sign "<Developer ID identity>"]
set -euo pipefail

UV_VERSION="0.13.17"
UV_SHA256="12d7e5283a4107716389940d8b7b9eff3e5e8152edf3cf51b26d3a7b6736b4ab"   # uv-aarch64-apple-darwin.tar.gz

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
BUILD="$HERE/build"
SIGN_ID=""
while [ $# -gt 0 ]; do
  case "$1" in
    --sign) SIGN_ID="${2:?--sign needs an identity}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

pj() { /usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/product.json" "$1"; }
NAME="$(pj name)"; SLUG="$(pj slug)"; BUNDLE_ID="$(pj bundle_id)"; VERSION="$(pj version)"
APP="$BUILD/$NAME.app"
echo "==> Building $NAME $VERSION ($BUNDLE_ID)"

mkdir -p "$BUILD/cache"

# 1. Swift binary
swift build -c release --arch arm64 --package-path "$HERE" --build-path "$BUILD/swiftpm"
BIN="$(find "$BUILD/swiftpm/out/Products/Release" "$BUILD/swiftpm/release" -maxdepth 1 -name VoiceApp -type f 2>/dev/null | head -1)"
[ -n "$BIN" ] || { echo "built binary not found" >&2; exit 1; }

# 2. Pinned uv (verify against pinned hash AND the published .sha256 file)
UV_TGZ="$BUILD/cache/uv-$UV_VERSION-aarch64-apple-darwin.tar.gz"
UV_URL="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz"
if [ ! -f "$UV_TGZ" ]; then echo "==> Downloading uv $UV_VERSION"; curl -fsSL "$UV_URL" -o "$UV_TGZ.part" && mv "$UV_TGZ.part" "$UV_TGZ"; fi
PUBLISHED="$(curl -fsSL "$UV_URL.sha256" | awk '{print $1}')"
ACTUAL="$(shasum -a 256 "$UV_TGZ" | awk '{print $1}')"
if [ "$ACTUAL" != "$UV_SHA256" ] || [ "$PUBLISHED" != "$UV_SHA256" ]; then
  echo "uv checksum mismatch: pinned=$UV_SHA256 published=$PUBLISHED actual=$ACTUAL" >&2
  rm -f "$UV_TGZ"; exit 1
fi
echo "==> uv $UV_VERSION checksum verified ($UV_SHA256)"
UV_X="$BUILD/cache/uv-$UV_VERSION"; rm -rf "$UV_X"; mkdir -p "$UV_X"; tar xzf "$UV_TGZ" -C "$UV_X"
for L in LICENSE-MIT LICENSE-APACHE; do
  [ -f "$BUILD/cache/uv-$UV_VERSION-$L" ] || curl -fsSL "https://raw.githubusercontent.com/astral-sh/uv/$UV_VERSION/$L" -o "$BUILD/cache/uv-$UV_VERSION-$L"
done

# 3. Icon
[ -f "$BUILD/AppIcon.icns" ] && [ "$BUILD/AppIcon.icns" -nt "$HERE/icon/make_icon.swift" ] || "$HERE/icon/make_icon.sh" "$BUILD/AppIcon.icns"

# 4. Assemble bundle
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/bin" "$APP/Contents/Resources/licenses/uv"
cp "$BIN" "$APP/Contents/MacOS/$SLUG"
cp "$BUILD/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
cp "$UV_X/uv-aarch64-apple-darwin/uv" "$APP/Contents/Resources/bin/uv"; chmod 755 "$APP/Contents/Resources/bin/uv"
cp "$BUILD/cache/uv-$UV_VERSION-LICENSE-MIT" "$APP/Contents/Resources/licenses/uv/LICENSE-MIT"
cp "$BUILD/cache/uv-$UV_VERSION-LICENSE-APACHE" "$APP/Contents/Resources/licenses/uv/LICENSE-APACHE"
echo "uv $UV_VERSION, https://github.com/astral-sh/uv (MIT or Apache-2.0)" > "$APP/Contents/Resources/licenses/uv/VERSION"

R="$APP/Contents/Resources"
EXCL=(--exclude __pycache__ --exclude '*.pyc' --exclude tests --exclude test --exclude .venv --exclude .DS_Store)
for d in server web voices; do
  if [ -d "$ROOT/$d" ]; then rsync -a "${EXCL[@]}" "$ROOT/$d/" "$R/$d/"; else echo "WARNING: $ROOT/$d missing; bundle will lack it" >&2; mkdir -p "$R/$d"; fi
done
for f in requirements-mlx.txt requirements-mlx.lock product.json; do
  [ -f "$ROOT/$f" ] && cp "$ROOT/$f" "$R/$f" || echo "note: $f not present in repo, not bundled"
done
[ -f "$R/requirements-mlx.lock" ] || echo "WARNING: no requirements-mlx.lock: the app will fall back to requirements-mlx.txt (unpinned)"
for f in "$ROOT"/LICENSE* "$ROOT"/THIRD_PARTY_NOTICES*; do [ -e "$f" ] && cp -R "$f" "$R/"; done || true

# 5. Info.plist from product.json
/usr/bin/python3 -I - "$APP/Contents/Info.plist" "$NAME" "$SLUG" "$BUNDLE_ID" "$VERSION" <<'PY'
import plistlib, sys
out, name, slug, bid, ver = sys.argv[1:]
plistlib.dump({
    "CFBundleName": name, "CFBundleDisplayName": name, "CFBundleExecutable": slug,
    "CFBundleIdentifier": bid, "CFBundleVersion": ver, "CFBundleShortVersionString": ver,
    "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0", "CFBundleIconFile": "AppIcon",
    "LSMinimumSystemVersion": "14.0", "LSArchitecturePriority": ["arm64"],
    "NSHighResolutionCapable": True, "NSPrincipalClass": "NSApplication",
    "LSApplicationCategoryType": "public.app-category.productivity",
    "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
}, open(out, "wb"))
PY
plutil -lint "$APP/Contents/Info.plist"

# 6. Sign (nested executables first)
if [ -n "$SIGN_ID" ]; then
  echo "==> Signing with Developer ID (hardened runtime)"
  codesign --force --options runtime --timestamp -s "$SIGN_ID" "$R/bin/uv"
  codesign --force --options runtime --timestamp -s "$SIGN_ID" "$APP"
else
  echo "==> Ad-hoc signing"
  codesign --force -s - "$R/bin/uv"
  codesign --force --deep -s - "$APP"
fi

echo "==> App: $APP"
codesign --verify --deep --strict --verbose=2 "$APP" && echo "codesign verify: OK"
