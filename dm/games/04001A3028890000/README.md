# Clive Barker's Hellraiser: Revival (`04001A3028890000`)

The [profile](game.tsv) registers Switch 2 base version `1.6` (`v0`, `37.25 GB` base + `4` licence-only DLCs `04001A3028891001`–`1004` in a single `.nup`). The game runs on Unreal Engine `5.6.1` (`SDK MW+EpicGames+UnrealEngine-5_6_1`, `FMallocBinned3`) with Wwise `v2024.1.15`, Bink 2, Oodle, `NintendoSDK_movie`, and DLSS on Nintendo SDK `22.2.4` (Ounce / Switch 2) and NVN2. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` (supplying DLSS from `subsdk1` via MetalFX temporal upscaling and libc from `subsdk2` on the host).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `subsdk0` is `NintendoSDK_movie`; the host supplies DLSS (`subsdk1`) via MetalFX and libc (`subsdk2`). |
| `mem_reserve 0x180000000`, `mem_alias 0x158000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x2000000` | The NPDM declares `32 MiB` of system resource on the Switch 2's `9 GiB` pool; Unreal maps its own `62 GiB` engine region and never sets a heap. Under the provisional `4.375 GiB` alias layout (`DM_ALIAS_SIZE=0x118000000`, clamping Unreal's engine region to `4.06 GiB`), loading the Prologue save aborted via `nn::diag` (`main+0x1430`) after exceeding `+4.06 GiB` (unclamped Mac runs reached `+4.25 GiB`, `2.75 GiB` mapped simultaneously). Sizing the alias region to `5.375 GiB` (`6.00 GiB` total reserve, `5.06 GiB` clamped engine region) loaded and ran the Prologue cleanly (`+4.00 GiB` high-water, `2.50 GiB` mapped at once). |
| `romfs_marker Hellraiser/Content/Paks/pakchunk0-Switch2.ucas` | Identifies the `1,131`-file (`37.14 GB`) UE5 IoStore RomFS (`5` `.pak` / `6` `.ucas` / `6` `.utoc`, `51` `.bk2` movies, `9` `.mp4` videos). |
| `zip_store .bk2:.mp4:.pak:.png:.ttf:.txt:.ucas:.utoc:.metallib` | Stores already-packed UE5 archives, videos, images, and Metal shader libraries without recompression. |
| `depth_mode zero`, `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | The game calls `nvnDeviceSetDepthMode` with `near = 0` at startup; shaders live in `6` Oodle-compressed IoStore shader code archives (`ShaderArchive-Global` and `ShaderArchive-Hellraiser_Chunk0`–`Chunk4`). |
| `fps_target 60` | The game caps itself at `30 fps` via `rhi.SyncInterval = 2`; the shared Unreal CVar matcher (`ue_cvar.py`: `t.MaxFPS` at `main+0xa1f95d0`, `rhi.SyncInterval` at `main+0xa0a8400`, `r.Streaming.PoolSize` at `main+0xa1f0bb0`) lowers `rhi.SyncInterval` to `1` on both the game and render threads for `60 fps`. |

No game-specific rewriter cuts or host workarounds are needed. The shared SDK function-matched node-area cut (`AddressRegionManager` `1 GB → 62 MB` at `sdk+0x16ba48`, `sdk+0x16bad4`), the shared Unreal engine-region matcher (`main+0x152b0` in `nninitStartup`'s `main+0x14e20`), `FMallocBinned3` host-malloc replacement (`main+0xbbbc0`, vtable `main+0x83daf68`, up to `1.75 GB` in use), and the shared Unreal CVar matcher all apply automatically.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M6 (`16 GB`, `macOS 27.3.1`, Xcode `27.3` / `metalfe-32023.928.1`, chain `25c2cb1d85c4`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`).
- Booted cleanly at `1920×1080` (`DLSS` network `1600×900` with dynamic input `736×414 → 1600×900` backed by MetalFX temporal upscaling on a dedicated queue; `near = 0` depth mode) from a fresh save through the Joy-Con 2 notices, autosave notice, Saber Interactive EULA, brightness calibration, title screen, main menu, **Normal** difficulty selection, real-time UE5 Prologue opening sequence, and live first-person Prologue gameplay (*Find Sunny*, holding the Lament Configuration box with walking and camera look), with `0` `[RED]` lines, `0` `UNIMPL` calls, and persisted saves (`EnhancedInputUserSettings`, `GameUserSettings.ini`, `PlaythroughData`, `LastSave`, `MAP_EP_0_Prologue`).
- Reloaded the Prologue checkpoint from **Continue Game** on a second run under `DM_ALIAS_SIZE=0x158000000` (`5.375 GiB` alias layout) and `DM_FPS_TARGET=60` with `0` `[RED]` lines and `0` `UNIMPL` calls.
- Audio (`audio #0` 8-channel `AudioRenderer` and `audio #1`/`#2` stereo `OutputStream` at 48 kHz, `240` frames) ran with `0` underruns (`0.0 ms` zero-padded, `4.0` blocks queued on average) across `164,000` callbacks in the native 30 fps run and `40,000` callbacks in the 60 fps run.
- Resident memory settled flat at `3,896–4,221 MB` (`1,995–2,203 MB` GPU allocated) on menus and `5,756–6,178 MB` (`2,866–3,080 MB` GPU allocated, `1.75 GB` Unreal host heap, `2.50–2.75 GB` guest alias mapped simultaneously) in the Prologue with no unbounded growth.

## Frame rate

The game natively paces at `30 fps` (`rhi.SyncInterval = 2`). With `fps_target 60`, the shared Unreal CVar matcher lowers `rhi.SyncInterval` to `1` and paces cleanly at `60 fps`. Measured across settled 300-frame windows on an Apple M6 (`16 GB`, `macOS 27.3.1`, `1920×1080` output, MetalFX temporal scaler at `1600×900`, `DM_WINDOW=1 DM_AUDIO=1`):

| Scene | Mode | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---|---:|---:|---:|---:|---:|
| Boot / notices / menus | Native `30 fps` (`F600–F1500`) | `29.9–30.0` | `33.34 / 33.87–33.95 ms` | `4.05–4.65 / 6.00–7.54 ms` | `9.65–10.19 / 12.02–12.56 ms` | `66–76%`, `0.19–0.25 W` |
| Prologue real-time opening | Native `30 fps` (`F16200–F18300`) | `29.8–30.0` | `33.33–33.35 / 33.73–34.00 ms` | `4.99–5.48 / 8.34–10.26 ms` | `8.18–9.39 / 12.40–13.48 ms` | `83–89%`, `1.02–1.13 W` |
| Prologue live first-person gameplay | Native `30 fps` (`F23100–F24600`) | `29.9–30.0` | `33.34–33.35 / 34.20–34.57 ms` | `5.42–6.17 / 7.34–8.93 ms` | `9.22–10.16 / 12.43–13.96 ms` | `86–93%`, `0.71–1.12 W` |
| Title screen / menus | `fps_target 60` (`DM_ALIAS_SIZE=0x158000000`, `F3600–F5400`) | `60.0` | `16.65–16.67 / 17.14–17.36 ms` | `2.07–2.62 / 3.16–3.28 ms` | `9.07–10.07 / 12.02–12.33 ms` | `87–97%`, `0.59–0.70 W` |
| Prologue real-time opening | `fps_target 60` (`DM_ALIAS_SIZE=0x158000000`, `F10200–F11700`, baseline) | `59.6–60.0` | `16.66–16.67 / 16.79–16.84 ms` | `2.89–3.02 / 3.73–4.03 ms` | `10.02–10.63 / 11.78–12.08 ms` | `106–110%`, `2.90–3.08 W` |
| Prologue real-time opening | `fps_target 60` (`DM_ALIAS_SIZE=0x158000000`, `F14100–F15300`, post-coalescing) | `58.6–60.0` | `16.66–16.67 / 16.84–16.95 ms` | `2.85–3.00 / 3.73–3.94 ms` | `7.08–7.18 / 8.14–8.40 ms` | `102–105%`, `2.03–2.27 W` |

## Found on this game

- [Submission coalescing across compute encoders and GPU syncs, storage-image fast paths, and format-view usage latching](../../../docs/reference/rendering.md#submission-coalescing-across-compute-encoders-and-gpu-syncs-storage-image-fast-paths-and-format-view-usage-latching): cut settled 60 fps Prologue GPU p50/p95 from `10.02–10.52 / 11.78–12.04 ms` to `7.08–7.18 / 8.14–8.40 ms` (`−31%` / `−30%`), command buffers from `160–162` to `91–97 / frame` (`−43%`), replay instructions from `31.1–31.9 M` to `25.3–25.8 M / frame` (`−22%` per draw), CPU cycles from `12.7–13.2 M` to `10.5–11.2 M / frame` (`−19%`), CPU energy from `2.90–3.08 W` to `2.03–2.27 W` (`−30%`), and steady-state `tex_upgrade_pfv` upgrades from `16–19` to `0` per 300 frames.

## Shaders and pipeline prewarm

- Unreal shader decode extracted `229,347` raw shader entries across the `6` IoStore archives (`ShaderArchive-Global` `7,276`, `Chunk0` `101,198`, `Chunk1` `43,029`, `Chunk2` `39,256`, `Chunk3` `16,789`, `Chunk4` `21,799`), which deduplicated in `shader_split.py` to `46,132` unique NVN2 shaders (`39,146` game, `6,986` global: `8,935` vertex, `22,231` pixel, `12,164` compute, `2,791` mesh, `11` geometry).
- All `46,132` of `46,132` shaders translated and compiled cleanly for the Mac on chain `25c2cb1d85c4` with `0` failures (`26:27` cold build on an Apple M6).
- Pipeline prebuild processed the initial `651`-row inbox seed list in `10.1 s` (`306` render pipelines / `301` bases, `338` compute pipelines, `0` failed).
- The [prewarm seed](pso_manifest.tsv.gz) holds `652` unique rows (`314` render, `338` compute) from `1.6`, merging the Mac playtest recordings into the inbox seed.

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, press `A` on both Joy-Con 2 notices, scroll the EULA to the bottom with the Right Stick (`RDown`) and press `A` to accept, press `A` on brightness calibration, press `A` at the title screen, select **Start Game** (or **Continue Game** on subsequent runs) and **Normal** difficulty, and hold `A` during the opening sequence if you want to skip ahead into live first-person Prologue gameplay.

## Open

- Extended gameplay past the opening Prologue (*Find Sunny*), combat and later chapters, `60 fps` verification inside live first-person combat, final Mac `.app` and iOS `.ipa` builds, and iOS device validation (including `5.375 GiB` unentitled / `16 GiB` entitled alias headroom and memory limits in later chapters) remain untested.
