# Neon Abyss (`0100BAB01113A000`)

The [profile](game.tsv) registers Switch update `1.0.7` (`v458752`) over the base NSP (`v0`), with three licence-only DLC NSPs (`0100BAB01113B001`–`003`). It runs Unity `2018.4.31f1` IL2CPP with FMOD, `NintendoSDK_movie`, Nintendo SDK `10.4.1`, and NVN (`53.313`).

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie` (H.264 + AAC intro videos).
- **Virtual address memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1000000`)**: `main.npdm` declares `16 MiB` of system resource and Unity reserves a single `3.14 GiB` `nn::mem::StandardAllocator` region at alias `+0.06 GiB` (reaching `+3.21 GiB`, peak `2.50 GiB` committed in gameplay), leaving over `1.1 GiB` of headroom inside the `4.375 GiB` compact alias region. The rewriter automatically matches the SDK's existing alias-region cuts (`AddressRegionManager` 62 MiB node area and `AllocateAddressRegion` 2 MiB alignment / lowest-hole search).
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` (`DM_PSO_PREBUILD_DEPTH=zero` for offline pipeline bases).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- `shader_split.py` found `4,538` stages (`2,250` vertex, `2,238` pixel, `50` compute; `4,533` from Unity assets/bundles under `Data/` and `5` GLSLC outputs in `main`). All `4,538` translated and compiled for the Mac development host with shader chain `b40428f3ee80` (`0` failures).
- `pso_manifest.tsv.gz` holds `74` render pipeline entries (`71` prior inbox captures from `1.0.7`/`1.0.6` plus `3` newly captured during Mac opening gameplay); prebuild compiled all prewarm bases cleanly with `0` failures.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- Booted cleanly from a fresh save through both `1920 × 1080` intro movies (`NintendoSDK_movie` AVC + 48 kHz AAC via VideoToolbox and AudioRenderer), controller applet, title screen, difficulty select (`EASY` / `NORMAL` / `HARD`), intro couch scene (`DRINK`), Abyss drop transition, starting dungeon room (statues, water reflections, HUD, minimap), and into the second room (movement, shooting, muzzle flash, torches, `ZL` jump prompt).
- Visuals, bloom/glow, reflections, HUD, and button prompts rendered cleanly with **0 `[RED]` lines** and **0 `UNIMPL` calls** across `17,700` frames.
- Audio ran cleanly on both AudioRenderer (intro movies: `2,000` callbacks, `0` underruns) and FMOD 48 kHz stereo AudioOut (`audio #2`: `56,000` callbacks, `0` underruns, `0.0 ms` zero-padded).
- Transactional save data (`MyNeon:`) mounted and committed atomically (`24` commits, `24` save writes: `One`, `Two`, `Three`, `Settings`, `ReWiredInputData`).
- Resident memory remained flat across gameplay: `3,246 MB` resident (`794 MB` Metal allocated) at frame `6,000`, `3,211 MB` (`796 MB` GPU) at frame `9,000`, `3,221 MB` (`837 MB` GPU) at frame `12,000`, and `3,226 MB` (`841 MB` GPU) at frame `15,000`.
- Also verified a 20 s boot and save reload under the compact iOS-sized alias layout (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`): reached `+3.21 GiB` inside the `4.38 GiB` alias region with `0` `[RED]` lines and `0` allocation errors.
- Clean `SIGTERM` graceful exit (`rc=0`, `0.131 s`).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. From a fresh save on the title screen, press `A` (`J` on keyboard) on **NEW GAME**, pick a difficulty with the left stick and `A`, advance the couch dialogue with `A`, press `A` to **DRINK**, then move right into the first Abyss rooms (left stick / arrows to move, right stick to shoot, `ZL` to jump).

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Scene | Frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Title screen | 1,200–3,000 (1,800 frames) | 59.6–60.0 | 16.66–16.67 / 16.73–16.78 | 0.52–0.55 / 0.61–0.78 |
| Abyss dungeon Room 1 | 14,700–15,600 (900 frames) | 60.0 | 16.67 / 16.84–16.97 | 1.23–1.27 / 1.64–1.67 |
| Abyss dungeon Room 2 | 16,200–17,700 (1,500 frames) | 60.0 | 16.66–16.67 / 16.75–16.96 | 0.76–1.00 / 0.98–1.30 |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Deeper dungeon floors, bosses, DLC characters/unlocks, standalone base (`v0`), and iOS runtime remain unverified.
