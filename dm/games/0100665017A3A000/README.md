# The Room 2 (`0100665017A3A000`)

Switch base release 1.0.0 (`v0`) uses Unity 2020.3.34f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## What it needs

- **Touch input in handheld mode (`op_mode handheld`, `pad_layout touch`)**: on startup the game offers TV Mode (single Joy-Con gyro pointer) or Handheld Mode (touchscreen). In docked mode the host withholds touch events, matching the Switch; handheld mode delivers mouse clicks/drags on Mac and finger touches on iPhone directly to the game, and starting in the Tap layout keeps every touch unobstructed.
- **Address-space headroom (`stdalloc_cap 0x40000000`)**: the NPDM declares 32 MiB of system resource, so Unity uses SDK address regions and leaves the conventional heap unset. The shared [SDK node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) and 2 MiB large-region alignment rules matched SDK 14.3.0. Uncapped, `nn::mem::StandardAllocator::Initialize` (`main+0x25bda0`) reserved 3.145 GiB while mapping only 118.2 MiB, pushing Unity's own regions to alias +4.369 GiB of the 4.375 GiB iOS alias limit during the tutorial (5.75 MiB remaining). Capping `StandardAllocator` to 1 GiB lowered the tutorial peak to alias +2.651 GiB (113.5 MiB mapped in `StandardAllocator`, 868.2 MiB mapped across all 91 regions), leaving 1.72 GiB of alias headroom while keeping the 3.21 GiB application pool unchanged.
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline preparation uses the same mode.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Click the screen to select Handheld Mode, click **Continue**, then click **New Game** on the title screen. In gameplay, click to tap, double-click to zoom in, and click-and-drag to orbit the camera. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-18 with Xcode 27.3 (27C47), Apple Metal 32023.928 and shader chain `c5575a6b216c`, all 28,545 shader stages (28,534 from `Data/`, 11 from `main`: 14,241 vertex, 14,245 pixel, 56 compute, 3 geometry) built with zero failures and zero unresolved bindings. The pipeline prebuild compiled 14,226 of 14,238 variation pairs (12 deferred to live draws, 0 failed) plus all 19 prewarm lines from `pso_manifest.tsv.gz` (18 bases, 0 failed).
- With the permanent profile and iOS address limits enforced (`DM_ALIAS_SIZE=0x118000000`, `DM_STACK_SIZE=0x10000000`), a fresh save booted into Handheld Mode, passed the controls screen and title screen, started **New Game**, entered the tutorial pedestal scene, and rotated the 3D camera by touch drag to reach the **DOUBLE TAP on the note to focus** prompt. The run wrote `GlobalSaveState.save`, logged 1,489 MB resident / 1,061 MB GPU allocated and alias +2.651 GiB, reported zero `[RED]` lines and zero audio underruns after initial boot load (callbacks 2,001–10,000), and exited cleanly on `SIGTERM`.

Later chapters, pinch-to-zoom, save reload and iOS remain unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

The windowed Mac development host ran on an Apple M6 (16 GB) with macOS 27.3 (26C62), audio and Metal HUD enabled, rendering at 1280 × 720 (`WindowCrop` in handheld mode) into a 1280 × 720 drawable with the game's present interval of 1 at 60 Hz.

| Scene | Game frames in 10 s | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.66 / 16.79 ms | 0.60 / 0.74 ms |
| Tutorial pedestal, standing still | 600 | 60.0 | 16.66 / 16.90 ms | 1.16 / 1.17 ms |

Both samples count frames by `DM_NVN_TSV` time (`@t_s`), excluding loads and screenshots. Every sampled frame had a distinct display-link target (600/600). Metal returned [no positive presentation timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time), so actual on-screen FPS could not be measured independently.
