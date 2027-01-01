# Skul: The Hero Slayer (`0100ACF013E9A000`)

Base title ID `0100ACF013E9A000`, update 1.9.2 (`v1114112`, title screen `v1.09.02.3a3`), Nintendo SDK 17.5.6, Unity 2022.3.25f1 IL2CPP, FMOD, and NVN. The application loads `main`, `subsdk0` (`NintendoSDK_movie-17_5_6`), and `sdk` through the standard rewriter with no game-specific code patches (SDK-wide function-matched cuts apply to `sdk`). [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, macOS 27.3.1, Xcode 27.3, Metal 32023.928) in the Mac development host (1920×1080, upper-left window origin, `depth_mode zero`, native 60 fps `present_interval 1`, tested with `DM_ALIAS_SIZE=0x118000000`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the Southpaw Games logo, the animated title screen (`Skul: The Hero Slayer - Demon King Castle Defense`), save creation (`gruntRushSaveFile`), the opening burning-forest sequence and Skele-tong dialogue, Skul's reassembly animation, and live opening tutorial movement across the forest to the Sue-keleton encounter.
- **Audio:** stereo 48 kHz `AudioOut` (240 frames/block, `main+0x7d92e0`); `DM_AUDIO_DUMP` confirmed 27.01 s stereo PCM (peak 8,061, RMS 1,896.6, 98.0% non-zero), with 0 underruns across 10,000 device callbacks.
- **Frame rate (clean windowed runs with `DM_ALIAS_SIZE=0x118000000`, screenshot-free 300-frame windows):**
  - Opening forest dialogue & reassembly (`play2`, frames 601–2100, 1,500 frames): **60.0 fps**; `frame time` p50 16.66–16.68 ms, p95 16.84–16.89 ms (max 17.00–24.65 ms); NVN submit+present p50 0.12–0.13 ms; GPU p50 0.76–0.86 ms (p95 1.34–1.88 ms); CPU 14–15% (CPU energy 0.31–0.33 W / 5.1–5.4 mJ per frame).
  - Live opening tutorial traversal (`play7`, frames 2401–3000, 600 frames): **60.0 fps**; `frame time` p50 16.66 ms, p95 16.82–16.85 ms (max 17.69–17.86 ms); NVN submit+present p50 0.11 ms (p95 0.13 ms); GPU p50 1.39–1.43 ms (p95 1.47–1.64 ms, max 1.88 ms); CPU 12% (CPU energy 0.38–0.41 W / 6.3–6.8 mJ per frame, wakeups 750–756/s).
- **Memory:** `nninitStartup` hands 3.14 GB to `StandardAllocator::Initialize(nullptr, 3.14 GB)` (returning to `main+0x7d9600`) and never calls `SetMemoryHeapSize`. With `stdalloc_cap 0x40000000` (1 GB) and `DM_ALIAS_SIZE=0x118000000` (4.38 GB), the alias region peaked at `+2.76 GB` of `4.38 GB` (`1.26 GB` mapped of the `3.21 GB` application pool); resident memory was 1.44–1.49 GB on logos/title and stable at 1.73–1.92 GB (630–680 MB GPU allocated) in the opening tutorial, with zero memory growth.

Open / not yet tested: tutorial combat past Sue-keleton, Castle hub and main dungeon runs, extended gameplay memory growth, standalone base version `v0`, final Mac `.app` and iOS IPA builds, and iOS device validation.

## Profile and controls

- The NPDM declares 16 MB of system resource (`sys_resource 0x1000000`), enabling virtual address memory; `stdalloc_cap 0x40000000` caps `StandardAllocator`'s address region to 1 GB within the 5 GB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- Existing SDK-wide function-matched cuts (`dm/tools/sdk_patches.py`) match `sdk` automatically: node area 1 GB → 62 MB (`sdk+0x139468`, `sdk+0x1394fc`) and 2 MB alignment for regions ≥ 4 MB (`sdk+0x139654`, `sdk+0x13965c`, `sdk+0x139660`).
- The game calls `nvnDeviceSetDepthMode(near = 0)`, so `depth_mode zero` selects `main0_z` vertex entries during prebuild.
- The game sets `present_interval 1` and runs natively at 60 fps (no frame-rate patch needed).
- Languages in the package: `en-US`, `en-GB`, `ja`, `fr`, `de`, `es`, `pt`, `ru`, `ko`, `zh-Hant`, `zh-Hans`.
- Controls: press `A` on the title screen and through the opening dialogue (`B` also advances lines), move with the left stick (`LLeft`/`LRight`), jump with `B`, and attack with `Y`.

## Files and shaders

- Merged 1.9.2 RomFS: 235 files (~1.71 GB): 200 UnityFS `.bundle` files under `Data/StreamingAssets/` (~1.23 GB), Unity serialized assets (`.assets` / `.resS`) under `Data/`, 4 FMOD audio resources, and IL2CPP metadata (`Data/Managed/Metadata/global-metadata.dat`).
- Shader split: 3,392 unique shaders (1,675 vertex, 1,679 pixel, 37 compute, 1 geometry; 3,381 from `Data/` and 11 GLSLC outputs in `main`; 1,672 variation pairs + 6 cover). All 3,392 translate and compile for the Mac with 0 failures (`lost without failing: nothing`, shader chain `0c0b849997aa`).
- Pipeline prebuild: 1,659 of 1,672 shader pairs built (13 left to draws, 0 failed) in 20.1 s. The committed `pso_manifest.tsv.gz` holds 66 render pipelines, which prewarmed 66/66 in 0.3 s with 0 failures and covered boot, title, and opening tutorial gameplay with 0 new `pso_user.tsv` entries on Mac.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.
