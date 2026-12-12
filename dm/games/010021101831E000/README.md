# Return to Monkey Island (`010021101831E000`)

Switch update 1.1.1a (`v458752`) over the base NSP, with licence-only add-on content (`010021101831F001`, index 1). Terrible Toybox's engine (Vulkan 1.2, `application Weird, engine Zipline`) with FMOD Studio audio on Nintendo SDK 14.3.0. The [game profile](game.tsv) loads `main` and `sdk` and uses the shared Vulkan, audio, and AOC paths with no game-specific host changes or rewriter patches.

## Shaders and memory

RomFS ships 28 SPIR-V shader modules under `Resources/*.spv` beside 11 `.ggpack*` archives (`5.61 GB` total). `vk_shaders.py` translated all 28 modules into `vk_shaders.metallib`; the Mac runs built 12 pipelines with zero skipped draws.

The NPDM declares `0 MB` of system resource (`sys_resource 0x0`). At startup the game allocates a `3.14 GiB` heap inside the `3.25 GiB` heap region. Across a 105-second Mac run through the title screen, menus, and opening Prelude scene, resident footprint stayed steady at `0.75 GiB` on the title screen and `1.11 GiB` in the Prelude amusement park (`64.3 MB` and `89.6 MB` of Vulkan buffer memory).

## Mac verification and frame rate

Tested on an Apple M4 Pro MacBook Pro (`Mac16,7`, 48 GB RAM) running macOS 27.2.1 and Xcode 27.2, rendering at 1920 × 1080 into a 2560 × 1440 window with audio and the Metal performance HUD enabled (`DM_WINDOW=1 DM_WINDOW_TOP=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_SAVE_SYNC=0`).

From a fresh save, the Mac development host booted cleanly to the title screen, navigated **New Game** → **Casual mode**, played through the Prelude title card and opening dialogue gag, and rendered the Prelude amusement park scene with Boybrush, Chuckie, and the park background intact. Both the 120-second title run and the 105-second opening run logged zero `[RED]` lines, zero skipped Vulkan draws, and zero audio underruns across 20,000 device callbacks (`0.0 ms` zero-padded). The host reported DLC index 1 via `nn::aoc::ListAddOnContent`.

Displayed FPS measured from Metal `present` completion windows (frames shown on screen per second, default pacing):

| Scene | Frames shown | Sample | Displayed FPS | Vulkan draws / frame | Vulkan submits / frame |
|---|---:|---:|---:|---:|---:|
| Title screen | 600 | 10.050 s | 59.70 | 26 | 1 |
| Prelude amusement park | 900 | 15.000 s | 60.00 | 117–166 | 1 |

## Mac controls

Press `J` (A) at the title screen to open the main menu, then `J` (A) to choose **New Game** and **Casual mode** (or **Hard mode**). Move Boybrush with WASD or the left stick; press `J` (A) or `K` (B) to interact or skip dialogue lines.

## Open

- Later chapters, inventory/puzzle interactions, and save-file creation/reload remain untested.
- Standalone base version (`v0`), final Mac app and iOS IPA builds, and iOS device execution were not tested.
