# Crash Team Racing Nitro-Fueled (`0100F9F00C696000`)

Switch update 1.0.15 (`v983040`) uses Beenox's Alchemy engine, Havok, FMOD, Bink and NVN from Nintendo SDK 8.2.0. The [profile](game.tsv) loads `main`, the GLSLC compiler (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares zero system resource. The game requests a 3.14 GiB heap inside a 3.25 GiB heap region.
- The renderer uses zero-to-one depth. The profile supplies the same mode to pipeline prebuild.
- The eight add-on indexes in the tested NSP folder are license-only DLCs.

## Shaders

`archives/shaders_nx.pak` supplies 1,933 unique stages. The executable supplies 12 more, and the default title-screen capture supplies two. Together these sources cover all 104 keys submitted by the initial 30-second capture boot.

## Frame rate

Alchemy passes two refreshes per frame to `nvnWindowBuilderSetPresentInterval` at startup. `CClock::update` reads the system tick and advances the race clock by elapsed time. The [profile](game.tsv) uses the existing [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) at 60 FPS, with one refresh per frame. The Frame rate setting or `DM_FPS_TARGET=30` uses two. This requires no executable addresses or SDK patch.

The retail Switch build still requested two refreshes with the `Insight/Window/@swapInterval` registry override. The published Switch mod changes the SDK swap-interval clamp at `sdk+0x26e90`. [Switch mod by StevensND](https://github.com/StevensND/switch-port-mods/blob/main/Crash%20Team%20Racing%20Nitro-Fueled/%5B0100F9F00C696000%5D/60fps/1.0.15.pchtxt)

On the Apple M6 Mac mini at Crash Cove, a 10-second windowed sample with the kart parked on the starting line went from 30.0 on-screen FPS with the original profile to 60.0 with the rebuilt profile. Median and 95th-percentile display intervals fell from 33.33 to 16.67 ms, with zero dropped presents in either sample. The race clock advanced 10.99 seconds over 11.02 seconds of wall time at 60 FPS.

## Found on this game

- [LZMA-compressed shaders in Alchemy IGA archives](../../../docs/reference/shaders.md#lzma-compressed-shaders-in-alchemy-iga-archives).
- [A run-time compile that waits for a button press](../../../docs/reference/shaders.md#a-run-time-compile-that-waits-for-a-button-press) ([PR #1078](https://github.com/seedds/nxnative/pull/1078)).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints. The Mac keyboard uses J for A, K for B, and W/A/S/D for the left stick. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac verification

The development build compiled all 1,947 stages using Xcode 27.2 (27B52). On an Apple M6 Mac mini running macOS 27.2.1, the game cleared first-run setup and started a Single Race at Crash Cove with no missing-shader or pipeline errors. After the starting sequence, ten seconds parked at the line with the other karts racing averaged 30.0 on-screen FPS at 1280×720 in a 2560×1440 drawable. The median and 95th-percentile display intervals were 33.33 ms, with zero dropped presents. The game requested two display refreshes per frame. The first visit had pipeline compilation hitches during the intro and race setup.

The standalone base version, other tracks, online features and iOS remain unverified. Final Mac and iOS packages were skipped.
