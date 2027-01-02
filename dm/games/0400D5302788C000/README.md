# It Takes Two (`0400D5302788C000`)

The [profile](game.tsv) registers Switch 2 build `v0` (`.nup` `[v131072]`, display version `1.0.1`, `36.75 GB` base + licence-only DLC `0400D5302788D002`; `5,692` RomFS files, `36.64 GB`). Hazelight Studios, Unreal Engine 4.26/4.27 with AngelScript gameplay scripts (`5,645` `.as` files under `Nuts/Script`), Wwise, `NintendoSDK_movie` (`subsdk0`), `NintendoSDK_libcurl`, and Nintendo SDK `21.4.1` (Ounce / Switch 2) on NVN2 (device API `231.39`). Two-player local split-screen co-op.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`127.4 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk`). `subsdk1` (`NintendoSDK_Raytracing`) is not loaded and `subsdk2` (C / libc) is supplied by the host. |
| `mem_reserve 0x180000000`, `mem_alias 0x148000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x5000000` | `main.npdm` declares `80 MiB` of system resource (`IsVirtualAddressMemoryEnabled`) on the Switch 2's `9 GiB` pool, and `main` requests a `0.25 GiB` C library heap (`0.375 GiB` heap region). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x16db88`, `sdk+0x16dc14`), and the shared Unreal matchers locate the `62 GiB` engine reservation (`nninitStartup` helper `main+0x3744a20`, size store `main+0x3744edc`, `AllocateAddressRegion` at `main+0x3744ee0`), `FMallocBinned3` (constructor `main+0x37b4760` called at `main+0x374541c`, vtable `main+0xa18ff90`, slot 19), and `nvn.NumBufferedFrames` (`main+0xa8a8ae4`, 4 copies). Entering The Shed overflowed the provisional `4.125 GiB` alias region (`3.81 GiB` clamped engine region, `FMemory::OnOutOfMemory` at `main+0x37458a4` after mapping `3.00 GiB` up to `+3.75 GiB`); unclamped Mac runs reached `+4.00 GiB` (`3.00 GiB` mapped simultaneously, `1.26 GiB` Unreal host malloc heap), so the profile sizes the alias region to `5.125 GiB` (`6.00 GiB` reserve; `4.81 GiB` engine region). |
| `romfs_marker Nuts/Content/Paks/pakchunk1-Sage.pak` | Identifies the 8-pak (`36.5 GB`) Switch 2 Unreal RomFS (`pakchunk0-Sage.pak` through `pakchunk7-Sage.pak`, `Nuts/Script`, and `9` `.mp4` movies). |
| `zip_store .cache:.mp4:.pak:.ttf:.metallib` | Stores already-compressed Unreal paks, script caches, `.mp4` movies, fonts, and Metal shader libraries without recompression. |
| `depth_mode zero`, `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | The game calls `nvnDeviceSetDepthMode` with `near = 0` at boot and ships inline Switch 2 shaders across its Unreal paks. |

No game-specific rewriter cuts or host workarounds are needed. The shared Unreal CVar and fixed-rate matchers (`ue_cvar.py`, `ue_fixed_rate.py`) also locate `t.MaxFPS` (`main+0xb6ff008`), `rhi.SyncInterval` (`main+0xb599cb8`), `r.Streaming.PoolSize` (`main+0xb6fc678`), and `UEngine::FixedFrameRate` (`[main+0xb6fe758]+0x7a8`, flag bit `0x40` of `+0x7a4`); the Switch 2 build runs natively at `60 fps` (`present interval 1`), so no `fps_target` override is set.

## Shaders and pipeline prewarm

- `shader_split.py` extracted `31,145` unique NVN2 shaders (`4,137` vertex, `24,368` pixel, `2,535` compute, `97` geometry, and `8` stock UE4 global ray-tracing modules).
- All `31,138` of `31,138` shader libraries (all `31,137` ordinary shaders plus `rt_library_b`) translated and compiled cleanly for the Mac development host on chain `3b1e5fc405ec` (`972` shadow-input, `24,320` alpha/logic-op, `4,021` pulling, and `4,137` bias-clamp side libraries; `0` failures, `0` undecoded bindings, `0` lost without failing; `5,905` Metal libraries reused, `25,809` compiled in `19:42` on an Apple M6).
- The [prewarm seed](pso_manifest.tsv.gz) merges the `104` inbox rows from `1.0.1` with the pipelines recorded across the intro movie, title screen, 3D main menu, character select, opening cutscenes, and two-player split-screen gameplay in The Shed (`595` total rows: `541` render, `54` compute). Offline prebuild (`DM_PSO_PREBUILD=tool`) compiled all `595` lines (`527` render / `522` bases, `88` compute, `0` failed) in `6.3 s`.

## Mac validation

Tested on 2027-01-02 on an Apple M6 (`Mac18,5`, `16 GB`, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47` / `metalfe-32023.928.1`, `1920 × 1080` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_KBD_PLAYER=own`:

- **Boot through split-screen gameplay in The Shed (`37,200+` frames, `10m40s`)**: after fixing NVN2 ray-tracing program initialization for UE4's startup `DefaultRayTracingPipeline` (below), the game booted cleanly through the `1920 × 1080` `60 fps` H.264/AAC intro movie (`NintendoSDK_movie`), first-run Setup, title screen, 3D main menu, **Play Local** with Player 2 joining (`P2 A` via `DM_CTL`), **Select Character** (May and Cody), the full opening in-engine cutscenes, and live two-player split-screen gameplay in **The Shed** (verified both players running forward together and triggering the Dash tutorial prompt, plus **Continue** save reload from `ProfileData`). Logged `0` `[RED]` lines, `0` `UNIMPL` calls, and `0` missing shaders, and exited cleanly on `SIGTERM` (`rc=0`, `1.516 s`, flushing `312` pipelines to the archive).
- **Audio**: `audio #0` (`audren` for the intro movie) and `audio #1` (`OutputStream`, Wwise) ran through `126,000` callbacks with `0` underruns (`0.0 ms` zero-padded across every 2,000-callback window).
- **Memory**: resident memory settled flat at `4,080 MiB` on the 3D main menu, `6,483–6,751 MB` (`2,357–2,747 MB` GPU) in the opening cutscenes, and `6,680–6,687 MB` (`2,417–2,419 MB` GPU; alias peak `+4.00 GB`, `3.00 GB` mapped simultaneously) in split-screen gameplay in The Shed.

## Input and driving it on the Mac

- Two players, split screen. Each connected Mac controller gets its own player slot; to play with a keyboard as Player 1 and one controller as Player 2, add `DM_KBD_PLAYER=own`. For single-player or scripted testing via `DM_CTL`, prefix Player 2 inputs with `P2 ` (`P2 A`, `P2 Right`, `P2 LUp~1.5`).
- Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save: press `A` through Setup, `A` on **Play Local**, `P2 A` to join Player 2, `A` to Proceed, then `Left` + `A` (Player 1) and `P2 Right` + `P2 A` (Player 2) on **Select Character** to start the opening cutscenes into The Shed.

## Frame rate

The Switch 2 build runs natively at `60 fps` (`present interval 1`) at `1920 × 1080` across the intro movie, 3D main menu, opening cutscenes, and two-player split-screen gameplay. Measured windowed on an Apple M6 (`16 GB`, macOS `27.3.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Scene | Mode / frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Intro movie (`1920 × 1080`) | Native (`60 fps`, frames 600–900) | 60.0 | 16.64 / 17.54–17.58 | 0.92–0.94 / 1.38–1.39 |
| 3D main menu (`1920 × 1080`) | Native (`60 fps`, frames 5,700–6,600) | 59.8 | 16.70–16.71 / 17.04–17.21 | 7.23–7.48 / 8.07–8.21 |
| Opening in-engine cutscenes (`1920 × 1080`) | Native (`60 fps`, frames 12,600–12,900; 23,700–24,600) | 59.8–60.0 | 16.67–16.72 / 16.91–17.72 | 7.93–12.53 / 8.37–13.58 |
| The Shed (split-screen gameplay, `1920 × 1080`) | Native (`60 fps`, frames 33,000–34,200; 36,300–37,200) | 59.8–60.0 | 16.68–16.75 / 18.23–18.53 | 6.60–6.81 / 8.71–9.80 |

## Found on this game

- [NVN2 ray-tracing program initialization with default trace depth and zero static AS slots](../../../docs/reference/nvn-objects.md#nvn2-ray-tracing-program-initialization-with-default-trace-depth-and-zero-static-as-slots) — UE4's `FNvnRayTracingPipelineState` initializes a startup global RT pipeline using `nvnProgramBuilderSetDefaults` (`traceDepth = 2`, `callableDepth = 2`) and modules with zero statically bound AS slots without ever dispatching rays; `mtl_rt_program_set` now accepts `traceDepth` in `1..31` (enforcing depth 1 in the catalog and kernel) and `asSlots.count == 0` (`asSlot = -1`, still failing loudly if dispatched).
- [Submission-scoped serial-retirement isolation, differential handle-UBO patching, and lock-free texture-span checks](../../../docs/reference/frame-rate.md#submission-scoped-serial-retirement-isolation-differential-handle-ubo-patching-and-lock-free-texture-span-checks) — in split-screen gameplay in The Shed (`66` render passes, `~2,540` draws/frame, headless `DM_NVN_GPUPROF=every:60` on Apple M6 `16 GB`), lowered `NVN submit+present` from p50 `3.41–3.42` / p95 `3.75–3.76 ms` to `3.03–3.12` / `3.40–3.52 ms`, cut `RHIThread` `g_rmu` lock wait from `20.2%` to `9.1%` of active samples, reduced pool-table patch churn by `~90%` (`20.27 → 2.04` patched/frame, `14.9 → 3.9 MB` spare buffers), and lowered CPU energy from `3.44–3.46 W` to `3.28–3.36 W`.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Play past The Shed's opening room, live clamped `DM_ALIAS_SIZE=0x148000000` retest into The Shed, online/wireless co-op, and iOS runtime remain unverified.
