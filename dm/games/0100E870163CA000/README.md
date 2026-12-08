# Batman: Arkham Asylum (`0100E870163CA000`)

Update 1.0.1 (`v65536`) over the base game, SDK 14.3.0 (the same `sdk` build as [Batman: Arkham Knight](../0100ACD0163D0000/README.md), `2aef2cff…`), Rocksteady's Unreal Engine 3 (package version `0x243`, licensee `0x15`, Oodle-compressed `.xxx` chunks) with FMOD audio, Scaleform menus and Bink movies (`.bik`), NVN. Modules `main` and `sdk`. RomFS is 2,822 files: 2,674 cooked UE3 packages (`BmGame/CookedSwitch/*.xxx`), `Textures.tfc`, `GlobalShaderCache-Switch.bin`, `Coalesced_<language>.bin` configurations and 42 Bink movies.

Playable on the Mac: two independent bring-ups verified boot and gameplay on 1.0.1 (PR #3338: 147 s headless run drawing 13,200 frames at 8.48 ms p50 frame time / 3.98 ms p50 GPU time with zero missing shader keys, plus a 405 s session of 40,678 frames; PR #3271: 40 minutes from a new game through the intake, first fights and Detective Mode on an M4). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| Compact UE3 shader records | `dm/gfx/tools/shader_split.py` `ue3_compact_shaders` | the title stores no 0x880-byte NVN control sections on disk; see [Files and shaders](#files-and-shaders) |
| a 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | `main` sets a heap of at most the pool − 64 MB, a 3,328 MB heap region ([memory.md](../../../docs/reference/memory.md)); the survey's values, not yet pushed to a failing allocation |
| `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares 0 MB of system resource (`IsVirtualAddressMemoryEnabled` is false) |
| `modules main sdk` | [`game.tsv`](game.tsv) | every module `main` imports from |
| `depth_mode zero` | [`game.tsv`](game.tsv) | the game selects near-zero NVN depth (`nvnDeviceSetDepthMode` near = 0 at boot), so offline pipeline bases use `main0_z` |
| `tex_flush_upload on`, `tex_dirty_upload on` | [`game.tsv`](game.tsv) | the engine writes into texture storage from the CPU without flushing: a 405 s session (40,678 frames) counted 234,144 CPU writes into texture storage against 485 re-uploads and 279,046 write-protection faults; with them off, a HUD sprite above an attacking enemy kept stale pool contents. `tex_dirty_upload` needs `tex_flush_upload` on |
| 60 fps ceiling and one frame per display tick | [`ue3_defaults.tsv`](ue3_defaults.tsv), [`game.tsv`](game.tsv) | the port has a UE3 tick ceiling and an NVN present interval of 2. See [Frame rate](#frame-rate) |

No game-specific rewriter patch and no host row: `sdk` build `2aef2cff…` takes the SDK-wide rules in `dm/tools/sdk_patches.py`.

## Frame rate

UE3 reads `Engine.GameEngine` in `Switch-BmEngine.ini` from its localized `Coalesced_*.bin` archives. With `bSmoothFrameRate=TRUE`, `MaxSmoothedFrameRate=30` caps the engine tick. The port also initializes its NVN window with interval 2 (`main+0xac0db4` and `main+0xac1684` on 1.0.1). Display pacing alone left the frontend at about 30 fps.

The NSP packer stages a RomFS image with `MaxSmoothedFrameRate=60`. `ue3_defaults.py` finds the field by INI, section and key. It found the same setting in all ten language archives of both 1.0.0 and 1.0.1, even though the archives differ across versions. `present_interval display` lets NVN show one frame per display tick despite the port's hardcoded interval. Startup Bink movies keep their own cadence.

On an Apple M6 Mac mini (macOS 27.2.1, 1.0.1, 1920×1080 game output in a window), the rendered menus went from 29.8 to 59.2 fps and frame time p50 went from 33.53 to 16.87 ms. Both runs used the complete Mac shader library. After the Batmobile and warden movies, standing in the live intake scene with the 60 fps build rendered 592 frames in 10 s, with frame time p50 16.86 ms and p95 17.32 ms. The display link took 300 frames per 303–304 ticks in that scene. 1.0.0 was checked offline and iOS is untested.

## Files and shaders

- **Resolved: the shader split found no shaders.** This title stores no NVN control sections on disk; each shader is a compact record `{u32 region_len, u32 meta_len (< 0x880), u32 0, region, meta}` whose 0x880-byte control section and aligned code area the game's loader (`main+0xcc6194`) builds from a fixed template and up to 0x40 bytes of metadata, including inline two-module VertexA+VertexB vertex programs listed at control `+0x748`. `shader_split.py` (`ue3_compact_shaders` / `ue3_compact_build`) reconstructs them at build time into the working profile's generated tables ([Unreal Engine 3 compact records without stored NVN control sections](../../../docs/reference/shaders.md#unreal-engine-3-compact-records-without-stored-nvn-control-sections)).
- **31,263 shaders** (26,950 pixel, 4,313 vertex including 786 two-module VertexA+VertexB programs) across `GlobalShaderCache-Switch.bin` and the cooked `.xxx` packages. 70 runtime shader pairs dumped via `DM_NVN_SHDUMP` (including three two-module programs) matched byte for byte, and the loader-accurate reader also recovers the 2 pixel shaders (`8a3000a86b82578c` in `Admin_A_CH56_Plants.xxx` and `07d265d3dfda0e3d` in `GlobalShaderCache-Switch.bin`) that fixed-`0x28`/fixed-`0x100` assumptions missed.

## Found on this game

- Compact UE3 shader records without stored NVN control sections, including inline two-module VertexA+VertexB programs: [Unreal Engine 3 compact records without stored NVN control sections](../../../docs/reference/shaders.md#unreal-engine-3-compact-records-without-stored-nvn-control-sections).

## Open

- **No IPA has been run and iOS is untested.** All testing so far is on macOS.
- **Combined profile validation:** `depth_mode zero` (verified in PR #3271) and `tex_flush_upload` / `tex_dirty_upload` (verified in PR #3338) have not yet been re-tested together with the `c6a187a50` compact reader on a fresh Mac pack.
- The 786 two-module vertex programs are generated into the shader library, though PR #3338's recorded route had not yet exercised one at draw time.
- The pipeline prewarm list `pso_manifest.tsv` is empty (first visits to new areas compile pipelines on demand).
- The memory keys are the survey's values (runs settled around 2.1–2.8 GB resident) and have not been pushed to a failing allocation.
