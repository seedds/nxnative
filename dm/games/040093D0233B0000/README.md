# FINAL FANTASY VII REMAKE INTERGRADE (`040093D0233B0000`)

Nintendo Switch 2 release (display version `1.0.1`, single-package NUP `v131072`, unpacked as base `v0`). Square Enix's custom Unreal Engine 4.18.3 (`UnrealEngine-4_18_3`, with backported IoStore `.utoc`/`.ucas`, Oodle compression, NVN2 API 231.30, and DLSS), Nintendo SDK 20.5.15 (`nnSdk-Generic_20_5_15-Release`, `spec: Ounce`), Bink 2 and WebM movies, and `NintendoSDK_movie` (`subsdk0`). `subsdk1` (`dlss.nss`), `subsdk2` (`cuda.nss`), and `subsdk3` (`drvcuda` / GLSLC) are unused and not loaded.

**Mac opening and Mako Reactor 1 verified.** Tested on an Apple M4 Pro (48 GB, macOS 27.2.1) with the development host and the full 11,659-shader Mac library (`DM_AUDIO=1`, 1920×1080): title screen, 3D Buster Sword main menu, New Game setup (Camera Controls, Difficulty, New Game Settings), Bink 2 opening movie (skipped cleanly via `Plus` → Skip), and playable real-time 3D Mako Reactor 1 train station (Cloud, Barret, movement, camera rotation, battle tutorial popup, first Security Officer combat encounter, transactional save commit, 0 `[RED]` lines, 0 audio underruns across 30,000 callbacks). No final Mac `.app` or iOS `.ipa` has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | Loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` (`nnSdk`); `subsdk1` (`dlss.nss`), `subsdk2` (`cuda.nss`), and `subsdk3` (`drvcuda`) are unused |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000` | `game.tsv` | 5 GiB block with 4.375 GiB alias region; `ue_region.py` caps Unreal's 62 GiB engine region (`main+0x2b2b2a0`) via `Switch2VirtualAddressSpaceSize` and `ue_malloc.py` replaces `FMallocBinned3` (`main+0x2b2b718`, vtable `main+0x49a6f98`, 19-slot layout including `OnMallocInitialized`) |
| `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x5000000` | `game.tsv` | Switch 2's 9 GiB pool (`spec: Ounce`) and 80 MiB NPDM system resource |
| `depth_mode zero`, `fps_target 60` | `game.tsv` | Near-zero depth (`main0_z`) and 60 fps via shared Unreal `t.MaxFPS` (`main+0x687c970`) and `rhi.SyncInterval` (`main+0x67738b8`); MetalFX temporal scaler stands in for DLSS |
| `pad_layout full` | `game.tsv` | Full dual-stick controller for movement, camera, and combat |

## Files

- One NUP container of 90.13 GB (`RomFS.img` 90.02 GB, 570 files: 83 `.ucas`/`.utoc` IoStore containers, 1 `.pak`, 390 `.bk2`, 8 `.webm`).

## Shaders

- `shader_split.py` extracts **11,659** unique shaders (2,881 vertex, 8,598 pixel, 160 compute, 20 geometry; 748 global from `pakchunk0-Switch2.pak#Engine/GlobalShaderCache-SF_GLSL_SWITCH2.bin`, 557 engine, 10,354 game from `.utoc`/`.ucas` containers) using the game's Oodle decoder, with 0 unreadable files.
- Full Mac shader library built cleanly on chain `cd6496f96484`: 11,659 / 11,659 ok, 0 compile failures, 0 translator losses, stamped `c1_full.tsv` and `cb_extent.tsv` generated.

## Frame rate

The game ships capped at 30 fps using a 120 Hz extended swap interval base (`rhi.SyncInterval = 4`, calling `nvnWindowSetPresentInterval(4)` and `nn::vi::SetLayerExtendedSwapInterval(layer, 4, 120)` at `main+0x64d4e0`). Converting `>60 Hz` extended swap intervals to 60 Hz vsyncs in the host makes stock mode run at its native 30.0 fps rather than 15.0 fps. With `fps_target 60`, the shared Unreal console-variable hooks (`ue_cvar.py`) change `rhi.SyncInterval` from 4 to 1 and target 60 fps.

Measured on an Apple M4 Pro (48 GB, macOS 27.3) at 1920×1080 in playable Mako Reactor 1 (standing still with Cloud and Barret, full 11,659-shader library, `DM_AUDIO=1` for capped runs; uncapped with `DM_PRESENT_LINK=0 DM_PRESENT_HZ=240 DM_PRESENT_SCREEN=0 DM_AUDIO=0`):

| Target | Settled fps (300-frame samples) | Frame time p50 / p95 / max | NVN submit+present p50 | GPU p50 / p95 | CPU (100% = 1 core) / energy | Resident / GPU allocated |
|---|---|---|---|---|---|---|
| Stock (`DM_FPS_TARGET=0`, prior macOS 27.2.1 baseline) | 30.0 fps | 33.31–33.35 / 35.02–35.07 / 35.32–35.75 ms | 3.09–3.11 ms | 12.56–12.62 / 12.84–12.87 ms | 57–59% / 0.89–0.92 W | 5,911–5,913 MB / 4,717 MB |
| `fps_target 60` (`DM_FPS_TARGET=60`, `main` before fixes) | 60.0 fps (initial, frames 2700–3900); 53.3–58.5 fps sustained (frames 5100–6000) | 16.68–16.69 / 18.36–18.60 / 19.06–19.45 ms (at 60 fps); 18.10–18.61 / 21.34–23.03 ms (sustained) | 3.01–3.38 ms | 14.39–14.46 / 15.85–16.08 ms (at 60 fps); 17.90–18.52 / 20.38–22.58 ms (sustained) | 111–115% / 2.86–2.97 W (at 60 fps); 173–175% / 5.63–5.67 W (sustained) | 5,986–6,180 MB / 4,767–4,781 MB |
| `fps_target 60` (`DM_FPS_TARGET=60`, current) | 60.0 fps sustained (frames 2700–6000; 0–1 dropped per 300) | 16.66–16.69 / 18.42–18.64 / 18.81–19.17 ms | 3.34–3.42 ms | 11.87–12.04 / 13.25–14.00 ms | 105–106% / 2.74–2.80 W | 5,421–5,794 MB / 2,554 MB |
| Uncapped (`main` before fixes, frames 5400–6000) | 76.7–77.9 fps | 12.91–13.11 / 14.80–15.25 / 16.45–16.66 ms | 3.07–3.12 ms | 12.30–13.00 / 14.27–14.64 ms | 183–184% / 6.02–6.10 W | — |
| Uncapped (current, frames 5400–6000) | 81.4–82.3 fps | 12.04–12.16 / 14.04–14.22 / 15.52–17.58 ms | 3.32–3.33 ms | 11.66–11.89 / 13.53–13.76 ms | 140–141% / 3.71–3.86 W | — |

## Memory

- `nninitStartup` (`main+0x2b2ae00`) reserves a 62 GiB engine region (`main+0x2b2b2a4`); `ue_region.py` caps it for 5 GiB blocks and `ue_malloc.py` runs `FMallocBinned3` on the host malloc zone.
- Title screen uses ~2.66 GB resident (~2.50 GB GPU allocated, flat across 1,500+ frames). Playable Mako Reactor 1 uses ~5.91–6.18 GB resident (~4.72–4.78 GB GPU allocated; alias region mapped up to +3.51 GB, 2.50 GB committed).

## Driving it on the Mac

From launch: press `A` on the title screen, `A` for New Game, `A` for Default camera controls, `A` for Normal difficulty, `A` for New Game settings, then `Plus`, `Down`, `A` to skip the opening movie and enter Mako Reactor 1.

## Found on this game

- [Unreal's engine address region and its options](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options): `ue_region.py` now recognizes Switch 2 `Switch2VirtualAddressSpaceSize` in addition to `SwitchVirtualAddressSpaceSize` and `SageVirtualAddressSpaceSize`.
- [Unreal's FMallocBinned3 replaced by the host allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator): `hle_uemalloc.c`'s slot-17 (`UE4_24`) layout now copies 19 slots so slot 18 (`OnMallocInitialized`) is preserved instead of jumping to null during static init.
- [Extended swap interval with a 120 Hz base clock](../../../docs/reference/frame-rate.md#extended-swap-interval-with-a-120-hz-base-clock): `nn::vi::SetLayerExtendedSwapInterval(layer, 4, 120)` now converts `>60 Hz` base clocks to 60 Hz vsyncs (`ceil(a * 60 / b)`) even when VRR is off, fixing stock 15 fps pacing to 30.0 fps.
- [Timed poll loops holding live clock ticks in callee-saved registers](../../../docs/reference/threads.md#timed-poll-loops-holding-live-clock-ticks-in-callee-saved-registers): `RHIThread` timed its `SleepThread(0)` fence polls with `GetSystemTick()` held live in `x23`/`x24`, making 21.3M yields per 300 frames (+2.4–2.8 W CPU) and triggering sustained 53.3–58.5 fps throttling; masking recent `guest_ticks()` values in `thr_yield` restored locked 60.0 fps sustained.
- [Deferred `ORDER_PRIMITIVES` barriers across render passes](../../../docs/reference/rendering.md#deferred-order_primitives-barriers-across-render-passes): deferring `NVN_BARRIER_ORDER_PRIMITIVES_BIT` until a draw actually binds pre-fragment texture/image/write/TF state cut full draw-pass entry barriers from ~19,000 to 3,300 per 300 frames (−0.47 to −0.50 ms GPU in within-run `DM_AB=300`).
- [Statically-bounded computed uniform reads](../../../docs/reference/shaders.md#statically-bounded-computed-uniform-reads) and [Compute loops that outlive the process](../../../docs/reference/shaders.md#compute-loops-that-outlive-the-process): tiled deferred lighting compute shader `082b30ac1520b3b5` (`enc 25`) dropped all 36 `c25` guards and its proven `min(count, 64u)` loop guard, shrinking its compiled Metal binary from 72,800 to 66,016 bytes and cutting `enc 25` from 1,738 µs to 1,591 µs.

## Open

- Areas beyond Mako Reactor 1, Episode INTERmission, final Mac `.app` packaging, and iOS build/device gameplay remain unverified.
