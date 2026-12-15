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

## Memory

- Title and load-in sit around 3.1–3.9 GB resident (~2.3–2.6 GB GPU allocated), peaking briefly around ~7.2–7.9 GB resident during Sector 0 streaming before settling at ~6.77 GB resident and ~4.14–4.16 GB GPU allocated (~3.68 GB residency set).
- Raising `DMSH_GMEM_MAP_ENTRIES` from 8,192 to 16,384 (`DMSH_GMEM_MAP_LOG2 = 14`) and `DMSH_GMEM_HINT_SHIFT` from 21 to 22 (`4 MiB` hint chunks), plus adding prefix-max-hi early exit (`g_pidx_maxhi`) in `pool_held_impl`, covers the 14,000+ pool registrations during Sector 0 streaming without overflowing `gmem_map`.

## Found on this game

- [Buffer textures across disjoint sparse-pool runs and unmapped heads](../../../docs/reference/nvn-objects.md#buffer-textures-across-disjoint-sparse-pool-runs-and-unmapped-heads): `MassiveEnvironment` stores LOD 0 geometry buffers (`NVN_TEXTURE_TARGET_BUFFER`) in disjoint mapped runs of `vp` sparse virtual pools; `tex_buffer` previously clamped `width` to the first run, dropping LOD 0 floors/rails/cliffs and popping rails during camera pans.
- [3D mesh-task draws and NVN2 mesh grid dimensions (`c0 + 0x8e0`)](../../../docs/reference/rendering.md#mesh-draws-with-no-task-shader-above-1024-workgroups): `DM_PRIM_MESH_TASKS_3D` direct/indirect draws and `DMSH_C0_MESH_DIM` (`0x8e0`) supply `{x, y, z}` grid counts via `mdx_mask` and `c0` slices.
- [Unreal Engine 4.26 Switch 2 `EShaderFrequency` numbering](../../../docs/reference/shaders.md#unreal-engine-54-shaders-for-the-switch-2): `shader_split.py` detects archives using UE4 with Mesh/Amplification before Hull/Domain (`0: vs, 1: ms, 2: ts, 3: hs, 4: ds, 5: ps, 6: gs, 7: cs`).
- [Raw global memory table capacity (`16,384` entries) and `pool_held_impl` prefix bound](../../../docs/reference/memory.md#raw-global-memory-16384-entries-and-pool_held_impl-prefix-max-bound): handles 14,000+ sparse/pool segments without `gmem_map` overflow or `O(N)` miss scans.

## Open

- Areas beyond Sector 0, final Mac `.app` packaging, and iOS build/device testing remain unverified.
