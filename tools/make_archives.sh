#!/usr/bin/env bash
# Build the two non-Mac release archives into dist/:
#   dist/<Name>-windows.zip     (run.ps1, ZeroLabs.bat, CRLF line endings for the Windows scripts)
#   dist/<Name>-linux.tar.gz    (run.sh with its executable bit; also runs on a Mac from source)
# <Name> comes from product.json. The file names and the top-level folder <Name>/ carry no version, so
# https://github.com/<owner>/<repo>/releases/latest/download/<Name>-windows.zip keeps working for every release.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="$PWD"
export COPYFILE_DISABLE=1  # macOS tar: no ._ files

jsonval() { sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" product.json | head -1; }
NAME="$(jsonval name)"
[ -n "$NAME" ] || { echo "product.json needs a name" >&2; exit 1; }
DIST="$ROOT/dist"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$DIST"

copy_common() { # <dest dir>
  local d="$1"; shift; mkdir -p "$d/tools"
  for dir in server web voices; do
    if [ -d "$dir" ]; then
      mkdir -p "$d/$dir"
      (cd "$dir" && find . \( -name __pycache__ -o -name .DS_Store -o -name '*.pyc' \) -prune -o -type f -print0 \
        | while IFS= read -r -d '' f; do mkdir -p "$d/$dir/$(dirname "$f")"; cp "$f" "$d/$dir/$f"; done)
    else
      echo "warning: $dir/ does not exist yet, not included" >&2
    fi
  done
  cp tools/smoke_test.py tools/launcher_check.py tools/transcribe_check.py "$d/tools/"
  cp product.json requirements-torch.txt requirements-torch-nodeps.txt "$d/"
  for f in requirements-torch-*.lock LICENSE* THIRD_PARTY_NOTICES* README.md "$@"; do
    [ -e "$f" ] && cp -R "$f" "$d/" || echo "warning: $f not found, not included" >&2
  done
}

# ---- Windows ------------------------------------------------------------------------------------------------
W="$STAGE/win/$NAME"; mkdir -p "$W"
copy_common "$W"
for f in run.ps1 ZeroLabs.bat; do sed 's/\r$//; s/$/\r/' "$f" > "$W/$f"; done
rm -f "$DIST/$NAME-windows.zip"
(cd "$STAGE/win" && zip -q -r -X "$DIST/$NAME-windows.zip" "$NAME")

# ---- Linux (and Mac from source) ---------------------------------------------------------------------------------
L="$STAGE/linux/$NAME"; mkdir -p "$L"
copy_common "$L" requirements-mlx.txt requirements-mlx.lock
cp run.sh "$L/run.sh"; chmod 755 "$L/run.sh"
rm -f "$DIST/$NAME-linux.tar.gz"
(cd "$STAGE/linux" && tar -czf "$DIST/$NAME-linux.tar.gz" "$NAME")

ls -l "$DIST"
