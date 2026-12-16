#!/bin/bash
# Rebuild only the model-free runtime from a local FSR4Mac git checkout.
set -euo pipefail
repo=${1:?usage: build.sh /path/to/fsr4-native-macos}
revision=669969064ae077645799088449487193f3d76fa2
dest=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git -C "$repo" archive "$revision" Makefile src/runtime src/common/mfxswitch_home.h src/common/mfxswitch_resources.h hook/extra_presentation.h | tar -x -C "$tmp"
lib=lib/libMFXSwitchRuntime.a
ZERO_AR_DATE=1 make -C "$tmp" "build/MFXSwitchRuntime/$lib"
cd "$dest"
cp "$tmp/build/MFXSwitchRuntime/$lib" "$lib"
cp "$tmp/build/MFXSwitchRuntime/include/MFXSwitchRuntime.h" include/
shasum -a 256 "$lib" include/MFXSwitchRuntime.h
