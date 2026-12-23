# ZENONIA 1 (`01006BE029808000`)

The [profile](game.tsv) registers Switch update 1.1.1 (`v131072`) over the base NSP (`v0`). It uses Unity 6000.3.21f1 IL2CPP with Addressables, FMOD, Nintendo SDK 22.2.5 and NVN 55.15. `subsdk0` is `NintendoSDK_movie`.

## What it needs

- The NPDM declares 16 MiB of system resource and Unity reserves its own address regions. The shared SDK address-region node-area matcher (`AddressRegionManager node area 1 GB → 62 MB`) matched at `sdk+0x14df00` and `sdk+0x14df6c`. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The 15-second address-region boot check reached +1.73 GiB; the opening gameplay run peaked at +2.06 GiB in the default Mac layout, and a 25-second compact-alias check (`DM_ALIAS_SIZE=0x118000000`, `DM_KEEP_ALIAS_CUTS=1`) reached +1.75 GiB within the 4.375 GiB compact alias region.
- The game sets NVN `depth_mode zero`, which the profile matches for offline pipeline bases. No game-specific code patches or host overrides are needed.

## Graphics

The splitter extracted 5,183 shader stages (92 compute, 1 geometry, 2,547 pixel, 2,543 vertex; 5,172 from `Data/` and 11 GLSLC outputs from `main`). All 5,183 compiled for the Mac development host on shader chain `b8e43bbd5791`. Pipeline prebuild produced 2,527 bases from 2,540 variation pairs with zero failures (13 left to draws). `pso_manifest.tsv.gz` records the 22 render pipelines seen across the title screen, opening cutscenes and starting room.

## Mac validation

Tested on an Apple M6 Mac (16 GB, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`, 1920 × 1080 game image in a 1280 × 720 window) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`. From a fresh save, the game booted cleanly, committed save data (`ZNSave:`), created a Paladin character, rendered the opening cutscenes, dismissed the Guide overlay and responded to movement in the starting room. Resident memory held flat at 1,837–1,843 MB (GPU allocated 385–390 MB) across frames 16,200–21,600. Stereo 48 kHz audio ran with zero underruns after startup. The full 21,600-frame run and the 25-second compact-alias save-reload check both finished with zero `[RED]` lines, zero unimplemented calls and no crashes.

On the default Mac keyboard (`J` = A, `K` = B), press A at the title screen, choose **New Game**, select an **Empty Slot**, confirm **Create Character**, press R to skip intro cutscene segments, and press B to close the Guide overlay.

## Frame rate

The game runs natively at 60 fps (`vSyncCount 1`, present interval 1, with the shared Unity NVN vblank waiter clearing its elapsed-time threshold at native `vSyncCount 1`; no frame-rate patch needed). On the Apple M6 Mac window, the title screen and settled opening room held **60.0 fps** (frame time p50 16.66–16.67 ms, p95 16.71–16.83 ms, GPU p50 0.54–1.13 ms, CPU 9–23% of one core, 0.09–0.37 W CPU energy). Intervals including screenshot writes or standing-frame drains measured **59.0–59.8 fps**; the 25-second compact-alias reload check held **60.0 fps** on the title screen and **59.8 fps** after loading the save.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- The base-only package (`v0`), gameplay beyond the starting room and iOS runtime remain unverified.
