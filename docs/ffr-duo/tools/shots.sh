#!/bin/bash
# Headless FFR run on the Mac with screenshots at given frames, a scripted pad route, and RSS sampling.
# usage: [KEYS=...] [SEED=<save dir>] [HOSTBIN=...] shots.sh <tag> <aspect|none> <outres> <patched dir> <shot frames> [timeout s]
#   aspect   1.43 (Duo) or none (16:9);  outres 1920x1344 or 1920x1080;  patched dir: a rewritten main (run_rewrite.sh output)
#   shot frames: comma list, e.g. 1400,2300,9800
# environment:
#   FFR_BUILD  the game's build folder made by build_ipa_from_nsp.py --platform mac (…/0100606026F12000_build), required
#   FFR_OUT    where logs, saves and PNGs go (default ./ffr-out)
#   FFR_REPO   this repository (default: three levels above this script)
#   HOSTBIN    dmhost to run (default the repository's dm/host/gen/0100606026F12000/dmhost: make -C dm/host GAME=0100606026F12000)
#   KEYS       DM_KEYS route (default: the game README's new-game route at 30 fps)
#   SEED       a save folder to copy as the starting save (e.g. one left by an earlier run), else a fresh save
# Runs ONE game at a time; refuses if a dmhost is already running. Writes <tag>.log, <tag>.rss, <tag>_<frame>.png.
set -u
: "${FFR_BUILD:?set FFR_BUILD to the build folder of the game}"
OUT=${FFR_OUT:-$PWD/ffr-out}; mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
REPO=${FFR_REPO:-$(cd "$(dirname "$0")/../../.." && pwd)}
HOST=${HOSTBIN:-$REPO/dm/host/gen/0100606026F12000/dmhost}
B=$FFR_BUILD
TAG=$1; ASP=$2; RES=$3; PD=$(cd "$4" && pwd); SHOTS=$5; TMO=${6:-1000}
ROUTE='f600:A,f1500:A,f1700:A,f1850:Up,f1950:A,f2400:A*36/150,f7950:B,f8100:B,f8250:B,f8400:B'
if pgrep -x dmhost >/dev/null; then echo "dmhost already running"; exit 1; fi
rm -rf "$OUT/save_$TAG" "$OUT/save_$TAG.lock" "$OUT/save_$TAG.work" "$OUT/temp_$TAG"; mkdir -p "$OUT/temp_$TAG"
if [ -n "${SEED:-}" ] && [ "$SEED" != none ]; then cp -R "$SEED" "$OUT/save_$TAG"; else mkdir -p "$OUT/save_$TAG"; fi
cd "$B/run"
EXTRA=""
if [ "$ASP" != "none" ]; then EXTRA="DM_SCREEN_ASPECT=$ASP"; fi
env DM_ROOT="$B" DM_ROMFS="$B/extract/v65536/RomFS.img" DM_SAVE="$OUT/save_$TAG" DM_TEMP="$OUT/temp_$TAG" \
  DM_MSL_DIR="$B/shader/cache" DM_FONT_DIR="$B/font" DM_OBSOLETE="$B/obsolete" \
  DM_NVN_SHMAP="$B/profile/0100606026F12000/shader_map.tsv" DM_LANG=en-US DM_FPS_TARGET=30 $EXTRA \
  DM_KEYS="${KEYS:-$ROUTE}" DM_NVN_SHOT_OUT="$RES" DM_NVN_SHOT="$SHOTS:$OUT/${TAG}_%d.png" \
  timeout "$TMO" "$HOST" "$PD" > "$OUT/${TAG}.log" 2>&1 &
TP=$!
START=$(date +%s)
echo "t_s rss_kb log_bytes shots" > "$OUT/${TAG}.rss"
while kill -0 $TP 2>/dev/null; do
  P=$(pgrep -x dmhost | head -1)
  R=$( [ -n "$P" ] && ps -o rss= -p "$P" | tr -d ' ')
  echo "$(( $(date +%s)-START )) ${R:-0} $(stat -f %z "$OUT/${TAG}.log") $(ls "$OUT/${TAG}"_*.png 2>/dev/null | wc -l | tr -d ' ')" >> "$OUT/${TAG}.rss"
  sleep 30
done
wait $TP; echo "exit $?" >> "$OUT/${TAG}.log"
grep -E 'picture shape|WindowInitialize|screen shape' "$OUT/${TAG}.log" | head
echo "[RED] lines: $(grep -c '\[RED\]' "$OUT/${TAG}.log")"
