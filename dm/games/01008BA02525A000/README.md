# Dispatch (`01008BA02525A000`)

The Switch update `v720896` displays version 1.0.19657. It uses Unreal Engine 4.27, FMOD, Nintendo SDK 20.5.15 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The existing Unreal matchers replace `FMallocBinned3` with the host allocator and size the engine's requested 62 GiB region to the space available. In the verified 4.375 GiB alias layout, the engine received 4.06 GiB of address space. The profile's 80 MiB system resource comes from the NPDM.
- The four LZ4 shader archives hold 5,567 entries. The full split produced 5,477 unique stages, and all were ready after the Mac shader build. The game sets NVN depth to near zero at startup, so the profile uses that convention for pipeline prebuild.

## Mac testing

The development build ran for about 3 minutes 40 seconds on an Apple M6 Mac with macOS 27.2.1 and Xcode 27.2 (27B52). The visible window used a 2560×1440 drawable and the Metal HUD. The title prompt averaged **58.0 FPS** over 8 seconds, the main menu **57.8 FPS** over 10 seconds, and the opening of Episode 1 **57.8 FPS** over 60 sampled seconds. These are frames presented on screen with the game's own pacing.

The run covered first-launch settings and playback into Episode 1. The host reported add-on index 3, saved progress, and recorded no red diagnostics or steady-state audio underruns. Later episodes, add-on gameplay, and the base game alone were outside the test. Final Mac and iOS packaging and iOS device testing were skipped.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the game's NSP folder and `--platform mac`. Add `DM_METAL_HUD=1` to the printed command to show the HUD. Press **A** at the title screen, choose **Play**, and confirm the first-launch settings with **Y**.

## Found on this game

- Resolved [undersized Oodle frame candidates abort the shader scanner's decoder](../../../docs/reference/shaders.md#undersized-oodle-frame-candidates-abort-the-shader-scanners-decoder). The corrected full scan read every input and produced the same shader tables and package bytes as the development run.
