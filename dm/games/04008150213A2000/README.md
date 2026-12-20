# Assassin's Creed Shadows (`04008150213A2000`)

A Switch 2 game: base `v0` (`1.0.21`), SDK `21.4.3` built for the Switch 2 (`Ounce`), NVN2. Ubisoft's Anvil engine (v42 `.forge` archives) with Havok, Wwise, Oodle, and DLSS. Modules `main` and `sdk`; `subsdk0` (`NintendoSDK_DLSS`) and `subsdk1` (C / libc) are not loaded. It boots and runs on the Mac through initial setup, offline mode, the Animus Hub (Yasuke), and the opening Kyoto 3D sequence (*Arrival at Honnoji*) with no game-specific patches. Final Mac `.app` / iOS `.ipa` bundles and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool; `main` never sets a heap and maps virtual address memory itself (Mac uses the 128 GB Switch 2 virtual reservation; guest alias regions reach +39.51 GB in Kyoto) |
| `sys_resource 0x2800000` | `game.tsv` | the NPDM declares 40 MB of system resource, enabling virtual address memory |
| `modules main sdk` | `game.tsv` | `main` takes nothing from `subsdk0`–`subsdk1` that the host does not supply |
| `romfs_marker DataOunce_Japan_ext.forge`, `zip_store .bin:.forge:.nro:.otf:.ttf:.webm:.metallib` | `game.tsv` | RomFS holds Anvil v42 `.forge` archives and `/ShaderData.bin` |
| `shader_groups /ShaderData.bin=sbin /DataOunce_=forge` | `game.tsv` | shaders live in [Anvil v42 `.forge` archives and `/ShaderData.bin` (`SBIN` v0x71)](../../../docs/reference/shaders.md#anvil-v42-forge-archives-and-shaderdatabin-sbin-v0x71) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |
| `fps_target 60` | `game.tsv` | unlocks Anvil's 30 fps `FrameRateTarget` and `< 40 fps` mode flag via [Ubisoft Anvil's `FrameRateTarget` and low-FPS mode flag](../../../docs/reference/frame-rate.md#ubisoft-anvils-frameratetarget-and-low-fps-mode-flag) (`DM_FPS_TARGET=30` restores 30 fps) |

[`shader_seen.tsv`](shader_seen.tsv) lists the 5,088 shaders exercised through boot, Animus Hub, and Kyoto (*Arrival at Honnoji*) for partial Mac builds (`--seen-shaders`).

## Shaders

31,459 distinct NVN2 shaders in `shader_map.tsv` extracted from `/ShaderData.bin` (`SBIN` v0x71) and Anvil v42 `*_nvn.forge` archives (type `0x7af98a66`, stored and Oodle-compressed), with 0 bad records. All 5,094 seen shaders translate and compile cleanly for Mac on chain `8542423a0236` (`3.2 GB` partial image, down `8.6%` from `3.5 GB`; 0 translation failures, 0 Metal compile failures, 0 undecoded bindings, 0 missing shaders at runtime).

## Found on this game

- [Anvil v42 `.forge` archives and `/ShaderData.bin` (`SBIN` v0x71)](../../../docs/reference/shaders.md#anvil-v42-forge-archives-and-shaderdatabin-sbin-v0x71) — v42 index-table parser with type-ID filtering (`0x7af98a66`) and `NVN2` single-stage shader extraction with scratch-size header.
- [Ampere `ULDG` (`0x8b8`), separate-sampler `ConstOffsets`/`TXQ`, and bindless 64-bit `SURED`](../../../docs/reference/shaders.md#ampere-uldg-0x8b8-separate-sampler-constoffsetstxq-and-bindless-64-bit-sured) — fixed all 127 shader translation failures (122 `0x8b8` `AUldg` with zero-out uniform predicate and `URd == URa`, separate-sampler `TexturePass` gathers/queries, and bindless `array<texture2d<ulong>, N>` `wide_atomics`).
- [Writable non-buffer bindless image-pool write tracking (`dm_pool_mark`)](../../../docs/reference/shaders.md#writable-non-buffer-bindless-image-pool-write-tracking-dm_pool_mark) — tracks exact GPU writes to `RGBA32UI`/`RG32UI` compressed-alias virtual-texture terrain atlases through untyped `FLOAT` `NVN_RB_IMGP` dispatches without copying all 4× `4224×4224` atlases on unrelated dispatches (20× faster Kyoto GPU compute while keeping full terrain textures).
- [NVN2 Ampere bindless UBO handles and `MultiDrawMeshTasks3DIndirect`](../../../docs/reference/nvn-objects.md#nvn2-ampere-bindless-ubo-handles-and-multidrawmeshtasks3dindirect) — packed Ampere uniform-buffer descriptor handles in `nvnDeviceGetUniformBufferHandle` (fixed solid white output) and implemented indirect multi-draw mesh-task entry points.
- [Bindless pool-table scaling, `OP_MULTI_DRAW` range prescan, tessellation scratch reuse, and `gmem_discover` caching](../../../docs/reference/frame-rate.md#bindless-pool-table-scaling-op_multi_draw-range-prescan-tessellation-scratch-reuse-and-gmem_discover-caching) — incremental `image_prepare_shader` / `tex_query_table` / `img_pool_ids` / `g_depth_tids`, incremental `MTLTextureTypeTextureBuffer` (`type 9`) spare-ring replay, `pool_table_give` finished-spare eviction priority, `mdx_mask_range` contiguous `OP_MULTI_DRAW` prescan, private reusable quantized `geo_big_take` tessellation scratch with per-instance splitting (`557 MB → 12 MB` shared per-frame arena), and `gmem_discover` range caching + read-only `NVN_RB_GMEM` fast path.
- [4-level page-table radix directory for raw global memory (`gmem_map`)](../../../docs/reference/shaders.md#4-level-page-table-radix-directory-for-raw-global-memory-gmem_map) — loop-free 4-level `(9+9+9+9)` radix walk in `GlobalToStorage.cs` + `nvn_mtl.m`, removing the 14-step binary search, 10-register 2-entry software cache, and `noinline` `dmsh_raw_find` stack spills (`2.7×` faster Animus Hub GPU, `3.5 → 3.2 GB` shader image).
- [Ubisoft Anvil's `FrameRateTarget` and low-FPS mode flag](../../../docs/reference/frame-rate.md#ubisoft-anvils-frameratetarget-and-low-fps-mode-flag) — structural engine-bound finder (`find_anvil_limiter` in `fps_target.py`) locating `FrameRateTarget` (2 float copies) and the `< 40 fps` mode flag with zero build IDs (`60.2 fps` boot/Hub entry; `DM_FPS_TARGET=30` verified at `30.2 fps`).
- [Submission-scoped registration floor, image-pool patch-log replay, and incremental image preparation](../../../docs/reference/frame-rate.md#submission-scoped-registration-floor-image-pool-patch-log-replay-and-incremental-image-preparation) — `mtl_sub_set_reg_gen` stops mid-submission pool-table fork storms from concurrent streaming registrations, `img_pool_gpu` replays into spares via `g_plog`, `fb_pool_depth` keeps copied tables across submissions (`g_tex_snap_gen`), `pool_seen_scan` scans 64-bit chunks sequentially, and `image_prepare_shader` handles `gws`/`sparse`/`REG_POOL`/`own_note(0)` incrementally (`3×–5.5×` lower `NVN submit+present` CPU, `9×–15×` lower residency commits).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts, splits (with the game's own Oodle decoder), builds shaders, and builds the Mac app. On first launch, dismiss the offline-login prompt (`A`), press `A` on the Animus Hub to access Shadows, and press `A` on Continue (*Arrival at Honnoji*).

**Measured on Apple M6 (16 GB unified memory, macOS 27.x, chain `8542423a0236`, headless Mac development host, `fps_target 60`, warm PSO archive, all 5,094 seen shaders, 0 missing shaders, 0 pipeline link errors, 0 OOMs):**
- **Boot / Online Service Error / Hub intro:** locked `60.2 fps` (up from `30.1 fps`), frame time `16.60 ms` p50, `NVN submit+present` `0.40–0.60 ms` p50, GPU `0.98 ms` p50, CPU power `0.65 W` (`10.9 mJ/frame`). With `DM_FPS_TARGET=30`, reverts cleanly to `30.2 fps` (`33.07 ms` p50).
- **Animus Hub (3D Yasuke scene):** `60.2 fps` on Hub entry (`16.58 ms` p50, `NVN submit+present 4.57 ms`, `GPU 10.04 ms`, `residency set 3.0 ms`) and `42.4–51.4 fps` in the full 3D Yasuke + cherry-blossom scene (`18.10–22.69 ms` p50, `NVN submit+present 8.26–8.63 ms`, GPU-bound at `17.87–22.74 ms` p50; up from `26.0–28.9 fps` at 30 fps lock and `3.9 fps` initially), resident `6.7–7.7 GB`, GPU allocated `3.2–3.5 GB`.
- **Animus loading corridor:** `46.7 fps` avg / `49.6 fps` median (`20.17–20.41 ms` p50, `NVN submit+present 8.98 ms`, GPU-bound at `20.51 ms` p50).
- **Kyoto (*Arrival at Honnoji*, textured virtual-texture terrain active):** `14.9 fps` avg / `17.0 fps` median (`58.78 ms` p50 frame time, `39.16 ms` p50 submit+present, `50.04 ms` p50 GPU, `699 ms` residency commits — nearly `2×` faster than `7.9 fps` steady / `104.7 ms` p50 on `ed3a1f20e0c7` and `15×` faster than `1.0 fps` initial), reaching Oda Nobunaga's arrival and Akechi Mitsuhide street dialogue (`6.5–9.2 fps`, GPU-bound at `55.6–56.2 ms` p50 with 103–108 load-all/store-all passes and `421 MB` load / `353 MB` store per frame); resident `10.9–12.2 GB`, GPU allocated `6.1–6.8 GB`, per-frame shared arena `12 MB`.

## Open

- **Kyoto frame rate and memory:** outdoor Kyoto scenes remain GPU-bound on Apple M6 (`50–56 ms` p50 GPU, `~15–17 fps` in vistas and `~7–9 fps` in dense street close-ups, `10.9–12.2 GB` resident on 16 GB) due to 87–108 load-all/store-all render passes and `~420 MB/frame` attachment bandwidth.
- **Extended gameplay and final app packaging:** only the Animus Hub, Animus corridor, and opening Kyoto sequence (*Arrival at Honnoji* through Akechi Mitsuhide's street scene) were exercised on the Mac development host; final Mac `.app` / iOS `.ipa` builds were skipped per request.
- **iPhone/iPad:** not tested; guest virtual alias regions reach `+39.51 GB` and Mac resident memory reaches `10.9–12.2 GB` in Kyoto (above current iOS memory limits).
