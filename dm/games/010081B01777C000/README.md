# THEATRHYTHM FINAL BAR LINE (`010081B01777C000`)

Update `v327680` displays version 1.0.5 (tested with all 18 DLC packs `010081B01777D001`–`D012`, recognized on the title screen as **PREMIUM DIGITAL DELUXE EDITION**). The game uses Unity 2021.2.19f1 IL2CPP (Universal Render Pipeline), FMOD, Nintendo SDK 13.3.5, and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`.

## What it needs

- **Memory and alias space:** The NPDM declares 16 MiB of system resource (virtual address memory). The shared [SDK address-region cuts](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match `sdk` (`3644a676…`) automatically (`AddressRegionManager` 62 MB node area and 2 MB alignment for regions ≥ 4 MB). Without a cap, `StandardAllocator::Initialize` (`main+0x125e500`) reserves 3.14 GiB and Unity's own virtual-address pools push alias reach to +4.17 GB in the 15-second address-region check and +5.01 GB during menus (1.24–1.26 GB mapped), past unentitled iOS's 4.375 GiB `mem_alias` ceiling. Setting `stdalloc_cap 0x40000000` (1 GiB) uses the [existing allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) to cap `StandardAllocator::Initialize` to 1.00 GiB and keep alias reach at +3.75 GB (1.25 GB mapped of the 3.21 GB application pool) under `DM_ALIAS_SIZE=0x118000000`. This works around unentitled iOS's address-space limit; Mac uses 64 GiB and entitled iOS expands to 16 GiB.
- **Graphics and shaders:** The game sets upper-left window origin and `nvnDeviceSetDepthMode` with `near = 0`, recorded as `depth_mode zero` so offline pipeline bases use `main0_z`. The standard Unity shader split and translator build all 41,323 stages (20,630 vertex, 20,634 pixel, 56 compute, 3 geometry; 41,312 from Unity data and `main`'s 11 GLSLC outputs) with zero failures (`lost without failing: nothing`), prebuilding 20,614 of 20,627 variation pairs (13 left to draws, 0 failed) and all 710 prewarm entries in `pso_manifest.tsv.gz` (707 render pipelines / 604 bases + 3 compute, 0 failed) into the Metal 4 archive.

## Mac testing

Tested on an Apple M6 (`Mac18,5`) running macOS 27.3 (26C62) with Xcode 27.3 (27C47) at 1920×1080.

- **Windowed boot and menus (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`):** Booted cleanly through language selection (save persisted in `run/save`), the full 105-second opening movie (1920×1080 H.264 + 48 kHz stereo AAC decoded cleanly through `NintendoSDK_movie`: 3,158 video frames, 4,937 audio packets), all 18 DLC packs mounted (`PREMIUM DIGITAL DELUXE EDITION`), Title Screen, Main Menu, and Series Quests (3D characters, floor reflections, animated crystal, tutorial dialogs, and title-unlock prompt). Zero `[RED]` diagnostics, zero `UNIMPL`, and zero crashes across a 10-minute stability run (35,700 frames); memory stayed flat (~1,837–2,032 MB resident, ~311–404 MB GPU allocated). Stereo 48 kHz FMOD audio had brief underruns only during initial startup loading and 0 underruns (0.0 ms zero-padded) across steady-state movie playback, menus, and Series Quests.
- **Frame rate:** Native 60 fps (`present interval 1`, no frame-rate patch needed).
  - Opening movie: **59.0–60.0 fps** (frame time p50 16.62–17.24 ms, p95 17.74–20.69 ms, GPU p50 0.38–0.43 ms).
  - Settled Title Screen / Main Menu: **59.8–60.1 fps** (frame time p50 16.66–16.69 ms, p95 17.01–17.48 ms, NVN submit+present p50 0.52–0.62 ms, GPU p50 1.93–2.12 ms).
  - Series Quests (3D character stage and crystal): **59.4–60.0 fps** (frame time p50 16.54–16.70 ms, p95 16.72–18.86 ms, NVN submit+present p50 0.31–0.75 ms, GPU p50 4.27–5.62 ms).
- **Unentitled iPhone alias-limit check (`DM_ALIAS_SIZE=0x118000000`, `stdalloc_cap 0x40000000`):** Booted through the opening movie, Main Menu, and Series Quests cleanly with zero `[RED]` lines at **59.4–60.0 fps** (frame time p50 16.66–16.67 ms, p95 16.96–17.12 ms, GPU p50 5.04–5.32 ms), peaking at +3.75 GB of the 4.38 GB alias region (1.25 GB mapped, 1,976 MB resident, 350 MB GPU allocated).
- **Remaining validation:** Active rhythm Music Stages (BMS/FMS/EMS), audio-visual timing sync, Multi Battle, Museum/ending movies, final Mac app and iOS IPA builds, and on-device iOS testing remain untested.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. Choose a display language on first launch; after the opening movie finishes (hold `+` to skip attract movies), press A on the title screen to enter the Main Menu and choose **Series Quests** (advance the 3-page tutorial with A and close with B, then unlock a title with A → Right → A).
