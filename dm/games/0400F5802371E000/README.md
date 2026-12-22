# ELDEN RING Tarnished Edition (`0400F5802371E000`)

A Switch 2 game: base build `v0` (1.0.1), SDK 19.3.9 built for the Switch 2 (`Ounce`), NVN2. FromSoftware's engine (`GR_Ounce64_Master.nss`) with Havok (`hk2018_1_0_r1`), Wwise, Bink 2, Scaleform, and Oodle. Modules `main` and `sdk`; `subsdk0` (DLSS/NGX) and `subsdk1` (CUDA) have no imports from `main` and are not loaded. It runs on the Mac from logos through the EULA, title menu, 3D character creation (including `swkbd` name entry), and Chapel of Anticipation gameplay with MetalFX temporal upscaling (for DLSS) and tessellation. Only `v0` (1.0.1) on the Mac has been run; iPhone/iPad builds have not been tested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool; `main` sets an 8.81 GB heap (`nninitStartup`) with no virtual address memory |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB of system resource |
| `modules main sdk` | `game.tsv` | `subsdk0` (DLSS/NGX) and `subsdk1` (CUDA) are not imported by `main` |
| `romfs_marker shader/shaderbdle.shaderbdlebnd.dcx`, `zip_store .dcx:.pck:.bk2:.metallib` | `game.tsv` | RomFS is 41.14 GB (115,848 entries) of DCX-compressed archives, Wwise `.pck` banks, and Bink 2 `.bk2` movies |
| `shader_groups /shader/=shader` | `game.tsv` | shaders live in [FromSoftware's Switch 2 BND4 and DCX archives](../../../docs/reference/shaders.md#cgsb-nvn2-shaders-in-fromsoftwares-bnd4-and-dcx-archives) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |
| `fps_target 60` | `game.tsv` | overrides [FromSoftware's `CSFlipper` 40 fps spin-wait cap](../../../docs/reference/frame-rate.md#fromsoftwares-csflipper-frame-time-table-found-by-its-lookup) (`DM_FPS_TARGET=0` restores the stock 40 fps docked / 30 fps handheld cap) |

## Shaders

21,260 distinct shaders in `shader_map.tsv` (21,211 extracted from 52,174 `CGSB` NVN2 records across the 12 `/shader/*.shaderbnd.dcx` / `.shaderbdlebnd.dcx` archives — 7 `DFLT` zlib and 5 `KRAK` Oodle Kraken — plus 49 from `main`'s embedded `CGSB` and `GLSLC` records). All 21,260 build cleanly for the Mac (0 failures) on chain `c8e4d74c923f`.

## Found on this game

- [CGSB NVN2 shaders in FromSoftware's BND4 and DCX archives](../../../docs/reference/shaders.md#cgsb-nvn2-shaders-in-fromsoftwares-bnd4-and-dcx-archives) — `DFLT` / `KRAK` DCX decoding, `BND4` (formats `0x54` / `0x74`, nested `.shaderbdle`) and `CGSB` NVN2 extraction in `shader_split.py`, plus `oodle_dcx` detection in `profile_guess.py`.
- [Texture storage classes (`GetStorageClass`)](../../../docs/reference/nvn-objects.md#texture-storage-classes-getstorageclass) — fixed the boot OOM crash (`main+0x18cb844`) and world-load OOM crash (`main+0x2a23818`) by implementing `nvn_tex_storage_class` (`0x100` for NVN2 unified non-compressible memory, distinct classes for `COMPRESSIBLE` render targets/depth buffers).
- [Domain shader storage buffer table (`DMSH_C0_SSBO_DS`)](../../../docs/reference/shaders.md#domain-shader-storage-buffer-table-dmsh_c0_ssbo_ds) — measured `DMSH_C0_SSBO_DS = 0x310` on the 33 domain shaders with `tep_s*` bindings and split `c0_ssbo_base(stage, mesh_kind)` in `nvn_mtl.m` so stage 4 distinguishes domain from mesh shaders.
- [FromSoftware's `CSFlipper` frame-time table](../../../docs/reference/frame-rate.md#fromsoftwares-csflipper-frame-time-table-found-by-its-lookup) — automatic `engine`-bound lookup (`fps_target.py` + `hle_fpslock.c`) replacing the hardcoded 40/30 fps busy-wait cap with `fps_target 60`.
- [DLSS output subrectangle smaller than its output texture](../../../docs/reference/rendering.md#dlss-output-subrectangle-smaller-than-its-output-texture) — in handheld mode (`DM_OPMODE=0`), Elden Ring evaluates a `1536×864` DLSS network into `1920×1080` backing textures; sizing MetalFX to `ow × oh` instead of the full output texture fixes the 1.25× top-left viewport crop and HUD/lock-on offset (issue #3984).
- [GPU-side geometry setup for indirect and GPU-written indexed draws](../../../docs/reference/rendering.md#gpu-side-geometry-setup-for-indirect-and-gpu-written-indexed-draws) — in Gatefront Ruins, a single point-list geometry draw per frame (`26a75b624dc9b3f9_b` + `ab3b5a2333f78cc6_bg0` / `b710d2bc8401d138_bg0`) drained the GPU synchronously on the replay thread (`WS_MDI` 11.8–20.9 ms/frame, issue #4067); `geo_draw_gpu` computes indirect/indexed geometry setup on the GPU without `mdi_wait`.
- [Per-texture GPU write-fence waits for `ReadTexels`](../../../docs/reference/rendering.md#per-texture-gpu-write-fence-waits-for-readtexels) — the 3-ring `1×1` `RG32Float` auto-exposure render targets (`ser=449329–449331`) stalled `WS_READTEX` by `6.35–6.48 ms/frame` draining newer in-flight frames; per-texture write-fence waits dropped `WS_READTEX` to `0.00–0.05 ms/frame`.
- [Hoisting consecutive tessellation draws into shared passes](../../../docs/reference/rendering.md#hoisting-consecutive-tessellation-draws-into-shared-passes) — ~78–83 consecutive patch draws/frame broke the `1920×1080` HDR render pass per draw; hoisting runs cut attachment traffic by ~64% and GPU time p50 from `14.0–14.6 ms` to `10.8–11.0 ms`.

## Frame rate

The Switch 2 build hardcodes `CSFlipper::Execute` (`main+0x19d1a80`) to mode `13` (`40 fps`, `25.00 ms` docked) or mode `4` (`30 fps`, `33.33 ms` handheld / Quality) via a 10-float `.rodata` table (`main+0x344aa70`) and tight-spins on `nn::os::GetSystemTick()`, while simulation steps by real measured elapsed time (`Game.IsVFRMode = 1`). With `fps_target 60`, the host writes `0.01617 s` (`1/60 - 0.5 ms`) to the table so the host's display link paces frames at 60 Hz without spinning.

Same-build A/B on an Apple M6 (16 GB, 1920×1080, chain `deecb36e0cae`), Stranded Graveyard standing gameplay:
- Stock cap (`DM_FPS_TARGET=0`): `40.0 fps` (`p50 25.01 / p95 25.77 ms`), GPU `p50 15.76–15.90 ms`, CPU `8.05 W` (`201.2 mJ/frame`, `75–76%` P-core share).
- `fps_target 60`: `59.6–60.0 fps` (`p50 16.64–16.68 / p95 17.35–17.52 ms`), GPU `p50 15.14–15.45 ms`, CPU `5.36–5.40 W` (`89.8–90.0 mJ/frame`, `51%` P-core share); title screen holds `60.0 fps` at `0.11 W` CPU energy (`1.8 mJ/frame`).

Same-build A/B on Apple M6 (16 GB, `1920×1080`, chain `b8e43bbd5791`, `fps_target 60`), Stranded Graveyard standing gameplay (two independent 65 s runs per build, steady-state windows `F2700–F3600`):
- Baseline (`e56db2f94`): `59.0–60.0 fps` (`p50 16.65 / p95 17.78–18.02 ms`), GPU `p50 14.00–14.62 / p95 14.93–15.88 ms`, `WS_READTEX` `6.35–6.48 ms/frame` (`blocked 1.00`), attachments `2,648–3,088 MB load / 2,025–2,295 MB store` (`188–205` load-all/store-all passes), submit CPU `2.92–3.07 ms/frame` (`45.4 M` instr), CPU `4.98–5.25 W` (`83.0–89.5 mJ/frame`).
- With per-texture `ReadTexels` write fences + tessellation run hoisting: `59.4–60.0 fps` (`p50 16.67 / p95 17.14–17.32 ms`), GPU `p50 10.75–11.00 / p95 11.82–12.25 ms` (`−3.25 to −3.80 ms`, `−23% to −26%`), `WS_READTEX` `0.00–0.05 ms/frame` (`blocked 0.00`), attachments `859–875 MB load / 924–934 MB store` (`−62% to −66%`, `118` load-all/store-all passes), submit CPU `2.76–2.86 ms/frame` (`39.7–40.9 M` instr), CPU `4.34–4.55 W` (`72.3–77.1 mJ/frame`, `−13%`).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` unpacks the `.nup`, splits and compiles the 21,260 shaders (decoding the 5 `KRAK` shader bundles with `main`'s `OodleLZ_Decompress` via `DM_OODLE_SERVE`), and builds the Mac host.

- On a fresh save, the game shows two EULA / data-usage screens (both default to `Decline`, so press `Left` then `A`), offline notices (`A`), `NEW GAME`, Brightness (`Down`, `A`), Camera Options (`Up`, `A`), Character Base (`A`, `A`), and Character Creation (`A` for `swkbd` name entry, `Up`, `A`, `Left`, `A`).
- In Chapel of Anticipation standing gameplay on Apple silicon (Mac, 1920×1080 with MetalFX temporal scaling for DLSS 1536×864, chain `c8e4d74c923f`): frame time p50 `25.00 ms` (`40.0 fps`, p95 `26.71 ms`, max `33.21 ms`), GPU time p50 `11.21 ms`, submit+present `11.94 ms`, 5.6M tessellation patches with 0 dropped over budget, resident `6462 MB`, 0 domain-shader / pipeline `[RED]` lines (only the benign `vertex attribute format 0x2d` CPU sign-extension notice).

## Open

- **iPhone/iPad:** not tested; `main` allocates an 8.81 GB heap from the Switch 2 9 GB pool and reaches ~6.7 GB resident in Chapel of Anticipation, so iOS devices without enough memory headroom will not fit.
- **Pipeline prewarm (`pso_manifest.tsv.gz`):** not yet recorded; new areas compile pipelines on first draw.
- **Extended gameplay / open world (Limgrave, Shadow of the Erdtree, Bink 2 movies):** only boot, character creation, and Chapel of Anticipation have been verified so far.
