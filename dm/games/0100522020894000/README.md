# ISLANDERS: New Shores (`0100522020894000`)

The [profile](game.tsv) registers Switch update 1.0.7 (`v458752`). It uses Unity 2022.3.51f1 IL2CPP, FMOD, Nintendo SDK 18.3.7 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory layout

The first Mac probe with a 4.375 GiB alias region crashed at `main+0x819e5c`. The call at `main+0x819e4c` returned zero. Unity then wrote 32 bytes at the end of what it assumed was a 4 MiB allocation, faulting at `0x3fffe0`.

The profile limits the SDK's StandardAllocator reservation to 1 GiB of its requested 3.14 GiB. This leaves room for Unity's own regions and preserves the application pool the game reads. With that cap the original layout booted, but reservations came within 1 MiB of the limit. The Mac's wider address space showed reservations reaching +4.65 GiB in the first 15 seconds. The profile gives them 5 GiB in a 5.625 GiB block, keeping the 256 MiB stack region and 128 MiB heap.

## Graphics

The Unity reader found 13,103 shaders in `Data/` and the scanner found 11 in `main`. The game sets near depth to zero at startup, so the profile selects the same mode for pipeline prebuild.

## Mac controls and testing

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save, use the left stick to pan, the right stick to rotate and ZR to zoom in. Press A (`J` on the keyboard) to open **Add Building Pack** and again to choose the **Brewing Pack**.

The Mac development host reached the first island, completed the camera tutorial and showed the brewery and two fields in the inventory. With `DM_ALIAS_SIZE=0x140000000 DM_STACK_SIZE=0x10000000` the guest layout matched the profile. Regions reached +4.68 GiB. The run exited cleanly with no `[RED]` lines or audio underruns in 20,000 logged callbacks.

On an Apple M4 Pro (macOS 27.2.1, Xcode 27.2), the opening tutorial averaged **29.8 displayed FPS** over 50 seconds (1,490 presentation intervals, 33.33 ms at the 95th percentile). The game selected a two-refresh interval at 60 Hz. The drawable was 2560 × 1440 with audio and the Metal HUD enabled.

Building placement, later islands, save reload, DLC behavior, the base game and iOS remain untested. The final Mac app and IPA builds were skipped.
