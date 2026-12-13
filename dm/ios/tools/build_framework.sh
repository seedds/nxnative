#!/bin/bash
# A game framework for an app that hosts the engine (project-framework.yml, dm/ios/framework/DmGame.h; docs/frontends.md, A game framework on iOS).
# Usage: dm/ios/tools/build_framework.sh <folder>, in build_ipa.sh's environment (GAME, W, ...), whose --prepare-xcode makes the sources, shaders and pipeline archive.
#   <folder>/DmGame.framework is unsigned and holds the host, the game view and the modules. Beside it is what the app keeps outside its code: shaders/ (DM_MSL_DIR),
#   pipelines/ (DM_PSO_BUNDLE, when the build made one) and data/ (romfs.img or romfs/, with aoc/, html/, jit/ and mods/<NNN> when the game has them: DM_ROMFS, DM_AOC_DIR,
#   DM_ROMFS_OVERLAY).
#   Each part is an APFS clone, so it costs no space.
set -euo pipefail
die() { echo "[RED] build_framework.sh: $*" >&2; exit 1; }
t() { echo "[$(date +%H:%M:%S)] $*"; }
[ $# = 1 ] || die "usage: build_framework.sh <folder>"
[ -z "${PROGRAMS_TSV:-}" ] || die "a game of several programs is not supported in a game framework"
: "${W:?W, the work folder of the game}"
IOS_SOURCE=$(cd "$(dirname "$0")/.." && pwd)
OUT=$(mkdir -p "$1" && cd "$1" && pwd) || die "mkdir $1"
P=$W/build/ios/framework
DM_XCODE_PROJECT_DIR=$P DM_ENTITLEMENTS= bash "$IOS_SOURCE/tools/build_ipa.sh" --prepare-xcode || die "build_ipa.sh --prepare-xcode"
cd "$P"
source Gen/resources.env
app_plist() { plutil -extract "$1" raw -o - Gen/Info.plist 2> /dev/null; }
setting() { xcodebuild -project DmIOS.xcodeproj -target DmIOS -showBuildSettings 2> /dev/null | sed -n "s/^ *$1 = //p" | head -1; }
export DM_BUNDLE_ID DM_APP_VERSION DM_DISPLAY_NAME DM_LANG
DM_BUNDLE_ID=$(setting PRODUCT_BUNDLE_IDENTIFIER) DM_APP_VERSION=$(setting MARKETING_VERSION) DM_DISPLAY_NAME=$(app_plist CFBundleDisplayName) DM_LANG=$(app_plist DMLanguage)
[ -n "$DM_BUNDLE_ID" ] && [ -n "$DM_APP_VERSION" ] || die "no bundle ID or version in the prepared project $P"
ln -sfn "$IOS_SOURCE/framework" framework
cp "$IOS_SOURCE/project-framework.yml" . && mkdir -p Gen/framework
xcodegen generate -q --spec project-framework.yml > /dev/null || die "xcodegen (project-framework.yml)"
for key in DMCommit DMChain; do v=$(app_plist "$key") && plutil -replace "$key" -string "$v" -- Gen/framework/Info.plist; done
[ "$(app_plist MetalCaptureEnabled)" != true ] || plutil -replace MetalCaptureEnabled -bool true -- Gen/framework/Info.plist
BUILD_ID=$(awk -F '\t' '$1 == "# BUILD_ID" { print $2; exit }' Gen/dm/main.fixups.tsv 2> /dev/null)
[ -z "$BUILD_ID" ] || plutil -replace DMBuildID -string "$BUILD_ID" -- Gen/framework/Info.plist
t "xcodebuild (Release, unsigned, the game framework)"
DD=$P/dd
xcodebuild -project DmGame.xcodeproj -target DmGame -configuration Release -sdk iphoneos CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY= \
  SYMROOT="$DD/Build/Products" OBJROOT="$DD/Build/Intermediates.noindex" build > build.log 2>&1 \
  || { grep -E 'error:' build.log | head -20; die "xcodebuild, log $P/build.log"; }
BUILT=$DD/Build/Products/Release-iphoneos/DmGame.framework
[ -f "$BUILT/DmGame" ] || die "no built framework at $BUILT"
# Each part is cloned whole under a temporary name and renamed into place, so a failed copy leaves what was there
place() { rm -rf -- "$2.part" && mkdir -p "$(dirname "$2")" && cp -cRp -- "$1" "$2.part" && rm -rf -- "$2" && mv -- "$2.part" "$2" || { rm -rf -- "$2.part"; die "copy $1 to $2"; }; }
place "$BUILT" "$OUT/DmGame.framework"
rm -rf "$OUT/shaders" "$OUT/pipelines" "$OUT/data"
if [ "$DM_RESOURCE_MSLDIR" != none ]; then
  place "$DM_RESOURCE_SHADERS" "$OUT/shaders/$(basename "$DM_RESOURCE_SHADERS")"
  GL=$(dirname "$DM_RESOURCE_SHADERS")/gl
  case "$DM_RESOURCE_MSLDIR" in b-*) [ ! -f "$GL/gl_shaders.metallib" ] || place "$GL" "$OUT/shaders/gl";; esac
fi
[ -z "$DM_RESOURCE_PSO" ] || place "$DM_RESOURCE_PSO" "$OUT/pipelines"
if [ -f "$DM_RESOURCE_ROMFS" ]; then place "$DM_RESOURCE_ROMFS" "$OUT/data/romfs.img"; else place "$DM_RESOURCE_ROMFS" "$OUT/data/romfs"; fi
[ -z "$DM_RESOURCE_AOC" ] || place "$DM_RESOURCE_AOC" "$OUT/data/aoc"
for side in html jit; do [ ! -d "$(dirname "$DM_RESOURCE_ROMFS")/$side" ] || place "$(dirname "$DM_RESOURCE_ROMFS")/$side" "$OUT/data/$side"; done
mods=(); IFS=: read -r -a mods <<< "${DM_RESOURCE_MODS:-}"; i=0
for m in ${mods[@]+"${mods[@]}"}; do [ -z "$m" ] || { place "$m" "$OUT/data/mods/$(printf '%03d' "$i")"; i=$((i + 1)); }; done
t "done: $OUT (DmGame.framework $(du -sh "$OUT/DmGame.framework" | cut -f1), $(cd "$OUT" && ls -d shaders pipelines data 2> /dev/null | tr '\n' ' '))"
