# Richman 4 Fun (`010068B0185E8000`)

The [profile](game.tsv) registers update `v786432` (display version `1.8`, `1.68 GB` base NSP plus `0.58 GB` update NSP and `16` licence-only DLC NSPs `010068B0185E9001`–`010068B0185E9010`). The game runs on Unity `2021.3.11f1` IL2CPP with FMOD on Nintendo SDK `14.3.0` and NVN (device API `55.15`).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`25.8 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk`). |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch's `3.21 GiB` application pool; Unity maps its own alias regions and never sets a heap. The address-region check reached alias `+3.62 GB` and opening play reached `+3.50 GB` (`0.50 GB` mapped at once), within the `4.375 GiB` alias region. |
| `romfs_marker Data/resources.assets` | Identifies the `19`-file (`3.16 GB`) Unity RomFS. |
| `zip_store .assets:.dat:.resource:.ress:.metallib` | Stores already-packed Unity assets, FMOD banks, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live in `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` before its first frame. |

No game-specific rewriter cuts or host workarounds are needed.

## Found on this game

- Stripped Unity `2021.3.11f1` / `2021.3.9f1` `Shader` objects (`Shader` version 2, hash `e47d12aaab7beae7d1f2f7c9fa1fba32`, before `stageCounts` was added in 2021.3 v3) needed `SHADER_2021_3_V2` in `unityfs.py`: [Unity Shader layouts written out for players without bundles](../../../docs/reference/shaders.md#unity-shader-layouts-written-out-for-players-without-bundles).

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, `DM_LANG=en-US`, fresh save).
- Booted cleanly at `1920×1080` (`upper-left` window origin, `near = 0` depth mode) through the title screen, main menu (`New Game`), **Stage Settings** (`31` maps available, switching from **The island** `1 / 31` to **Star** `2 / 31`), **Character Settings** (**John Joe**), and active board gameplay on the **Star** map (dice roll, landing on **Aries**, land purchase confirmation for `$4,000`, and AI opponent **Lin Yue Ru**'s 3D dice roll) across `14,400` frames with `0` `[RED]` lines, `0` pipeline draw waits, and `1` atomic `MySave:` commit (`238 us` clone + swap).
- All `16` DLC licences (`010068B0185E9001`–`010068B0185E9010`) were detected and reported (`aoc: reporting 16 add-on contents {1..16}`), unlocking the DLC maps and content.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut`, `240` frames) had `0` underruns (`0.0 ms` zero-padded) across all `48,000` device callbacks.
- Resident memory settled flat at `626 MiB` on the title screen, `634–657 MiB` in menus, and `759–809 MiB` on the **Star** board (`0.50 GB` guest mapped, alias region peak `+3.50 GB`) with no growth.

## Frame rate

The game sets present interval `1` and paces natively at `60.0 fps` on the host display link (`1920×1080`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M6, `macOS 27.3`):

| Scene | Resolution | Steady-state FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Title screen | `1920×1080` | `60.0` | `16.66–16.67 / 16.73–17.06 ms` | `0.47–0.49 / 0.55–0.67 ms` |
| Main menu / Stage & Character settings | `1920×1080` | `60.0` | `16.66–16.67 / 16.69–16.76 ms` | `0.27–0.52 / 0.28–0.64 ms` |
| Active board gameplay (**Star** map) | `1920×1080` | `60.0` | `16.66–16.67 / 16.71–16.78 ms` | `0.38–0.45 / 0.42–0.55 ms` |

## Shaders and pipeline prewarm

- `shader_split.py` extracted `543` shaders (`241` vertex, `245` pixel, `56` compute, `1` geometry; `532` from `/Data/` and `11` built-in from `main`). All `543` translated and compiled cleanly (`0` failures) in `0:07` on an M6.
- `238` shader variation pairs (`+ 3` single-stage cover pairs): `226` pipeline bases prebuilt in `1.5 s` (`0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `5` render pipeline rows, which covered every pipeline drawn during the opening Mac session (`0` new rows logged to `pso_user.tsv`).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" -k <prod.keys> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` at the title screen, `A` on **New Game**, `X` / `Y` to cycle maps on **Stage Settings** and `A` for **Next**, `A` on **Character Settings** to enter the board, `L` or `R` to roll the dice, and `A` / `B` to confirm or cancel land purchases.

## Open

- Extended multi-turn board gameplay, mini-games, cards/stock UI, save reload, other languages (`ja`, `zh-Hant`), final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
