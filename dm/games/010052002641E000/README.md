# Neon Abyss 2 (`010052002641E000`)

The [profile](game.tsv) registers Switch update `1.0.2` (`v131072`) over the base NSP (`v0`), with two licence-only DLC NSPs (`010052002641F001`–`002`). It runs Unity `6000.0.73f1` IL2CPP with FMOD, `NintendoSDK_movie`, Nintendo SDK `21.4.7`, and NVN.

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie` (1080p VP8 intro videos decoded via `libvpx`).
- **Virtual address memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1000000`)**: `main.npdm` declares `16 MiB` of system resource and Unity allocates through SDK address regions. Under the compact iOS-sized `4.38 GB` alias region (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`), allocations reached `+2.50 GB` (`1.76 GB` mapped out of the `3.21 GB` application pool), leaving `1.88 GB` of alias headroom. The rewriter automatically matches SDK 21's `AddressRegionManager` 62 MB node-area cut.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` (`DM_PSO_PREBUILD_DEPTH=zero` for offline pipeline bases).
- **60 fps target (`fps_target 60`)**: native Switch present interval is `2` (`30 fps`). The host's Unity internal-call matcher automatically locates `QualitySettings.vSyncCount` and switches it `2 → 1` for locked 60 fps at `1.0×` game speed (verified by both intro timing and identical 6.5 s walk distance from wake-up to the bar couch across 30 fps and 60 fps runs).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- `shader_split.py` found `5,863` stages (`2,871` vertex, `2,875` pixel, `116` compute, `1` geometry; `5,852` from Unity assets/bundles under `Data/` and `11` GLSLC outputs in `main`). All `5,863` translated and compiled cleanly for the Mac development host with shader chain `b28212b162f0` (`0` failures, `0` undecoded bindings).
- `pso_manifest.tsv.gz` holds `362` render pipeline entries from `1.0.2` inbox captures; prebuild compiled `2,855` shader-pair bases (`13` left to draws) and all `362` prewarm pipelines (`359` bases compiled) with `0` failures. All `75` pipelines exercised across the Mac runs were already covered (`0` new rows in `pso_user.tsv`).

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- **Run 1 (native 30 fps, fresh save, 12,000 frames)**: booted cleanly through both `1920 × 1080` VP8 intro movies (`25 fps` and `30 fps`), Terms of Service dialog, title screen (`NEW GAME`, `SAVE: 1`, `OPTIONS`), difficulty selection (`EASY` / `NORMAL` / `HARD`), neon city motorcycle intro cutscene, dark corridor wake-up, and walk to Dionysus's Blackdog Bar couch (`A SIT`). Saved `config.json`, `Settings`, `Slot_One`, and `Slot_One.owner` to transactional `MyNeon:` save data. `0` `[RED]` lines, `0` `UNIMPL` calls, `82,000` audio callbacks (`0` underruns, `0.0 ms` zero-padded), clean `SIGTERM` graceful exit (`rc=0`, `0.011 s`).
- **Run 2 (`DM_FPS_TARGET=60` + compact iOS alias `DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`, 31,500 frames)**: reloaded existing `MyNeon:/config.json` (skipping ToS), progressed through difficulty selection, intro cutscene, wake-up, 6.5 s walk to the bar couch, Dionysus's Styx Brew dialogue (`A DRINK`), drop into the first Abyss dungeon room (HUD, minimap, glowing emblem, circuit traces, floor reflections, Icarus tutorial dialogue), weapon aim/shoot, and jump. `0` `[RED]` lines, `0` `UNIMPL` calls, `106,000` audio callbacks (`0` underruns, `0.0 ms` zero-padded), clean `SIGTERM` graceful exit (`rc=0`, `0.011 s`).
- Resident memory stayed flat during 60 fps opening gameplay: `2,593 MB` resident (`407 MB` Metal allocated) at frame `21,300`, `2,592 MB` (`407 MB` GPU) at frame `24,300`, `2,613 MB` (`413 MB` GPU) at frame `27,300`, and `2,613 MB` (`414 MB` GPU) at frame `30,300`.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. From a fresh save, accept Terms of Service (`Right`, `A`), select **NEW GAME** (`A`), confirm difficulty (`A`), press `A` to wake up after the motorcycle intro, walk right to the Blackdog Bar couch (`A` to sit, advance dialogue with `A`, `A` to drink Styx Brew), and drop into the first Abyss room.

## Frame rate

The game runs at 30 fps natively on Switch (`present interval 2`) and at locked 60 fps with `fps_target 60` (`QualitySettings.vSyncCount` `2 → 1`). Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Mode / Scene | Frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Native 30 fps — Title screen | 900–1,200 (600 frames) | 30.0 | 33.33 / 33.40 | 1.25 / 1.26 |
| Native 30 fps — Bar corridor / couch | 10,500–11,400 (1,200 frames) | 30.0 | 33.32–33.33 / 33.69–33.72 | 0.60–0.68 / 0.71–0.82 |
| `fps_target 60` — Title screen | 1,200–2,100 (1,200 frames) | 59.4–60.0 | 16.64–16.65 / 17.26–17.52 | 1.06–1.09 / 1.44–1.54 |
| `fps_target 60` — Blackdog Bar | 19,800–24,300 (4,500 frames) | 59.6–60.0 | 16.66–16.67 / 16.73–16.80 | 0.82–0.85 / 0.85–1.68 |
| `fps_target 60` — Abyss dungeon Room 1 | 27,300–31,500 (4,200 frames) | 59.6–60.0 | 16.66–16.67 / 16.74–16.79 | 1.46–1.61 / 1.60–1.86 |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Deeper dungeon rooms, combat encounters, bosses, co-op/network flows, DLC entitlements, standalone base (`v0`), and iOS runtime remain unverified.
