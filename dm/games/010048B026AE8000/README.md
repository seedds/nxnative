# The Room Three (`010048B026AE8000`)

Switch base release 1.00 (`v0`) uses Unity 6000.3.5f2 IL2CPP, FMOD, Nintendo SDK 20.5.27 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## What it needs

- **Touch input in handheld mode (`op_mode handheld`, `pad_layout touch`)**: on startup the game offers TV Mode (single Joy-Con gyro pointer) or Handheld Mode (touchscreen). In docked mode the host withholds touch events, matching the Switch; handheld mode delivers mouse clicks/drags on Mac and finger touches on iPhone directly to the game, and starting in the Tap layout keeps every touch unobstructed.
- **Standard 5 GiB / 4.375 GiB virtual-address layout**: the NPDM declares 16 MiB of system resource, so Unity uses SDK address regions and leaves the conventional heap unset. The shared [SDK node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) patch matched SDK 20.5.27 (`sdk+0x145d0c`, `0x145d78`), and tutorial play peaked at alias +1.299 GiB (767.0 MiB mapped across 81 regions), leaving 3.076 GiB of alias headroom without needing `stdalloc_cap`.
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline preparation uses the same mode.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Click the screen to select Handheld Mode, click **Continue**, then click **New Game** (or **Continue Game**) on the title screen. In gameplay, click to tap, double-click to zoom in, and click-and-drag to orbit the camera or swipe objects. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-18 with Xcode 27.3 (27C47), Apple Metal 32023.928 and shader chain `c5575a6b216c`, all 8,322 shader stages (8,311 from `Data/`, 11 from `main`: 4,124 vertex, 4,128 pixel, 67 compute, 3 geometry) built with zero failures and zero unresolved bindings. The pipeline prebuild compiled 4,106 of 4,121 variation pairs (15 deferred to live draws, 0 failed) plus all 18 prewarm lines from `pso_manifest.tsv.gz` (17 bases, 0 failed).
- With iOS address limits enforced (`DM_ALIAS_SIZE=0x118000000`, `DM_STACK_SIZE=0x10000000`), a fresh handheld run passed the controls screen and title screen, started **New Game**, entered the train carriage tutorial, dragged the camera down to the journal, and double-tapped the journal to zoom in to the **SWIPE to open the journal** prompt. The run committed `Saves/GlobalSaveState.save.temp` (which a second boot automatically recovered to `GlobalSaveState.save`, offering **Continue Game** and loading back into the tutorial), logged 1,214 MB resident / 756 MB GPU allocated and alias +1.299 GiB, reported zero `[RED]` lines and zero audio underruns across all 112,000 callbacks, and exited cleanly on `SIGTERM`.

Later chapters, pinch-to-zoom and iOS remain unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

The windowed Mac development host ran on an Apple M6 (16 GB) with macOS 27.3 (26C62), audio and Metal HUD enabled, rendering at 1280 × 720 (`WindowCrop` in handheld mode) into a 1280 × 720 drawable with the game's present interval of 1 at 60 Hz.

| Scene | Game frames in 10 s | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.66 / 17.24 ms | 1.47 / 1.69 ms |
| Tutorial train carriage, standing still | 600 | 60.0 | 16.68 / 17.02 ms | 1.51 / 1.62 ms |

Both samples count frames by `DM_NVN_TSV` time (`@t_s`), excluding loads and screenshots. Every sampled frame had a distinct display-link target (600/600). Metal returned [no positive presentation timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time), so actual on-screen FPS could not be measured independently.
