# Fallout 4 Anniversary Edition (`0400B7A02454A000`)

Switch 2, v1.11.290.0 from the supplied NUP's `v0` record. Bethesda's Creation Engine uses Havok, Bink 2 movies, and NVN2 on Nintendo SDK 20.5.17 (`Ounce`). The host loads `main` and `sdk` and supplies the C / C++ imports that would come from `subsdk0` and `subsdk1`. The [profile](game.tsv) uses the shared host and rewriter with no game-specific code patches.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | The host supplies the C / libc and C++ imports `main` takes from `subsdk0` and `subsdk1`. |
| `mem_reserve 0x628000000`, `mem_alias 0x600000000`, `mem_stack 0x10000000` | The game maps its own virtual address memory (`main` never calls `SetHeapSize`). Startup and opening Sanctuary Hills gameplay reserve through alias `+22.56 GiB`, fitting inside a 24 GiB alias region (on Mac, the host provides a 128 GiB alias region). |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | The Switch 2 application pool is 9 GiB. The NPDM declares 16 MiB of system resource and enables virtual address memory. |
| `romfs_marker Data/Fallout4.esm`, `zip_store .ba2:.bk2:.cdx:.esm:.psg:.metallib`, `shader_groups /Data/=data` | Shaders are Creation Engine NVN2 FXP records inside `Data/Fallout4 - Shaders.ba2` (1,767 shaders) plus 297 standalone records embedded in `main`. |
| `depth_mode zero` | The game selects near = 0 through `nvnDeviceSetDepthMode` at initialization, so offline pipeline bases use the same depth mode. |

## Mac validation

Tested on an Apple M6 Mac (macOS 27.3, Xcode 27.3 / Apple metal 32023.928) with the Mac development host (`dmhost`) at a 2560×1440 drawable and the Metal performance HUD enabled.

- **Shaders and pipelines:** `shader_split.py` extracted all 2,064 shaders (567 vertex, 1,384 pixel, 96 compute, 14 domain, 3 hull; 1,767 from `Data/Fallout4 - Shaders.ba2` and 297 from `main`). All 2,064 compiled cleanly on chain `639cc368a284` with 0 failures and 0 losses. Prewarming `pso_manifest.tsv.gz` compiled 904 render pipeline bases and 34 compute pipelines in 4.4 s with 0 failures; runtime runs reported 0 missing shader loads.
- **Navigation and save loading:** From a fresh save, press A at the Bethesda intro / "Press any button to start", select **NEW**, confirm, and skip the intro movie (`+`) to reach the character-creation mirror in Sanctuary Hills. With a saved game, `DM_KEYS=14:A,20:A,25:A` enters the main menu, selects **CONTINUE**, confirms, and loads cleanly into the Sanctuary Hills autosave.
- **Frame rate:** The game runs natively at 60 fps with no frame-rate patch. On Apple M6 at 2560×1440:
  - Title and main menu: **60.0 fps** (frame time p50 16.66–16.68 ms, GPU p50 0.56–1.82 ms).
  - First-person Sanctuary Hills gameplay (standing in the pre-war house): **59.2–60.0 fps** across steady 300-frame windows (60.0, 59.2, 60.0, 60.0, 59.3 fps), frame time p50 **16.66–16.69 ms**, p95 **17.08–17.34 ms**, GPU p50 **8.94–10.11 ms**.
- **Memory and audio:** In-game `phys_footprint` held steady at **5.21–5.27 GiB** (`metal_alloc` 1.83 GiB) with no upward growth; alias reservations reached `+22.56 GiB`. Audio rendered non-silent frames (185 of 200 frames non-silent on renderer 1).

## Found on this game

- [Creation Engine FXP shaders in BSA archives](../../../docs/reference/shaders.md#creation-engine-fxp-shaders-in-bsa-archives): all 2,064 NVN2 shaders (1,767 in `Data/Fallout4 - Shaders.ba2` and 297 in `main`) extract and compile through the shared Creation Engine reader.
- [Texture copy views honor format overrides](../../../docs/reference/rendering.md#texture-copy-views-honor-format-overrides): face textures composed into `RGBA8` targets and copied into `RGBA8_SRGB` through an `RGBA8` destination view (`dv.set_format = 1`) were double-gamma-encoded when `copy_t2t_enc` ignored view format overrides, washing out faces; honoring `sv`/`dv` format overrides fixes face skin tones with zero `PixelFormatView` upgrades.
- [Early fragment tests from the control section](../../../docs/reference/shaders.md#early-fragment-tests-from-the-control-section): G-buffer hair pixel shader `638c4ddd089f2096` sets `+0x5b` and discards cut-out hair-card pixels while writing depth and stencil ahead of the inner hair layer and head; keeping colour-writing pixel killers without stores late on `main0` (with `main0_early` for read-only depth) fixes the hair streaks at the character-creation mirror (51 of 2,064 shaders changed).

## Open

- **Runtime `[RED]` lines (no crash or visible failure in checked scenes):**
  - `nvnDeviceGetInteger item 0x7d` (`main+0xea03e8`, read alongside `0x67`) is an NVN2 runtime GPU query currently returning 0.
  - `texture type mismatch` on `e86d8342b7de3dd5_b` (slot 130 declared `texture2d_ms<float>` using `gl_SampleID`, bound to a 1-sample `NVN_TEXTURE_TARGET_2D` `Depth32Float_Stencil8` texture once per frame).
  - One transitional DLSS call (`2560x1440 → 1920x1080`, 0.75× scale outside MetalFX's 1.0–3.0× range) fell back to bilinear scaling cleanly.
- Later gameplay (exiting the house, Vault 111, Commonwealth), final Mac app / iOS IPA packaging, and on-device iOS validation remain open.
