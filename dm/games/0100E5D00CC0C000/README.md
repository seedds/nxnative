# Unravel TWO (`0100E5D00CC0C000`)

Update 1.0.1 (`v65536`), Nintendo SDK 6.4.0, PhyreEngine on NVN 53.310, FMOD audio. The [profile](game.tsv) loads `main`, the movie module (`subsdk0`) and `sdk`. The game uses precompiled shaders and boots without the GLSLC module (`subsdk1`).

## What it needs

The game requests a 2.98 GiB heap. The 3.75 GiB reservation leaves a 3 GiB heap with the profile's 256 MiB alias and 256 MiB stack regions. The NPDM declares no system resource. The Mac check used those region sizes and the game's own presentation interval of two 60 Hz ticks.

## Found on this game

- [Phyre effects in split KIT archives](../../../docs/reference/shaders.md#phyre-effects-in-split-kit-archives) (resolved). The shared reader handles `NVNKits/Data.kit` and its twelve numbered parts. All 2,629 shaders compiled on Mac. The existing prewarm list built 1,770 render and 142 compute pipelines with zero failures.

## Mac verification

On Apple M6, macOS 27.2.1, at 1920 × 1080 with audio and the Metal HUD enabled, the title averaged **29.9 displayed FPS** over 150 Metal presentation intervals (5.017 seconds, frames 445–594).

Press J (A) at the title to open the first-run EA agreement. After acceptance the game plays the opening movie and loads the shore. A second launch loaded the same save through **Save slot 1** and **Continue game**.

Standing still beside the suitcase in Foreign Shore after the opening cinematic, the game averaged **30.0 displayed FPS**. Metal recorded 299 presentation intervals in 9.967 seconds with no drops (median 33.33 ms, p95 41.67 ms). The window stayed visible for this sample on Continue.

Both runs logged one slow Metal residency commit on the NVN replay thread when the level loaded. Adding one 1,304 MiB allocation took 205 ms on a fresh save and 267 ms on Continue. The corresponding frames took 265 and 382 ms. Both loads completed.

## Open

Later levels, co-op, the base version and iOS are unverified.

## Rendering

- **Render scale (`DM_RENDER_SCALE`, `0.5` to `2.0`):** [`patches.py`](patches.py) structurally locates PhyreEngine's 3D scene GBuffer selector (`1440×900` docked / `1066×600` handheld) and 192 MiB NVN compressible RT pool allocation (`MATCH_FRAME_STEP`). At the default `1.0` (or unset), both stubs keep the game's exact stock dimensions and 192 MiB pool. Below `1.0` (down to `0.5`), the 3D scene scales down while the UI stays 1080p; above `1.0` (up to `2.0`), the RT pool enlarges to 384 MiB so supersampled targets fit without starving the 2.98 GiB guest heap on larger levels. Verified by `dm/tools/tests/test_unravel_render_scale.py` (structural matching + native ARM64 stub execution across `0.0`–`2.0` and `NaN`), `patch_nso.py` on `1.0.1` (`v65536`) `main` (`0` red lines, `RENDER_SCALE 2`), and live Foreign Shore runs on Apple M4 (16 GB, macOS 27.3, windowed 60 fps, screenshots inspected and `passdump 1` target sizes confirmed, 0 gameplay `[RED]` lines):
  - `DM_RENDER_SCALE=0.5`: `720×452` 3D GBuffer (`360×226` half-res), crisp `1920×1080` HUD, attachment load/store `45 / 54 MB/frame`.
  - `DM_RENDER_SCALE=1.0`: `1440×900` 3D GBuffer (`720×450` half-res), `1920×1080` HUD, attachment load/store `109 / 122 MB/frame`.
  - `DM_RENDER_SCALE=2.0`: `2880×1800` 3D GBuffer (`1440×900` half-res), `1920×1080` HUD, attachment load/store `364 / 392 MB/frame`, clean supersampled image with zero artifacts.
