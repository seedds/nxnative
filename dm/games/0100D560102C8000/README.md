# BioShock Infinite: The Complete Edition (`0100D560102C8000`)

Update v65536 = 1.0.2 uses Unreal Engine 3, Wwise, Bink, Nintendo SDK 9.3.1 and NVN. It loads `main` and `sdk` with the host in place of `rtld`. The SDK build is shared with [BioShock Remastered](../0100AD10102B2000/README.md) and [BioShock 2 Remastered](../01002620102C6000/README.md).

The Mac development host passed a fresh-save boot through both legal pages. The corrected library compiled all 34,367 shaders, restored the menu panels and rendered the opening boat sequence without missing-shader messages. The camera responded to right-stick input at the pier.

## What it needs

- The [game profile](game.tsv) registers the update's module IDs, the game's RomFS marker and its memory split. The NPDM declares zero system resource memory. The heap, alias and stack sizes come from the survey. `depth_mode zero` records the mode the game sets at boot for the offline pipeline builder.
- The RomFS has 15,938 files, including the `XGame` campaign and three add-on directories under `DLC`. The shader splitter reads 34,367 unique shaders (13,909 vertex and 20,458 pixel) from the global cache and cooked packages. Of those, 11,185 take their source from `XGame` and 23,182 from `DLC`. All 90 missing keys observed with the first-record-only reader appear in the complete offline split.
- The two legal pages in `legal_terms.htdocs` use the shared offline web applet. The fresh-save boot confirmed both pages close with exit reason 4 and the game writes `LegalTermFlag.bin`. [A legal page's confirm button does nothing](../../../docs/reference/services.md#a-legal-pages-confirm-button-does-nothing)

## Frame rate

The game requests two refreshes on a 60 Hz display link. The profile uses the shared NVN display pacer to present once per refresh at 60 fps, leaving the game clock to the engine. The launcher’s 30 fps option (`DM_FPS_TARGET=30`) restores the two-refresh interval. [Shared display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

At 1920×1080 on an Apple M6 Mac mini (16 GB, macOS 27.2.1), two eight-second windows of the opening boat sequence averaged 59.9 fps in the frame loop and 60.0 fps on screen. The median and 95th-percentile on-screen intervals were both 16.67 ms. The shared 30 fps setting averaged 29.9 fps in the same frame-loop windows while macOS reported the window covered. The earlier stock run displayed 30.0 fps with a 33.33 ms median interval.

The two runs used the same checkpoint and menu inputs. From the fade into the boat scene to the return from the box close-up, the draw trace put the sequence at 48.0 seconds at 30 fps and 47.4 seconds at 60 fps. Screenshots showed the same animation sequence through the approach to the pier. The host applied both caps through the present interval alone and logged no `[RED]` lines.

## Mac controls

In the development host window, J confirms and K goes back. WASD moves, and Shift with the arrow keys controls the camera. A connected controller uses the host's standard Switch mapping.

## Found on this game

- [Unreal Engine 3 LZ4 shader records](../../../docs/reference/shaders.md#unreal-engine-3-lz4-shader-records)
- [GPU event signals inside render passes](../../../docs/reference/nvn-objects.md#gpu-event-waits-order-work-across-queues)
- [CPU staging overwritten after submission before a texture upload](../../../docs/reference/nvn-objects.md#cpu-staging-overwritten-after-submission-before-a-texture-upload)

## What is open

- **Resolved on Mac:** UI button prompts other than A/B (including X/Y, L/R, ZL/ZR, and the right-stick camera tutorial icon; [issue #3711](https://github.com/seedds/nxnative/issues/3711)) were blank because the 64 MiB texture-upload staging ring wrapped ~10 ms after its 32 MiB boot flush while `nq_worker` was still encoding Submission #1 (`ser=43..55` overwritten by `ser=368`). Fixed generally by submit-time `OP_COPY_B2T` snapshotting (`mtl_b2tq`).
- The Mac check covered the opening of the main campaign. Later chapters and the add-ons have shader build coverage only.
- Final Mac app and iOS IPA builds were skipped. iOS device behavior remains unverified.
