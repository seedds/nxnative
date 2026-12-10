# Two Point Hospital (`010031200E044000`)

The [profile](game.tsv) registers Switch update 1.0.14 (`v917504`) over the base game. It uses Unity 2018.4.16f1 IL2CPP, FMOD, NVN API 53.313 and Nintendo SDK 9.4.1. The SDK and `NintendoSDK_movie` module match the builds in [Aokana](../0100990011866000/README.md).

## Found on this game

- The startup allocator opens a 3.14 GiB span. The first 15 seconds in `nnMain` reach 3.20 GiB into the 4.38 GiB alias region. The game selects near-zero NVN depth, which the profile records for offline pipelines.
- The existing shader splitter finds 27,071 stages from UnityFS bundles, Unity's built-in resources and `main`. The offline map covers all 15,624 keys requested in the address-region boot.
- The game mounts all four DLC licence images from the supplied add-on NSPs. Starting a new game showed the Superbug Network logout message. Dismissing it continued into the offline campaign.

## Mac check

On 2026-12-04, the development build on an Apple M6 Mac mini running macOS 27.2.1 compiled all 27,071 shader stages with Xcode 27.2 (Metal 32023.922). The compiler lock in the checkout listed both Metal entries as `missing`, so the build used `--allow-other-metal`.

At stock pacing, the main menu held **30.0 fps** over 10 seconds and the Hogsport welcome prompt held **30.0 fps** over 12 seconds with the camera stationary. Both samples used a 1280×720 Mac window and the Metal HUD. The game presented a 1920×1080 image. The opening rendered without shader or pipeline errors.

The first boot paused for 37.1 seconds at frame 138 while Metal built the game's startup pipelines. The watchdog recorded a stall and the boot resumed on its own. With the same host and a populated local pipeline cache, the corresponding frame took 94 ms. Later hospitals, DLC gameplay and the iOS runtime remain untested. Final Mac app and iOS packaging were skipped.

## Frame rate

The profile defaults to **60 fps**. The shared Unity rewriter finds `Application.targetFrameRate` through its registered internal call, and the host applies that target to Unity and NVN presentation. The setting was found in both 1.0.0 and 1.0.14. Gameplay testing covers 1.0.14. A direct Mac host run with `DM_FPS_TARGET=0` restores the game's stock pacing. [Unity frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On the same Mac, the rebuilt host logged Unity changing from 30 to 60 fps through the profile default. The display link measured **60.0 fps** over 6 seconds at the main menu and 12 seconds at the Hogsport welcome prompt. Another 12-second welcome sample averaged 57.9 fps and included a single 441 ms frame without new pipeline compilation. The camera tutorial rendered normally. There, Unity's elapsed time advanced within 0.4% of wall time at both targets, within sampling uncertainty. The fixed step stayed at 30 ms in both runs.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the base and update NSPs and `--platform mac`. Add `DM_METAL_HUD=1` to the printed launch command for the performance HUD. Press **A** at the title, choose **Start New Game**, dismiss the offline message and start **Hogsport** from the county map.
