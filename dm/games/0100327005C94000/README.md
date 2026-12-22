# Kentucky Route Zero: TV Edition (`0100327005C94000`)

Update `v262144` displays version 1.0.4. The game uses Unity 2021.3.24f1 IL2CPP, FMOD, `NintendoSDK_movie`, Nintendo SDK 16.2.0, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`.

## What it needs

- **Memory and alias space:** The NPDM declares 16 MiB of system resource (virtual address memory). The shared [SDK address-region cuts](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match `sdk` (`3053b229…`) automatically (`AddressRegionManager` 62 MB node area and 2 MB alignment for regions ≥ 4 MB). `StandardAllocator::Initialize` (`main+0x6c7980`) reserves 3.14 GiB; total alias reach stays at +3.51 GiB through boot and menus and +3.75 GiB (0.51 GiB mapped of the 3.21 GiB application pool) in Act I Equus Oils gameplay under `DM_ALIAS_SIZE=0x118000000`, fitting inside unentitled iOS's 4.375 GiB `mem_alias` ceiling without `stdalloc_cap`.
- **Graphics and shaders:** The game sets upper-left window origin and `nvnDeviceSetDepthMode` with `near = 0`, recorded as `depth_mode zero` so offline pipeline bases use `main0_z`. The standard Unity shader split and translator build all 33,781 stages (16,860 vertex, 16,864 pixel, 56 compute, 1 geometry; 33,770 from Unity data and `main`'s 11 GLSLC outputs) with zero failures (`lost without failing: nothing`), prebuilding 16,845 of 16,857 variation pairs (12 left to draws, 0 failed) plus all 6 entries of `pso_manifest.tsv.gz` (6 render pipelines, 0 failed) into the Metal 4 archive.

## Mac testing

Tested on an Apple M6 (`Mac18,5`) running macOS 27.3 (26C62) with Xcode 27.3 (27C47) at 1920×1080.

- **Windowed boot and Act I opening (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`):** Booted cleanly through the Annapurna Interactive, WEVP-TV, and Cardboard Computer intro logos (CRT scanline effect intact), the save-slot selector, the Act wheel (`ACT I` → `PLAY`), and the Act I Equus Oils opening camera pan, Conway movement, truck narration box, and interactive `Dog` prompt. Save files (`save.krz`, `settings.krz`) persisted cleanly in `run/save`. Zero `[RED]` diagnostics, zero `UNIMPL`, and zero crashes across all runs; memory settled at ~703–825 MB resident / 123–186 MB GPU allocated in logos and menus and ~979–984 MB resident / 211–212 MB GPU allocated in Act I Equus Oils. Stereo 48 kHz FMOD audio (`240` frames/block) had brief underruns only during initial startup loading (`callbacks 2000`) and 0 underruns (0.0 ms zero-padded) across the remaining 18,000 callbacks through menus and gameplay.
- **Frame rate:** Native 60 fps (`present interval 1`, no frame-rate patch needed).
  - Intro logos and menus: **59.4–60.0 fps** (frame time p50 16.66–16.67 ms, p95 16.70–17.15 ms, NVN submit+present p50 0.08–0.23 ms, GPU p50 0.21–0.57 ms).
  - Act I opening and Equus Oils 3D gameplay (settled, frames 4500–6000): **59.6–60.0 fps** (frame time p50 16.66–16.67 ms, p95 16.83–16.88 ms, NVN submit+present p50 0.43–0.49 ms, GPU p50 0.90–1.00 ms).
- **Unentitled iPhone alias-limit check (`DM_ALIAS_SIZE=0x118000000`):** Completed the full Act I opening and Equus Oils gameplay run above cleanly at **59.6–60.0 fps** with zero `[RED]` lines, peaking at +3.75 GiB of the 4.38 GiB alias region (0.51 GiB mapped).
- **Remaining validation:** Later Act I scenes (highway map, Marquez farmhouse, mine), Acts II–V, interludes, final Mac app and iOS IPA builds, and on-device iOS testing remain untested.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. On the save-slot screen, push the left stick down (`LDown`) to highlight `START` (D-pad `Down` does not move focus off the slot row), press `A` to open the Act wheel, and press `A` on `ACT I` → `PLAY`.
