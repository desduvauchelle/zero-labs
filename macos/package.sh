#!/bin/bash
# Zips the built app: macos/build/<Name>-macos-arm64.zip (no version, so releases/latest/download/<Name>-macos-arm64.zip stays valid) and prints its SHA-256.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
pj() { /usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$HERE/../product.json" "$1"; }
NAME="$(pj name)"; SLUG="$(pj slug)"; VERSION="$(pj version)"
APP="$HERE/build/$NAME.app"
[ -d "$APP" ] || { echo "Build first: $HERE/build-app.sh" >&2; exit 1; }
ZIP="$HERE/build/$NAME-macos-arm64.zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"
echo "$ZIP"
shasum -a 256 "$ZIP"
