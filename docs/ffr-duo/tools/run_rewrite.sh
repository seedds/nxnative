#!/bin/bash
# Rewrite ONLY main with this repository's patches.py (no shader compile), into a new folder; sdk/subsdk0 are linked from the build's patched folder.
# usage: run_rewrite.sh <out dir>
# environment: FFR_BUILD (the game's _build folder, required), FFR_REPO (default three levels up), PY (default python3; needs capstone, lz4)
set -eu
: "${FFR_BUILD:?set FFR_BUILD to the build folder of the game}"
REPO=${FFR_REPO:-$(cd "$(dirname "$0")/../../.." && pwd)}
PY=${PY:-python3}
B=$FFR_BUILD
mkdir -p "$1"; D=$(cd "$1" && pwd)
export DM_GAME=0100606026F12000
rc=0; ( cd "$REPO" && "$PY" dm/tools/patch_nso.py "$B/extract/v65536/ExeFS/main" "$D" main ) > "$D/rewrite.log" 2>&1 || rc=$?
echo "exit $rc" >> "$D/rewrite.log"
for f in "$B"/patched_v65536/sdk.* "$B"/patched_v65536/subsdk0.*; do [ -e "$D/$(basename "$f")" ] || ln -s "$f" "$D/$(basename "$f")"; done
grep -E 'stub|cuts|exit' "$D/rewrite.log" | tail -5
