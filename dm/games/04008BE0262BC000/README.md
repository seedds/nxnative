# FINAL FANTASY VII REBIRTH (`04008BE0262BC000`)

Nintendo Switch 2 release (display version `1.0.3`, single-package NUP `v262144`, unpacked as base `v0`). Unreal Engine 4.26.1 (IoStore `.utoc`/`.ucas`, Oodle compression, `FMallocBinned3`, Square Enix `MassiveEnvironment` cluster/meshlet culling over NVN2 API 231.39), Nintendo SDK 21.4.1 (`nnSdk-Generic_21_4_1-Relea`, `spec: Ounce`), `.webm` movies, and `NintendoSDK_movie` (`subsdk2`). `subsdk0` (`NintendoSDK_DLSS`), `subsdk1` (`C / libc`), and `subsdk3` (`GLSLC`) are unused and not loaded.

**Mac opening and Sector 0 verified.** Tested on an Apple M6 (16 GB, macOS 27.2.1) with the development host (`dmhost`, 0 unexpected `[RED]` lines after startup checks): title screen, New Game, cutscene skip progression, and playable real-time 3D Sector 0 (Zack, Buster Sword, dirt terrain, rails, shed, pipes, rocky cliffs, foreground cable, camera rotation) at both stock 30 fps and `fps_target 60`. No final Mac `.app` or iOS `.ipa` has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk2 sdk` | [`game.tsv`](game.tsv) | Loads `main`, `subsdk2` (`NintendoSDK_movie`), and `sdk` (`nnSdk`); `subsdk0` (`DLSS`), `subsdk1` (`libc`), and `subsdk3` (`GLSLC`) are unused |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000` | `game.tsv` | 5 GiB block with 4.375 GiB alias region; `ue_region.py` caps Unreal's 62 GiB engine region (`main+0x4969898`) and `ue_malloc.py` replaces `FMallocBinned3` (`main+0x762fb88`) |
| `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x5000000` | `game.tsv` | Switch 2's 9 GiB pool (`spec: Ounce`) and 80 MiB NPDM system resource |
| `depth_mode zero`, `fps_target 60` | `game.tsv` | Near-zero depth (`main0_z`) and 60 fps via shared Unreal `t.MaxFPS` (`main+0xa8c99e8`), `rhi.SyncInterval` (`main+0x9fe55b8`), and fixed-rate patch (`main+0xa8c9bd0`) |
| `pad_layout full` | `game.tsv` | Full dual-stick controller for movement, camera, and combat |

## Files

- One NUP container of 91.09 GB (`RomFS.img` holding 1,900 entries; 1,753 files inside the unpacked RomFS spanning 90.96 GB: 43 `.ucas`/`.utoc` IoStore containers, 42 `.pak`, 863 `.webm`, 755 `.mab`).

## Shaders

- `shader_split.py` extracts **25,381** shaders (`14,797` compute, `4,710` pixel, `3,414` mesh, `2,425` vertex, `34` geometry, `1` stage) from `ShaderArchive-Global-*` and `ShaderArchive-*`.
- Mac shader libraries load and slice on demand (~330 MB shader library data at runtime, `failed 0 / 0 KB`).
- **KosmicKrisp `KK3` workaround (`DM_NVN_METALWA=1`):** on Apple M6 / macOS 27.2.1, running with default `DM_NVN_METALWA=0` misses a far-left wooden crate and second yellow U-hoop barricade in Sector 0, while `DM_NVN_METALWA=1` restores them. Left opt-in globally (`DM_NVN_METALWA=1`) until [the M2 Max / macOS 26.7.3 retest](../../../docs/reference/shaders.md#a-ballot-under-divergent-control-flow-sees-every-lane-macos-26) settles the global default.

## Frame rate

With `fps_target 60`, the shared Unreal console-variable hooks (`ue_cvar.py` / `hle_fpslock.c`) lower `rhi.SyncInterval` from 2 to 1 and unlock 60 fps cleanly in Sector 0.

Measured on an Apple M6 (16 GB, macOS 27.2.1) in playable Sector 0 standing still (settled 300-frame windows):

| Target | Settled fps (300-frame samples) | Frame time p50 / p95 / max | NVN submit+present p50 | GPU p50 / p95 | CPU (100% = 1 core) / energy | Resident / GPU allocated |
|---|---|---|---|---|---|---|
| Stock (`DM_FPS_TARGET=0`, frames 2100–3300) | 30.0 fps | 33.35–33.44 / 34.71–35.18 / 35.93–50.97 ms | 3.59–4.57 ms | 13.30–15.86 / 15.69–19.92 ms | 47–54% / 0.76–1.35 W | 6,798 MB / 4,163 MB |
| `fps_target 60` (`DM_FPS_TARGET=60`, frames 3300–5100) | 60.0 fps | 16.64–16.76 / 17.43–17.87 / 17.91–20.06 ms | 2.84–3.15 ms | 13.33–14.10 / 14.49–16.87 ms | 66–78% / 2.62–2.79 W | 6,768–6,771 MB / 4,139–4,150 MB |

Uncapped Sector 0 standing still on Apple M6 (16 GB, macOS 27.3, `DM_FPS_TARGET=0 DM_FPS_HOLD=off DM_NVN_PRESENT_INTERVAL=0`, dynamic resolution at 100% 1920x1080):

- **In-run A/B** (`DM_AB=150 DM_NVN_ALIAS_SCOPE=ab DM_NVN_LAZY_CLEAR=ab DM_NVN_SB_FITS=ab`, 2,051 settled frames): frame p50 `12.23 → 11.83 ms` (`81.8 → 84.5 fps`, `−0.40 ms` / `−3.3%`), p95 `13.92 → 13.36 ms` (`−0.56 ms`), GPU p50 `12.12 → 11.77 ms` / p95 `13.64 → 13.22 ms`, GPU queue time `9.09 → 8.45 ms` (`−0.64 ms` / `−7.0%`), attachment load+store `1,157.7 → 1,031.2 MB/frame` (`−126.6 MB/frame`), render passes `82 → 81`, mid-pass alias barriers `54.5 → 0/frame`.
- **Cool cross-run** (rebased `be4196e54` vs steady-state fixes before thermal soak): frame p50 `12.22 → 11.49 ms` (`81.8 → 87.0 fps`, p95 `14.31 → 12.53 ms`), NVN submit+present p50 `4.23 → 4.05 ms`.
- **Level streaming** (Sector 0 load-in, frames 5100–5700): deferring `gmem_map` rebuilds to `cb_seal()` cut `gmem_map` rebuilds `6,823 → 1,022` (`−85%`), transient allocations `8,217 → 1,252 MB` (`−7.0 GB`), residency commits `10,244 / 505.5 ms → 5,647 / 402.6 ms`, lifting streaming windows `19.1 → 22.7 fps` (F5400) and `10.6 → 11.3 fps` (F5700).

## Memory

- Title and load-in sit around 3.1–3.9 GB resident (~2.3–2.6 GB GPU allocated), peaking briefly around ~7.2–7.9 GB resident during Sector 0 streaming before settling at ~6.77 GB resident and ~4.14–4.16 GB GPU allocated (~3.68 GB residency set).
- Raising `DMSH_GMEM_MAP_ENTRIES` from 8,192 to 16,384 (`DMSH_GMEM_MAP_LOG2 = 14`) and `DMSH_GMEM_HINT_SHIFT` from 21 to 22 (`4 MiB` hint chunks), plus adding prefix-max-hi early exit (`g_pidx_maxhi`) in `pool_held_impl`, covers the 14,000+ pool registrations during Sector 0 streaming without overflowing `gmem_map`.

## Found on this game

- [Buffer textures across disjoint sparse-pool runs and unmapped heads](../../../docs/reference/nvn-objects.md#buffer-textures-across-disjoint-sparse-pool-runs-and-unmapped-heads): `MassiveEnvironment` stores LOD 0 geometry buffers (`NVN_TEXTURE_TARGET_BUFFER`) in disjoint mapped runs of `vp` sparse virtual pools; `tex_buffer` previously clamped `width` to the first run, dropping LOD 0 floors/rails/cliffs and popping rails during camera pans.
- [3D mesh-task draws and NVN2 mesh grid dimensions (`c0 + 0x8e0`)](../../../docs/reference/rendering.md#mesh-draws-with-no-task-shader-above-1024-workgroups): `DM_PRIM_MESH_TASKS_3D` direct/indirect draws and `DMSH_C0_MESH_DIM` (`0x8e0`) supply `{x, y, z}` grid counts via `mdx_mask` and `c0` slices.
- [Unreal Engine 4.26 Switch 2 `EShaderFrequency` numbering](../../../docs/reference/shaders.md#unreal-engine-54-shaders-for-the-switch-2): `shader_split.py` detects archives using UE4 with Mesh/Amplification before Hull/Domain (`0: vs, 1: ms, 2: ts, 3: hs, 4: ds, 5: ps, 6: gs, 7: cs`).
- [Raw global memory table capacity (`16,384` entries) and `pool_held_impl` prefix bound](../../../docs/reference/memory.md#raw-global-memory-16384-entries-and-pool_held_impl-prefix-max-bound): handles 14,000+ sparse/pool segments without `gmem_map` overflow or `O(N)` miss scans.
- [Single-tenant recycled placement heaps triggered mid-pass alias flushes](../../../docs/reference/frame-rate.md#single-tenant-recycled-placement-heaps-triggered-mid-pass-alias-flushes): eliminated 54.5 false mid-pass `ResourceAlias` barriers/frame across bloom and lighting/post render passes.
- [Lazy clears folded into the next pass](../../../docs/reference/rendering.md#lazy-clears-folded-into-the-next-pass): resolving `IMGU`/`IMGQ`/buffer-`IMGP` and deferring `unknown_tex` until after writable-attachment clear adoption folded all 7 G-buffer clears into the base pass (`−126.6 MB/frame` DRAM attachment traffic).
- [Mid-submission `gmem_map` rebuilds during level streaming](../../../docs/reference/frame-rate.md#mid-submission-gmem_map-rebuilds-during-level-streaming): cut streaming `gmem_map` rebuilds by 85% and transient table allocations by 7.0 GB over 600 frames.
- [Storage bounds in shaders whose bindings fit](../../../docs/reference/shaders.md#storage-bounds-in-shaders-whose-bindings-fit): extended `dm_sb_fits` to ordinary whole-pool `SBUFU`/`SBUFQ` bindings (6,111 shaders), automatically latching checked pipelines on sparse virtual pools.
- [Mesh shader extended OMAP attributes and per-primitive `ViewportMask` culling](../../../docs/reference/shaders.md#mesh-shader-extended-omap-attributes-and-per-primitive-viewportmask-culling): full 240-bit SPH OMAP scan (`0x32..0x4f`) and `ViewportMask == 0u` degenerate-vertex culling fixed Sector 0 outdoor CSM shadows.
- [Partial `nvnMemoryPoolMapVirtual` unmaps falsely evicted retired sparse `TARGET_BUFFER` descriptors](../../../docs/reference/nvn-objects.md#partial-nvnmemorypoolmapvirtual-unmaps-falsely-evicted-retired-sparse-target_buffer-descriptors): eliminated vanishing building shells, 15–30 frame bright/dark doorway flicker, and `target 10` dummy-buffer reads (`327 → 0`).
- [Shader-code pools wired by the raw pool table](../../../docs/reference/memory.md#shader-code-pools-wired-by-the-raw-pool-table): replacing the flag-only `SHADER_CODE` filter with `nvnProgramSetShaders`-driven exclusion admitted UE 4.26's `0x64` GI probe pools into `gmem_map`, fixing the milky cyan-white volumetric fog inside the Sector 0 reactor catwalk (`luma 177 → 29`).
- [Resident `gmem_map` table recycling, bounded nested compute loops, and hoisted `dm_pool_read_1d` reads](../../../docs/reference/frame-rate.md#resident-gmem_map-table-recycling-bounded-nested-compute-loops-and-hoisted-dm_pool_read_1d-reads): eliminated `~3.4 GB` of streaming `gmem_map_ex` buffer churn (walking submit p95 `13.70 → 6.54 ms`), cut GI compute shader `854568256b17605c` from `4.68 / 6.30 ms` to `3.04–3.17 / 3.15 ms` and `ad067412b6d5d656` from `4.04–4.17` to `3.72–3.74 ms`, and lowered settled catwalk GPU p50 `20.05 → 18.49 ms` / frame p50 `26.35 → 22.15 ms` (Apple M6, `DM_NVN_METALWA=1`).

## Open

- Areas beyond Sector 0, final Mac `.app` packaging, and iOS build/device testing remain unverified.
