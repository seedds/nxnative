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

29,666 distinct NVN2 shaders in `shader_map.tsv` (23,382 vertex, 3,301 pixel, 2,983 compute; 2-shader pixel input cover for single-stage vertex padding) extracted from 50,571 `.mcache` records in the Snowdrop v43 `WEST`/`BERG` archives (stored and Oodle-compressed). All 150 Ampere hardware TTU inline `RayQuery` compute shaders (68×1 AS, 78×2 AS, 4×13 AS) translate and compile cleanly on chain `de9fa25c6c23` (150/150 ok, 0 undecoded bindings), and all 5,971 shaders exercised across boot, title, menu, and opening 3D scenes build cleanly for Mac with 0 Metal compile failures.

## Found on this game

- [Snowdrop v43 `WEST` `.sdftoc` archives and NVN2 `.mcache` caches](../../../docs/reference/shaders.md#snowdrop-v43-west-sdftoc-archives-and-nvn2-mcache-caches) — radix-tree `.sdftoc` parsing, stored/Oodle `.mcache` decoding, NVN2 control-section support, and `#SNOWDROP@` `SINGLE_STAGE` cover pairing.
- [4-bit bitreverse on a uniform word fails AGX GlobalISel](../../../docs/reference/shaders.md#4-bit-bitreverse-on-a-uniform-word-fails-agx-globalisel) — `dm_uword` wrapping in `dmsh_rewrite.py` fixed `MTLCompilerService` crashes on `1d280fb0aa379a96_b` and `a097d89e9da3b6ef_b`.
- [Ampere hardware TTU inline RayQuery opcodes (`0x3d0`–`0x3d3`, `0x9d4`, `0x348`)](../../../docs/reference/shaders.md#ampere-hardware-ttu-inline-rayquery-opcodes-0x3d00x3d3-0x9d4-0x348) — translated all 150 TTU inline `RayQuery` compute shaders (including `0x280` position fetch and multi-AS dispatch), wired `NVN_RB_AS` / `c0[0x900]` bindings, and populated guest TLAS (`O2W`/`W2O`) and BLAS baked triangle-vertex metadata.
- [Temporary format view freed before Metal 4 render pass ended in `clear_tex`](../../../docs/reference/rendering.md#temporary-format-view-freed-before-metal-4-render-pass-ended-in-clear_tex) — fixed `SIGSEGV` in `AGX::Framebuffer::isFastClearToBlackEOT2Allowed()` under `DM_NVN_ENC_THREAD=1`, plus equal-texel-size format-view reinterpretation in `copy_t2t_enc`.
- [NVN2 acceleration-structure transforms, vertex formats, flags, postbuild reports, and shrunk `guestSize` tracking](../../../docs/reference/nvn-objects.md#nvn2-acceleration-structure-transforms-vertex-formats-flags-postbuild-reports-and-shrunk-guestsize-tracking) — row-major 3×4 `triangles.transform`, all 14 Metal AS vertex formats (`RGB10A2` = `0x3d`, etc.), flags `0x3f`, postbuild report `type == 0` without `ALLOW_COMPACTION`, empty TLAS on Metal 3/4, and separate `guestSize` tracking preventing false eviction of adjacent sub-allocated compacted BLASes.
- [NVN2 fast-clear index registration, DLSS `GetMaxEvaluationEntries`, and `DirtyTileMap` commands](../../../docs/reference/nvn-objects.md#nvn2-fast-clear-index-registration-dlss-getmaxevaluationentries-and-dirtytilemap-commands) — 5 fast-clear index hints, `nvnDlssNetworkBuilderGetMaxEvaluationEntries`, and 15 `DirtyTileMap` APIs.
- [Overwritten dynamic-resolution render targets outrunning `tu_pass` and `mem_trim`](../../../docs/reference/memory.md#overwritten-dynamic-resolution-render-targets-outrunning-tu_pass-and-mem_trim) — residency-budget `mem_trim` / `tu_tick` dead-target eviction (including live overwritten `IMAGE`/non-`COMPRESSIBLE` `rh_fits` targets when no bindless image pool is active), `defer_fence_now` + `mem_trim_reclaim` + critical in-flight GPU drain, 85% hysteresis + 85%→92% critical escalation, and `g_pm_skipped_since_tu` clearing ([GitHub issue #4328](https://github.com/seedds/nxnative/issues/4328); reporter retest pending).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts, splits (with the game's own Oodle decoder), builds shaders, and builds the Mac app. On first launch, dismiss the offline-login prompt (`A`) and hold `A` on the initial settings screen (saved automatically; skipped on later boots).

**Measured on Apple M6 (macOS 27.x, Metal `32023.928`, chain `de9fa25c6c23`, headless Mac development host, all 5,971 shaders including all 25 seen TTU RayQuery shaders, 0 pipeline link errors, 0 Metal/AS errors):**
- **Title screen / Main Menu:** locked `60.0 fps` — frame time p50 `16.66–16.73 ms` (p95 `18.15–19.07 ms`), NVN submit+present CPU p50 `2.37–2.49 ms`, GPU p50 `6.64–9.05 ms`, resident `~5.7 GB`, GPU allocated `~4.0 GB`.
- **Opening 3D sequence (New Game / Canto Bight banquet):** locked `30.0 fps` (`29.8–30.0 fps`, Switch 2's 30 fps target) — frame time p50 `33.04–33.11 ms` (p95 `40.84–44.34 ms`), NVN submit+present CPU p50 `11.34–12.68 ms`, GPU p50 `17.16–24.32 ms` (vs `12.08–22.09 ms` baseline without TTU on `a0163a737af6`), resident `~11.0–11.2 GB`, GPU allocated `~7.4–7.6 GB`.

## Open

- **Extended gameplay and final app packaging:** only the opening 3D sequence was exercised on the Mac development host; final Mac `.app` / iOS `.ipa` builds were not run.
- **iPhone/iPad:** not tested; guest virtual alias regions reach +23.57 GB and Mac resident memory reaches ~10.8–11.3 GB in 3D scenes (above iOS memory limits).
