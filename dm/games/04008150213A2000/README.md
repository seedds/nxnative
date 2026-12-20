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

[`shader_seen.tsv`](shader_seen.tsv) lists the 5,088 shaders exercised through boot, Animus Hub, and Kyoto (*Arrival at Honnoji*) for partial Mac builds (`--seen-shaders`).

## Shaders

31,459 distinct NVN2 shaders in `shader_map.tsv` extracted from `/ShaderData.bin` (`SBIN` v0x71) and Anvil v42 `*_nvn.forge` archives (type `0x7af98a66`, stored and Oodle-compressed), with 0 bad records. All 5,088 seen shaders translate and compile cleanly for Mac on chain `ed3a1f20e0c7` (0 translation failures, 0 Metal compile failures, 0 undecoded bindings, 0 missing shaders at runtime).

## Found on this game

- [Anvil v42 `.forge` archives and `/ShaderData.bin` (`SBIN` v0x71)](../../../docs/reference/shaders.md#anvil-v42-forge-archives-and-shaderdatabin-sbin-v0x71) — v42 index-table parser with type-ID filtering (`0x7af98a66`) and `NVN2` single-stage shader extraction with scratch-size header.
- [Ampere `ULDG` (`0x8b8`), separate-sampler `ConstOffsets`/`TXQ`, and bindless 64-bit `SURED`](../../../docs/reference/shaders.md#ampere-uldg-0x8b8-separate-sampler-constoffsetstxq-and-bindless-64-bit-sured) — fixed all 127 shader translation failures (122 `0x8b8` `AUldg` with zero-out uniform predicate and `URd == URa`, separate-sampler `TexturePass` gathers/queries, and bindless `array<texture2d<ulong>, N>` `wide_atomics`).
- [Writable non-buffer bindless image-pool write tracking (`dm_pool_mark`)](../../../docs/reference/shaders.md#writable-non-buffer-bindless-image-pool-write-tracking-dm_pool_mark) — tracks exact GPU writes to `RGBA32UI`/`RG32UI` compressed-alias virtual-texture terrain atlases through untyped `FLOAT` `NVN_RB_IMGP` dispatches without copying all 4× `4224×4224` atlases on unrelated dispatches (20× faster Kyoto GPU compute while keeping full terrain textures).
- [NVN2 Ampere bindless UBO handles and `MultiDrawMeshTasks3DIndirect`](../../../docs/reference/nvn-objects.md#nvn2-ampere-bindless-ubo-handles-and-multidrawmeshtasks3dindirect) — packed Ampere uniform-buffer descriptor handles in `nvnDeviceGetUniformBufferHandle` (fixed solid white output) and implemented indirect multi-draw mesh-task entry points.
- [Bindless pool-table scaling, `OP_MULTI_DRAW` range prescan, tessellation scratch reuse, and `gmem_discover` caching](../../../docs/reference/frame-rate.md#bindless-pool-table-scaling-op_multi_draw-range-prescan-tessellation-scratch-reuse-and-gmem_discover-caching) — incremental `image_prepare_shader` / `tex_query_table` / `img_pool_ids` / `g_depth_tids`, incremental `MTLTextureTypeTextureBuffer` (`type 9`) spare-ring replay, `pool_table_give` finished-spare eviction priority, `mdx_mask_range` contiguous `OP_MULTI_DRAW` prescan, private reusable quantized `geo_big_take` tessellation scratch with per-instance splitting (`557 MB → 12 MB` shared per-frame arena), and `gmem_discover` range caching + read-only `NVN_RB_GMEM` fast path.

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts, splits (with the game's own Oodle decoder), builds shaders, and builds the Mac app. On first launch, dismiss the offline-login prompt (`A`), press `A` on the Animus Hub to access Shadows, and press `A` on Continue (*Arrival at Honnoji*).

**Measured on Apple M6 (16 GB unified memory, macOS 27.x, chain `ed3a1f20e0c7`, headless Mac development host, all 5,088 seen shaders, 0 missing shaders, 0 pipeline link errors, 0 OOMs):**
- **Boot / Online Service Error / Hub intro:** locked `30.1 fps` (Switch 2's 30 fps target), GPU render `5.5–6.5 ms` + compute/copy `4.3–4.6 ms`, CPU power `3.07–3.78 W` (`102–126 mJ/frame`).
- **Animus Hub (3D Yasuke scene):** `26.0–28.9 fps` (up from `3.9 fps` before host optimizations), GPU compute/copy `4.0–5.9 ms`, CPU power `5.14–5.34 W`, resident `5.0–7.6 GB`, GPU allocated `2.5–3.4 GB`.
- **Kyoto (*Arrival at Honnoji*, textured virtual-texture terrain active):** `7.9 fps` steady / `16.1 fps` opening vista on warm PSO cache (`104.7 ms` p50 frame time, `58.6 ms` p50 GPU on `45a9c2e6367d`, up from `0.8–1.0 fps` with `317–508 ms` GPU compute); on `ed3a1f20e0c7` with `dm_pool_mark` terrain write tracking active, GPU compute/copy stays `18.8–29.9 ms` (`45.3–65.4 ms` render in outdoor vistas, `178.4 ms` render in dense street close-ups), resident `~10.9 GB`, GPU allocated `6.0–6.8 GB`, per-frame shared arena `12 MB` (down from `557 MB`).

## Open

- **Kyoto frame rate and memory:** outdoor Kyoto scenes remain heavy on Apple M6 (`~8–16 fps`, `~10.9 GB` resident, `6.0–6.8 GB` GPU allocated) due to large render-pass counts (148–283 passes/frame) and world streaming; further render-pass / CPU submission work is separate.
- **Extended gameplay and final app packaging:** only the Animus Hub and opening Kyoto cutscene (*Arrival at Honnoji*) were exercised on the Mac development host; final Mac `.app` / iOS `.ipa` builds were skipped per request.
- **iPhone/iPad:** not tested; guest virtual alias regions reach `+39.51 GB` and Mac resident memory reaches `~10.9 GB` in Kyoto (above current iOS memory limits).
