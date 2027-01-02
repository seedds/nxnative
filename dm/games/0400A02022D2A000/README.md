# Two Point Museum (`0400A02022D2A000`)

The [profile](game.tsv) registers build `v0` (display version `12.0.242469`, title-screen build `12.0.242469+2026-09-25.0129`, `4.36 GB` NUP holding `9,302` RomFS files / `4.25 GB`). The game runs on Unity `6000.0.63f1` IL2CPP with FMOD on Nintendo SDK `20.5.21` (Ounce / Switch 2) and NVN2 (device API `231.30`). Its `sdk` build (`17352c51577c1179f59981b7824a027b`) is shared with [Back to the Dawn](../040055202608A000/README.md).

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` (`177.5 MB` text) imports only from `sdk` and the host; no `subsdk*` modules ship. |
| `mem_reserve 0x228000000`, `mem_alias 0x200000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; Unity maps its own alias regions and never sets a heap. Opening gameplay in Memento Mile reached alias `+5.77 GiB` (`3.54 GiB` mapped at once), so the alias region is sized to `8 GiB` (`0x200000000`) for headroom. |
| `romfs_marker Data/StreamingAssets/aa/Switch2/audio-music_assets_all.bundle` | Identifies the Unity Addressables RomFS (`9,302` files, `4.25 GB`). |
| `zip_store .bundle:.dat:.unity3d:.webm:.metallib` | Stores already-packed Unity bundles, VP8 `.webm` movies, data files, and Metal shader libraries without recompression. |
| `shader_groups /Data/=data`, `depth_mode zero` | Unity shaders live under `/Data/` (plus `11` built-in GLSLC outputs in `main`), and Unity calls `nvnDeviceSetDepthMode` with `near = 0` during startup. |
| `fps_target 60` | Stock pacing sets `Application.targetFrameRate = 30`, `QualitySettings.vSyncCount = 2`, and NVN present interval `2` on the main menu and in museums. The shared structural Unity limiter (`dm/tools/unity_fps.py`, `hle_fpslock.c`) raises `targetFrameRate` (`30 → 60`) and `vSyncCount` (`2 → 1`) and paces presentation at `60 fps`; `DM_FPS_TARGET=30` restores `30 fps`. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M4 Pro (`48 GB`, `macOS 27.3.1`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, `DM_LANG=en-GB`). The game ships British English (`en-GB`) rather than `en-US` (plus `ja`, `fr`, `de`, `es-419`, `es`, `it`, `ru`, `ko`, `zh-Hant`, `zh-Hans`, `pt-BR`).
- Booted cleanly at `1920×1080` crop on a `3840×2160` swapchain (`upper-left` window origin, `near = 0` depth mode) through the 30 fps `1920×1080` VP8 intro movies (`libvpx` via `nn::codec`), 3D animated main menu (`12.0.242469+2026-09-25.0129`), **New Game** into **Memento Mile - Content Curator**, advisor dialogue, and live 3D museum camera controls (`Pan camera` verified with left stick), followed by `39` atomic save commits and a clean reload via **Continue** → **Two Point County** map → **Memento Mile**.
- Zero `[RED]` lines across all runs (`7,200+` frames in stock pacing, `11,400+` frames at `60 fps` with `DM_PRESENT_INTERVAL=display DM_FPS_TARGET=60`, and `3,300+` frames verifying `DM_FPS_TARGET=60` alone via Unity's structural limiter).
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, FMOD mixer) had `0` underruns (`0.0 ms` zero-padded) across `40,000` callbacks in the stock run and `32,000` callbacks in the `60 fps` reload run.
- Resident memory settled flat in live Memento Mile at `5,007–5,022 MiB` in stock pacing (`950 MiB` Metal GPU allocated, `3.54 GiB` guest mapped, alias region peak `+5.56 GiB`) and `4,641 MiB` on reload (`947 MiB` Metal GPU allocated, alias region peak `+5.77 GiB`) with no growth.

## Frame rate

Measured at `1920×1080` crop on an Apple M4 Pro (`48 GB`, `macOS 27.3.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`):

| Scene | Mode | Average FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|
| Main menu (3D animated) | Stock (`30 fps`) | `30.0` | `33.32 / 34.18 ms` | `3.37 / 5.95 ms` |
| Memento Mile (live museum) | Stock (`30 fps`) | `30.0` | `33.28–33.34 / 33.81–35.85 ms` | `9.08–10.92 / 13.24–15.37 ms` |
| Main menu (3D animated) | `60 fps` (`fps_target 60`) | `60.0` | `16.64–16.69 / 17.87–18.19 ms` | `1.07–4.33 / 1.35–5.98 ms` |
| Two Point County map | `60 fps` (`fps_target 60`) | `60.0` | `16.65–16.67 / 17.71–17.88 ms` | `6.43–7.00 / 7.72–8.37 ms` |
| Memento Mile (live museum) | `60 fps` (`fps_target 60`) | `60.0` | `16.63–16.64 / 17.23–17.27 ms` | `9.97–10.55 / 12.07–12.20 ms` |

`DM_FPS_TARGET=60` alone (without `DM_PRESENT_INTERVAL=display`) was verified on the main menu: the host patched `Application.targetFrameRate` (`30 → 60`) and `QualitySettings.vSyncCount` (`2 → 1`), holding `60.0 fps` across frames `1,800–3,300` (`p50 16.64–16.67 ms`, `p95 17.87–18.19 ms`).

## Shaders and pipeline prewarm

- `shader_split.py` extracted `41,839` shaders (`19,772` vertex, `21,443` pixel, `485` compute, `68` hull, `68` domain, `3` geometry; `41,828` from `/Data/` and `11` built-in from `main`). All `41,839` translated and compiled cleanly (`0` failures, `0` unresolved binding slots) in `8:11` on an M4 Pro (`33,283` Metal libraries reused, `8,682` compiled).
- `21,557` shader variation pairs (`21,544` pipeline bases prebuilt in `168.6 s`, `13` left to draws, `0` failures).
- The [prewarm seed](pso_manifest.tsv.gz) holds `430` pipeline rows (`405` render, `25` compute) captured across the intro, main menu, county map, and Memento Mile opening.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` on **New Game** (or **Continue** → `A` on the county map) to load **Memento Mile**, press `X` through the Content Curator dialogue, and use the left stick to pan the camera.

## Found on this game

- [Mid-pass full depth-stencil clears ending unused-load scans, deferred uniform conflict caching, and buffer-texture fast skip](../../../docs/reference/rendering.md#mid-pass-full-depth-stencil-clears-ending-unused-load-scans-deferred-uniform-conflict-caching-and-buffer-texture-fast-skip) — cut Memento Mile `60 fps` attachment DRAM loads `66.2 → 56.4 MB/frame` (`−14.8%`) and submit-thread replay work `25.58 → 22.65–22.71 M` insns/frame (`1.762 → 1.604–1.615 ms` CPU).
- [Recycled pool for retired standalone packaged `MTLTexture` allocations](../../../docs/reference/nvn-objects.md#recycled-pool-for-retired-standalone-packaged-mtltexture-allocations) — cut steady-state residency-set commits per 300 frames from `600 / 9.9–10.0 ms` to `0–2 / 0.0–0.1 ms`.

## Open

- Extended museum gameplay (building rooms, hiring staff, running expeditions, crowded museums, sandbox mode), final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
- In `rewrite_main.log`, `unity_bucket.py` logs `[RED] main: ALLOC_BUCKET at 0x12ec914: the name is not loaded into x1: its whole reservation stays`; harmless on Mac (`3.54 GiB` mapped, `+5.77 GiB` alias peak), though iOS memory headroom in larger museums remains untested.
