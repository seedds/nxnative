# The Room 4: Old Sins (`0100016028148000`)

Switch base release 1.00 (`v0`) uses Unity 6000.3.5f2 IL2CPP, FMOD, Nintendo SDK 20.5.27 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## What it needs

- **Touch input in handheld mode (`op_mode handheld`, `pad_layout touch`)**: on startup the game offers TV Mode (single Joy-Con gyro pointer; supported styles `0x1a` with single Joy-Con assignment) or Handheld Mode (touchscreen). In docked mode the host withholds touch events, matching the Switch; handheld mode delivers mouse clicks and drags on Mac and finger touches on iPhone directly to the game, and starting in the Tap layout keeps every touch unobstructed.
- **Address space**: the NPDM declares 16 MiB of system resource (`sys_resource 0x1000000`), so Unity uses SDK address regions and leaves the conventional heap unset. With iOS address limits enforced (`DM_ALIAS_SIZE=0x118000000`, `DM_STACK_SIZE=0x10000000`), mapped regions peaked at alias +1.00 GB through the title screen and opening attic tutorial (3.38 GiB headroom in the 4.375 GiB alias region); no `stdalloc_cap` or game-specific code patch is needed.
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline preparation uses the same mode.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Click the screen to select Handheld Mode, click **Continue**, then click **New Game** on the title screen. In gameplay, click to tap, double-click to zoom in, click-and-drag to orbit or manipulate switches, and right-drag to pinch-zoom out. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-18 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `d1762643dc76`, all 3,440 shader stages (3,429 from `Data/`, 11 from `main`: 1,684 vertex, 1,688 pixel, 67 compute, 1 geometry) built with zero failures, zero unresolved bindings and zero silent losses. The pipeline prebuild compiled 1,668 of 1,681 variation pairs (13 deferred to live draws, 0 failed) plus the 1 prewarm line from `pso_manifest.tsv.gz` (1 base, 0 failed).
- With iOS address limits enforced (`DM_ALIAS_SIZE=0x118000000`, `DM_STACK_SIZE=0x10000000`), a fresh save booted into Handheld Mode, passed the controls screen and title screen, started **New Game**, entered the attic opening scene, double-tapped to focus on the signal lamp, and flipped the tutorial toggle switch by touch drag (`Flip the switch` → `"I think it's broken. I'll need the screwdriver from my case..."`). The run wrote `Saves/GlobalSaveSlot.save.temp` (committed; renamed to `Saves/GlobalSaveSlot.save` in the working directory, and the game checks both on boot), settled at 1,115–1,209 MB resident / 586 MB GPU allocated across >54,000 frames (alias peak +1.00 GB), reported zero `[RED]` lines and zero audio underruns across all reported intervals (callbacks 2,000–180,000), and exited cleanly on `SIGTERM`.
- A second boot with the permanent profile (`op_mode handheld` by default, no `DM_OPMODE` override) confirmed `WindowCrop 0,0 1280x720`, zero `[RED]` lines and clean `SIGTERM` exit.

Later rooms and puzzles, pinch-to-zoom, save reload after progress and iOS remain unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

The windowed Mac development host ran on an Apple M6 (16 GB) with macOS 27.3 (`26C62`), audio and Metal HUD enabled, rendering at 1280 × 720 (`WindowCrop` in handheld mode, 2× MSAA) into a 1280 × 720 drawable with the game's present interval of 1 at 60 Hz.

| Scene | Game frames in 10 s | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.67 / 17.07 ms | 1.04 / 1.24 ms |
| Attic wide view, standing still | 600 | 60.0 | 16.66 / 17.12 ms | 1.49 / 1.81 ms |
| Attic spotlight close-up, standing still | 599 | 59.9 | 16.66 / 16.98 ms | 1.12 / 1.14 ms |

All samples count frames by `DM_NVN_TSV` time (`@t_s`), excluding loads and screenshots. Every sampled frame had a distinct display-link target (`600/600`, `600/600`, `599/599`). Metal returned [no positive presentation timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time), so actual on-screen FPS could not be measured independently.
