# BUSTAFELLOWS (`0100A9101418C000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`) over the base NSP (`v0`). It uses Unity 2019.4.15f1 IL2CPP, FMOD, Nintendo SDK 10.4.1 and NVN 53.313. `subsdk0` is `NintendoSDK_movie`.

## What it needs

- The NPDM declares 16 MiB of system resource and Unity reserves a 3.14 GiB `nn::mem::StandardAllocator` region in the alias space (`main+0x16efa0`). The shared SDK address-region patches matched automatically: `AddressRegionManager node area 1 GB → 62 MB` at `sdk+0x340ea0` and `sdk+0x340f3c`, `AllocateAddressRegion` 2 MB alignment at `sdk+0x341094`–`sdk+0x3410a0`, and the lowest-hole no-guard cuts at `sdk+0x3410c4`–`sdk+0x34113c`. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The 15-second address-region boot check reached alias `+3.28 GB`. Both the full gameplay run and a 25-second compact-alias check (`DM_ALIAS_SIZE=0x118000000`, `DM_KEEP_ALIAS_CUTS=1`) mapped up to `+3.25 GB`, fitting cleanly inside the 4.38 GB (`0x118000000`) alias region.
- The game sets NVN `depth_mode zero` (`near = 0`) at startup, which the profile matches for offline pipeline bases. No game-specific code patches or host overrides are needed.

## Graphics

The splitter extracted 689 shader stages (20 compute, 1 geometry, 333 pixel, 335 vertex; 678 from `Data/` and 11 GLSLC outputs from `main`) with zero binding decode errors. All 689 compiled cleanly for the Mac development host on shader chain `b8e43bbd5791` with Apple Metal `32023.928` (`metalfe-32023.928.1`), with 558 shaders bounded in `cb_extent.tsv`. [pso_manifest.tsv.gz](pso_manifest.tsv.gz) records 15 render pipelines observed across boot, the opening movie, prologue gameplay, in-game menus, save/load, and the title screen; offline pipeline prebuild and the compact-alias warm boot hit all 15 lines from the archive with zero failures and zero uncached runtime base compiles.

## Mac validation

Tested on 2026-12-23 on an Apple M4 Pro (`Mac16,7`, 48 GB, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`, 1920 × 1080 swapchain) with `DM_WINDOW=1 DM_SHOW_FPS=1 DM_AUDIO=1`. From a fresh save, the game booted cleanly through the disclaimer screen, played hardware-decoded `.mp4` video (`NintendoSDK_movie`) with subtitles, entered the opening prologue CG and dialogue, opened the blurred in-game menu, saved to slot 1 (`bfsavedata:` committed `glb`, `ply`, and `ss00` with an upright GPU-readback thumbnail), returned to the `ANIMA` title screen, and reloaded the save via **CONTINUE**. Resident memory stayed flat at 1,514–1,518 MB (GPU allocated 414–418 MB) across frames 48,000–54,000 (peak 1,577 MB over 54,000 frames). Stereo 48 kHz audio ran with 0 underruns (`0.0 ms` zero-padded) across all 180,000 callbacks in the main run and all 4,000 callbacks in the compact-alias warm reload check. Both runs finished with zero `[RED]` lines, zero `UNIMPL` calls, and no crashes.

On the default Mac keyboard (`J` = A, `K` = B, `I` = X), press **A** to skip the opening movie or advance dialogue, **X** to open the in-game menu (**SAVE**, **LOAD**, **OPTIONS**, **TOP**), and **B** to go back.

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). On the Apple M4 Pro Mac window across 179 300-frame timing windows (54,000 frames), the median frame rate was **60.0 fps** (168 of 179 windows at **59.5–60.0 fps**; steady-state opening movie, prologue dialogue, menus, and title screen held **59.2–60.0 fps**, with frame time p50 **16.66–16.67 ms**, p95 **16.69–16.80 ms**, GPU p50 **0.11–2.45 ms**, CPU **11–29%** of one core, and **0.09–0.45 W** CPU energy; a single window dipped to 50.8 fps when macOS occluded the window and throttled the display link). The 25-second compact-alias warm reload check (`DM_ALIAS_SIZE=0x118000000`, `DM_KEEP_ALIAS_CUTS=1`) held **59.9–60.0 fps** (frame time p50 16.67 ms, p95 16.70–16.76 ms, GPU p50 0.20–0.48 ms, CPU 13–16%, 0.25–0.31 W).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- The base-only package (`v0`), gameplay beyond the opening prologue, and iOS runtime remain unverified.
