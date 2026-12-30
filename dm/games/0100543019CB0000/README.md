# Chants Of Sennaar (`0100543019CB0000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`) over the base NSP (`v0`). It uses Unity 2021.3.16f1 IL2CPP, Wwise, `NintendoSDK_movie` (`subsdk0`), Nintendo SDK 14.3.1, and NVN 55.15, with no game-specific code patches (`sdk` and `subsdk0` are standard SDK 14.3.1 builds shared with other titles). Supported languages are `en-US`, `ja`, `fr`, `de`, `es-419`, `es`, `it`, `ru`, `ko`, `zh-Hant`, `zh-Hans`, and `pt-BR`.

## Memory layout

The NPDM declares 16 MiB of system resource (`sys_resource 0x1000000`), and Unity allocates through SDK address regions. On the Mac's 64 GiB alias space, `nn::mem::StandardAllocator::Initialize` (returning to `main+0x647e60`) reserved 3.14 GiB while mapping ~440 MiB at boot, pushing Unity's own regions to `alias +5.25 GiB` once the title screen loaded — past the 4.375 GiB compact iPhone alias layout.

The profile sets `stdalloc_cap 0x60000000` (1.5 GiB) while keeping the standard compact layout (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). In opening gameplay runs with `DM_ALIAS_SIZE=0x118000000 DM_STACK_SIZE=0x10000000`, `StandardAllocator` mapped ~350–400 MiB of its 1.5 GiB cap and total alias reach stayed at `alias +3.50 GiB` (256 MiB windows mapped up to `+0xf0000000`, ~3.79 GiB of 4.38 GiB, 2,226.6 MiB mapped overall).

## Graphics

The splitter found 3,726 shaders (1,815 vertex, 1,819 pixel, 91 compute, 1 geometry): 3,715 from Unity assets and bundles under `Data/` and 11 GLSLC outputs in `main`. All 3,726 translated and compiled cleanly on Mac (`chain 2f6d7c6c1d8e`, zero failures).

The game sets an upper-left window origin and calls `nvnDeviceSetDepthMode` with `near = 0` at startup (`depth_mode zero`). Pipeline prebuild built 1,800 bases from 1,812 shader pairs (12 left to draws, 0 failed), and the existing inbox prewarm manifest (`pso_manifest.tsv.gz`, 268 lines) built 264 render pipelines (238 bases) and 4 compute pipelines with 0 failures.

## Mac controls and testing

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On the default Mac key map, `J` is Switch A, `K` is Switch B, and `WASD` moves the left stick. From the title screen, press A, accept the EULA (`I AGREE`), select **PLAY**, pick an empty save slot, and confirm **NEW GAME** to enter the opening Abbey scene.

Verified on an Apple M6 Mac (16 GB, macOS 27.3.1, build 26C91, Xcode 27.3 / Metal 32023.928) in the Mac development host (2560×1440 window drawable, 1920×1080 swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, `DM_LANG=en-US`):

- Boots cleanly through the Focus Entertainment / Rundisc intro videos (`NintendoSDK_movie` 1920×1080 AVC), EULA, title screen, save slot menu, opening sarcophagus cutscene, and playable opening Abbey area (walking down the stairs onto the sunlit bridge) with zero `[RED]` or `UNIMPL` lines and zero missing shaders.
- **Audio:** Stereo `nn::audio` (48 kHz, 240 frames/callback) ran with 0 underruns and 0.0 ms zero-padded across all 16,000 callbacks in the compact-alias 60 fps run (in the initial cold 30 fps boot, 34 underruns / 167.7 ms occurred during the first 2,000 callbacks of intro movie startup, followed by 0 underruns across callbacks 4,000–70,000).
- **Memory & saves:** Resident memory stabilized at 2,593–2,628 MiB (464–503 MiB GPU allocated) in the opening area with no growth across settled 300-frame windows. Transactional saves under `MySave:` created `cos_settings.cos`, `journal_0.cos`, `places_0.cos`, and backups cleanly.

## Frame rate

After the intro videos, the title screen and gameplay run at 30 fps natively (`present interval 2`, `QualitySettings.vSyncCount = 2`). The [Unity locator](../../../dm/tools/unity_fps.py) finds both `Application.targetFrameRate` and `QualitySettings.vSyncCount` automatically with no build-specific addresses. With `fps_target 60`, the host sets `QualitySettings.vSyncCount` (level 1) from 2 to 1; opening cutscene and gameplay pacing stayed real-time at 60 fps (`DM_FPS_TARGET=0` restores native 30 fps).

Measured on an Apple M6 Mac (macOS 27.3.1, Xcode 27.3, 1920×1080 swapchain, audio and Metal HUD enabled):

| Scene / target | Measured FPS | Frame time p50 / p95 | GPU p50 |
|---|---:|---:|---:|
| Intro videos (native) | 59.8–60.0 | 16.66–16.67 / 16.75–16.81 ms | 0.23–0.39 ms |
| Title & menus (native 30 fps) | 30.0 | 33.33–33.34 / 33.80–34.07 ms | 4.70–5.15 ms |
| Opening Abbey scene (native 30 fps) | 29.9–30.0 | 33.33–33.35 / 33.79–34.05 ms | 5.08–5.75 ms |
| Title & menus (`fps_target 60`, compact alias) | 60.0 | 16.65–16.67 / 17.19–17.40 ms | 5.11–5.34 ms |
| Opening cutscene & Abbey scene (`fps_target 60`, compact alias) | 59.6–60.1 | 16.66–16.67 / 16.76–17.06 ms | 3.08–5.28 ms |

## Untested

Extended exploration, journal glyph translation puzzles, stealth/later tower floors, save reload from a checkpoint, standalone base NSP (`v0`), final Mac `.app` and iOS IPA builds, and iOS device testing remain untested.
