# Star Wars Outlaws (`0400FED0215A4000`)

A Switch 2 game: base `v0` (`1.0.6`), SDK `20.5.15` built for the Switch 2 (`Ounce`), NVN2. Ubisoft Massive's Snowdrop engine with Wwise, Havok, Oodle, DLSS, and ray-tracing acceleration structures. Modules `main` and `sdk`; `subsdk0`–`subsdk3` (C / libc) are not loaded. It boots and runs on the Mac through initial setup, offline mode, the real-time 3D title screen, Main Menu, and the New Game / opening 3D sequence (Canto Bight / Sliro's banquet) with no game-specific patches. Final Mac `.app` / iOS `.ipa` bundles and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x140000000`, `mem_alias 0x110000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool; `main` sets a 0.25 GB heap and maps virtual address memory itself (Mac uses the 128 GB Switch 2 virtual reservation; guest alias regions reach +23.57 GB) |
| `sys_resource 0x4000000` | `game.tsv` | the NPDM declares 64 MB of system resource, enabling virtual address memory |
| `modules main sdk` | `game.tsv` | `main` takes nothing from `subsdk0`–`subsdk3` that the host does not supply |
| `romfs_marker helix/sdf/ounce/data/sdf-A-0017.sdfdata`, `zip_store .sdfdata:.sdftoc:.sym:.metallib` | `game.tsv` | RomFS holds Snowdrop v43 `WEST` `.sdftoc` / `BERG` `.sdfdata` archives and `/Helix_Ounce_Retail.sym` |
| `shader_groups /helix/=helix` | `game.tsv` | shaders live in [Snowdrop v43 `WEST` `.sdftoc` archives and NVN2 `.mcache` caches](../../../docs/reference/shaders.md#snowdrop-v43-west-sdftoc-archives-and-nvn2-mcache-caches) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

[`pso_manifest.tsv`](pso_manifest.tsv.gz) seeds pipeline prewarm from 1.0.6 captures.

## Shaders

29,666 distinct NVN2 shaders in `shader_map.tsv` (23,382 vertex, 3,301 pixel, 2,983 compute; 2-shader pixel input cover for single-stage vertex padding) extracted from 50,571 `.mcache` records in the Snowdrop v43 `WEST`/`BERG` archives (stored and Oodle-compressed). Across all 29,666 shaders, 29,516 contain no unsupported Ampere opcodes; 150 compute shaders use NVIDIA Ampere hardware TTU inline ray-query opcodes (`0x3d0`, `0x9d4`, `0x3d1`, `0x3d3`, `0x3d2`, `0x348`) and currently fail translation (25 of the 5,971 shaders exercised across boot, title, menu, and opening 3D scenes; all other 5,946 build cleanly for Mac with 0 Metal compile failures on chain `a0163a737af6`).

## Found on this game

- [Snowdrop v43 `WEST` `.sdftoc` archives and NVN2 `.mcache` caches](../../../docs/reference/shaders.md#snowdrop-v43-west-sdftoc-archives-and-nvn2-mcache-caches) — radix-tree `.sdftoc` parsing, stored/Oodle `.mcache` decoding, NVN2 control-section support, and `#SNOWDROP@` `SINGLE_STAGE` cover pairing.
- [4-bit bitreverse on a uniform word fails AGX GlobalISel](../../../docs/reference/shaders.md#4-bit-bitreverse-on-a-uniform-word-fails-agx-globalisel) — `dm_uword` wrapping in `dmsh_rewrite.py` fixed `MTLCompilerService` crashes on `1d280fb0aa379a96_b` and `a097d89e9da3b6ef_b`.
- [Temporary format view freed before Metal 4 render pass ended in `clear_tex`](../../../docs/reference/rendering.md#temporary-format-view-freed-before-metal-4-render-pass-ended-in-clear_tex) — fixed `SIGSEGV` in `AGX::Framebuffer::isFastClearToBlackEOT2Allowed()` under `DM_NVN_ENC_THREAD=1`, plus equal-texel-size format-view reinterpretation in `copy_t2t_enc`.
- [NVN2 acceleration-structure transforms, vertex formats, flags, postbuild reports, and shrunk `guestSize` tracking](../../../docs/reference/nvn-objects.md#nvn2-acceleration-structure-transforms-vertex-formats-flags-postbuild-reports-and-shrunk-guestsize-tracking) — row-major 3×4 `triangles.transform`, all 14 Metal AS vertex formats (`RGB10A2` = `0x3d`, etc.), flags `0x3f`, postbuild report `type == 0` without `ALLOW_COMPACTION`, empty TLAS on Metal 3/4, and separate `guestSize` tracking preventing false eviction of adjacent sub-allocated compacted BLASes.
- [NVN2 fast-clear index registration, DLSS `GetMaxEvaluationEntries`, and `DirtyTileMap` commands](../../../docs/reference/nvn-objects.md#nvn2-fast-clear-index-registration-dlss-getmaxevaluationentries-and-dirtytilemap-commands) — 5 fast-clear index hints, `nvnDlssNetworkBuilderGetMaxEvaluationEntries`, and 15 `DirtyTileMap` APIs.

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts, splits (with the game's own Oodle decoder), builds shaders, and builds the Mac app. On first launch, dismiss the offline-login prompt (`A`) and hold `A` on the initial settings screen (saved automatically; skipped on later boots).

**Measured on Apple M6 (macOS 27.x, Metal `32023.928`, chain `a0163a737af6`, headless Mac development host, 5,946 compiled shaders, 0 pipeline link errors):**
- **Title screen / Main Menu:** locked `60.0 fps` — frame time p50 `16.65–16.70 ms` (p95 `18.32–19.10 ms`), NVN submit+present CPU p50 `2.13–2.35 ms`, GPU p50 `6.67–7.36 ms`, resident `~5.4–5.6 GB`, GPU allocated `~3.5–3.7 GB`.
- **Opening 3D sequence (New Game / Canto Bight banquet):** locked `30.0 fps` (Switch 2's 30 fps target) — frame time p50 `33.33–33.37 ms` (p95 `36.10–36.59 ms`), NVN submit+present CPU p50 `7.78–10.64 ms`, GPU p50 `12.08–22.09 ms`, resident `~10.7 GB`, GPU allocated `~7.3 GB`.

## Open

- **Ampere TTU inline `RayQuery` compute shaders:** 150 of 29,666 shaders (25 seen in boot/menu/opening) use hardware TTU opcodes (`0x3d0`, `0x9d4`, `0x3d1`, `0x3d3`, `0x3d2`, `0x348`) not yet implemented in `dmsh_xlate`. The opening 3D scene renders cleanly with direct lighting, characters, depth of field, and UI; ray-traced lighting/reflections that depend on those compute shaders are skipped until Ampere TTU translation is added.
- **Extended gameplay and final app packaging:** only the opening 3D sequence was exercised on the Mac development host; final Mac `.app` / iOS `.ipa` builds were not run.
- **iPhone/iPad:** not tested; guest virtual alias regions reach +23.57 GB and Mac resident memory reaches ~10.8 GB in 3D scenes (above iOS memory limits).
