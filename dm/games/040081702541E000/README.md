# DYNASTY WARRIORS 3: Complete Edition Remastered (`040081702541E000`)

The [profile](game.tsv) registers Switch 2 base version `1.1.1` (`v0`, `28.51 GB` `.nup`, `0` updates, `0` DLC). The game runs on Unreal Engine `5.6.1` (`SDK MW+EpicGames+UnrealEngine-5_6_1`, `FMallocBinned3`) with Koei Tecmo `KTSR` audio streams, Oodle, DLSS, `NintendoSDK_movie`, `NintendoSDK_libcurl`, and `NintendoSDK_libz` on Nintendo SDK `20.5.15` (Ounce / Switch 2) and NVN2. The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` (supplying DLSS from `subsdk1` via MetalFX temporal upscaling while `subsdk2` CUDA stays unused), and the build script collects and rewrites the `5` RomFS NROs (`EOSSDK-Switch2-Shipping.nro` and `4` `kitt*` NROs registered by `6` `.nrr` files).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `subsdk0` is `NintendoSDK_movie`; the host supplies DLSS (`subsdk1`) via MetalFX and `subsdk2` (NVIDIA CUDA) is unused. |
| `mem_reserve 0x180000000`, `mem_alias 0x158000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x2800000` | The NPDM declares `40 MiB` of system resource on the Switch 2's `9 GiB` pool; Unreal maps its own `62 GiB` engine region and never sets a heap. Unclamped Mac runs reached `alias +4.34 GB` (`2.75 GB` mapped at once) in Stage 1 (Battle of Chang Ban), past the provisional `4.375 GiB` alias layout's `4.06 GiB` clamped engine region. Sizing the alias region to `5.375 GiB` (`6.00 GiB` total reserve, `5.06 GiB` clamped engine region) loaded and ran Chang Ban cleanly (`+3.75 GB` high-water, `2.37 GB` mapped simultaneously). |
| `romfs_marker DW3CE_RE/Content/Paks/DW3CE_RE-Switch2.ucas` | Identifies the `97`-file (`28.39 GB`) UE5 IoStore RomFS (`DW3CE_RE-Switch2.ucas` `23.8 GB`, `DW3CE_RE-Switch2.pak` `2.6 GB`, `DW3CE_RE-Switch2.utoc` `19.9 MB`, `global.ucas`/`.utoc`, `39` KTSR `.ubulk` / `33` `.uasset` audio files, `5` `.nro` / `6` `.nrr`). |
| `zip_store .nro:.pak:.ttf:.txt:.ubulk:.ucas:.utoc:.metallib` | Stores already-packed UE5 archives, KTSR streams, NROs, and Metal shader libraries without recompression. |
| `depth_mode zero`, `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | The game calls `nvnDeviceSetDepthMode` with `near = 0` at startup; shaders live in `2` Oodle-compressed IoStore shader code archives (`ShaderArchive-DW3CE_RE` and `ShaderArchive-Global`). |

No game-specific code patches (`patches.py`), frame-rate overrides, or host workarounds are needed. The shared SDK function-matched node-area cut (`AddressRegionManager` `1 GB → 62 MB` at `sdk+0x14df18`, `sdk+0x14dfa4`), the shared Unreal engine-region matcher (`main+0x13d90` in `nninitStartup`'s `main+0x13900`, size store `main+0x13d8c`), and `FMallocBinned3` host-malloc replacement (`main+0xb0140` called at `main+0x13db0`, vtable `main+0x6fbdf40`, up to `3.50 GB` in use) all apply automatically. The shared Unreal CVar and fixed-rate matchers also locate `t.MaxFPS` (`main+0x8ca0b40`), `rhi.SyncInterval` (`main+0x8b5c4d0`), `r.Streaming.PoolSize` (`main+0x8c986a0`), and `UEngine::FixedFrameRate` (`[main+0x8ca0480]+0xc38`), left untouched because the game runs natively at `60 fps`.

## Mac validation

Tested on 2027-01-02 in the Mac development host (`scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`) on an Apple M4 Pro (`Mac16,7`, `48 GB`, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47` / `metalfe-32023.928.1`, chain `6fb7777ce1a5`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`):

- **Fresh-save boot through live Stage 1 battlefield (`67,600+` frames, unclamped Mac alias)**: booted cleanly at `1280×720` (MetalFX `640×360 → 1280×720`) before switching to a `2560×1440` NVN2 swapchain with MetalFX temporal upscaling (`1068×600`, scale `2.00–3.00`, first content `1067×600` → `2134×1200` in `2136×1200` on a dedicated queue; `near = 0` depth mode). Verified first-run Language/Display settings, VP9 opening movie (`ElectraPlayer`, `30 pictures/s`), title screen, attract cutscene, main menu, New Game difficulty/control setup, Musou Mode hub wheel, 3D Character Select (Zhao Yun), Stage 1 intro cutscene (Liu Bei at Chang Ban), 3D tactical map prep screen, and live 3D Battle of Chang Ban gameplay (movement and weapon attack, `~1,894` draws/frame). Persisted `GameStatusData` (`3.3 MB`), `0` game `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, and clean `SIGTERM` graceful exit (`rc=0`).
- **Save reload and `5.375 GiB` clamped alias verification (`25,500+` frames, `DM_ALIAS_SIZE=0x158000000`)**: reloaded `GameStatusData` cleanly (skipping initial setup straight to the opening movie, title screen, and Musou Mode), selected Zhao Yun, and loaded Stage 1 (Battle of Chang Ban) under the `5.06 GiB` clamped engine region (`+3.75 GB` alias high-water, `2.37 GB` mapped simultaneously) with `0` `[RED]` lines, `0` `UNIMPL` calls, and clean `SIGTERM` exit (`rc=0`).
- **Audio**: `0` underruns (`0.0 ms` zero-padded, `4.0` blocks queued on average) across `232,000` callbacks in run 1 and `84,000` callbacks in run 2 on both `audio #0` (`audren`) and `audio #2` (`OutputStream`).
- **Memory**: resident memory settled flat at `3,283–3,341 MB` (`951–967 MB` GPU) on menus, `8,899 MB` (`1,808 MB` GPU) on the 3D tactical map, and `9,609–9,853 MB` (`2,019–2,085 MB` GPU) unclamped / `8,545–8,594 MB` (`1,950–2,034 MB` GPU) under `DM_ALIAS_SIZE=0x158000000` in live Battle of Chang Ban gameplay.

## Frame rate

The game runs natively at a locked `60 fps` with no frame-rate patch needed. Measured windowed on an Apple M4 Pro (`48 GB`, macOS `27.3.1`, `2560×1440` NVN2 swapchain, MetalFX temporal scaler `1068×600 → 2134×1200`, `DM_WINDOW=1 DM_AUDIO=1`, settled 300-frame host timing/power windows):

| Scene | Mode / frame window | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---|---:|---:|---:|---:|---:|
| Boot / settings / menus | Native `60 fps` (`F600–F900`) | `59.8–60.0` | `16.66–16.67 / 17.00–17.03 ms` | `0.63–0.64 / 0.97–1.00 ms` | `6.84–7.01 / 8.57–9.17 ms` | `66–67%`, `1.32–1.33 W` |
| Opening VP9 movie (`30 pictures/s`) | Native `60 fps` (`F10800–F12600`) | `59.6–60.0` | `16.66–16.67 / 16.77–16.98 ms` | `0.82–1.04 / 1.24–1.34 ms` | `6.66–6.73 / 8.12–8.93 ms` | `81–87%`, `2.04–2.38 W` |
| Stage 1 intro cutscene (Chang Ban) | Native `60 fps` (`F52500–F53700`) | `59.6–60.0` | `16.66–16.67 / 16.79–16.95 ms` | `0.58–0.65 / 0.75–0.95 ms` | `0.92–0.95 / 2.00–2.06 ms` | `49–73%`, `1.59–2.50 W` |
| 3D tactical map / battle prep | Native `60 fps` (`F57300–F59100`) | `59.8–60.0` | `16.65–16.67 / 17.82–18.76 ms` | `0.92–1.65 / 2.34–2.78 ms` | `7.05–7.93 / 8.88–12.61 ms` | `57–79%`, `0.67–1.02 W` |
| Battle of Chang Ban (live 3D, unclamped) | Native `60 fps` (`F61800–F67500`) | `59.7–60.0` | `16.66–16.67 / 16.90–17.29 ms` | `4.53–5.51 / 5.20–6.71 ms` | `13.07–14.22 / 14.69–17.71 ms` | `192–217%`, `4.84–5.70 W` |
| Battle of Chang Ban (live 3D, `DM_ALIAS_SIZE=0x158000000`, baseline) | Native `60 fps` (`F24600–F25500`) | `60.0` | `16.66–16.67 / 16.80–16.89 ms` | `4.36–5.07 / 4.88–5.52 ms` | `13.13–13.43 / 14.99–15.20 ms` | `197%`, `5.04–5.08 W` |
| Battle of Chang Ban (live 3D, `DM_ALIAS_SIZE=0x158000000`, host NVN opts) | Native `60 fps` (`F40200–F42900`) | `60.0` | `16.67 / 16.82–16.96 ms` | `3.91–4.65 / 4.23–5.03 ms` | `12.31–12.51 / 14.17–14.76 ms` | `158–186%`, `3.95–4.76 W` |

## Found on this game

- [Read-only geometry hoisting, ended-pass coalescing, direct `treg_t.rows` retention, `ubwp_since` Bloom fast-reject, and per-pass `draw_samples_rt` safe caches](../../../docs/reference/frame-rate.md#read-only-geometry-hoisting-ended-pass-coalescing-direct-treg_trows-retention-ubwp_since-bloom-fast-reject-and-per-pass-draw_samples_rt-safe-caches): hoisted all `8` UE5 volumetric-fog geometry draws per frame into `1` run (`2,100` draws / `300` runs, `0` splits), cutting load-all store-all passes `27 → 20`, attachment DRAM traffic `136 / 195 → 118 / 177–178 MB/frame` (`−36 MB/frame`), full draw-pass entry barriers `−26.8%`, GPU p50 `13.13–13.43 → 12.31–12.51 ms`, replay CPU `3.81–3.95 → 3.42–3.51 ms/frame`, and encode CPU `1.53 → 1.25–1.38 ms/frame`.

## Shaders and pipeline prewarm

- Unreal IoStore shader decode extracted `69,642` raw shader entries (`ShaderArchive-DW3CE_RE` `64,771`, `ShaderArchive-Global` `4,871`) in `38 s`, which `shader_split.py` deduplicated to `50,403` unique NVN2 stages (`2,797` vertex, `41,934` pixel, `5,664` compute, `8` geometry; `45,732` game, `4,658` global, `13` other).
- All `50,403` of `50,403` shaders translated and compiled cleanly for the Mac development host on chain `6fb7777ce1a5` (`39:50` cold build on Apple M4 Pro; `2,994` reused, `49,092` compiled; `0` failures, `0` undecoded bindings, `0` lost without failing).
- The [prewarm seed](pso_manifest.tsv.gz) holds `876` unique rows (`766` render, `110` compute) recorded during Mac playtesting on `1.1.1`; offline prebuild (`DM_PSO_PREBUILD=tool`) compiled all `876` lines in `10.2 s` (`742` render pipelines / `735` bases, `110` compute, `0` failed).

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). On a fresh save, select a language (`Down` + `A` for English), apply display settings (`Down` + `A`), skip the opening movie (`A`), press `A` on the title screen, select **New Game** (`A`), confirm initial settings (`A`, `A` on Normal difficulty, `A` on Normal controls, `A` to skip detailed settings, `A` to start), choose **MUSOU** (`A`), advance the narration (`A`), close the popup (`A`), pick Zhao Yun (`A`, `A`), skip the Chang Ban intro cutscene (`Plus`), close the battle prep popup (`A`), and press `Plus` then `A` to enter live Battle of Chang Ban gameplay.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Extended combat (large-scale officer duels, Musou attacks, stage clear), Free/Challenge/VS/Camp modes, other stages, and iOS runtime (including `5.375 GiB` alias and `8.5+ GB` resident memory footprint on iOS devices) remain unverified.
