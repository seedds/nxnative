# Crash Team Racing Nitro-Fueled (`0100F9F00C696000`)

Switch update 1.0.15 (`v983040`) uses Beenox's Alchemy engine, Havok, FMOD, Bink and NVN from Nintendo SDK 8.2.0. The [profile](game.tsv) loads `main`, the GLSLC compiler (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares zero system resource. The game requests a 3.14 GiB heap inside a 3.25 GiB heap region.
- The renderer uses zero-to-one depth. The profile supplies the same mode to pipeline prebuild.
- The eight add-on indexes in the tested NSP folder are license-only DLCs.

## Shaders

`archives/shaders_nx.pak` supplies 1,933 unique stages. The executable supplies 12 more, and the default title-screen capture supplies two. Together these sources cover all 104 keys submitted by the initial 30-second capture boot.

## Found on this game

- [LZMA-compressed shaders in Alchemy IGA archives](../../../docs/reference/shaders.md#lzma-compressed-shaders-in-alchemy-iga-archives).
- [A run-time compile that waits for a button press](../../../docs/reference/shaders.md#a-run-time-compile-that-waits-for-a-button-press) ([PR #1078](https://github.com/seedds/nxnative/pull/1078)).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints. The Mac keyboard uses J for A, K for B, and W/A/S/D for the left stick. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac verification

The development build compiled all 1,947 stages using Xcode 27.2 (27B52). On an Apple M6 Mac mini running macOS 27.2.1, the game cleared first-run setup and started a Single Race at Crash Cove with no missing-shader or pipeline errors. After the starting sequence, ten seconds parked at the line with the other karts racing averaged 30.0 on-screen FPS at 1280×720 in a 2560×1440 drawable. The median and 95th-percentile display intervals were 33.33 ms, with zero dropped presents. The game requested two display refreshes per frame. The first visit had pipeline compilation hitches during the intro and race setup.

The standalone base version, other tracks, online features and iOS remain unverified. Final Mac and iOS packages were skipped.
