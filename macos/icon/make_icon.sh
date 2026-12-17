#!/bin/bash
# Usage: make_icon.sh <output AppIcon.icns>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$1"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
swift "$HERE/make_icon.swift" "$TMP/raw"
SET="$TMP/AppIcon.iconset"; mkdir -p "$SET"
r="$TMP/raw"
cp "$r/icon_16.png" "$SET/icon_16x16.png";       cp "$r/icon_16x2.png" "$SET/icon_16x16@2x.png"
cp "$r/icon_32.png" "$SET/icon_32x32.png";       cp "$r/icon_32x2.png" "$SET/icon_32x32@2x.png"
cp "$r/icon_128.png" "$SET/icon_128x128.png";    cp "$r/icon_128x2.png" "$SET/icon_128x128@2x.png"
cp "$r/icon_256.png" "$SET/icon_256x256.png";    cp "$r/icon_256x2.png" "$SET/icon_256x256@2x.png"
cp "$r/icon_512.png" "$SET/icon_512x512.png";    cp "$r/icon_512x2.png" "$SET/icon_512x512@2x.png"
iconutil -c icns "$SET" -o "$OUT"
cp "$r/icon_512x2.png" "$(dirname "$OUT")/AppIcon-preview.png"
