# Batman: Arkham City (`01003F00163CE000`)

Update 1.0.2 (`v131072`) supplies the game over the base NSP stub. Rocksteady's Unreal Engine 3 (cooked package version 805, licensee 101) runs on Nintendo SDK 14.3.0 and NVN 55.15, with Wwise audio and CRI Sofdec movies. The `sdk` module is the same build as in [Arkham Asylum](../0100E870163CA000/README.md) and [Arkham Knight](../0100ACD0163D0000/README.md).

Playable on the Mac. A development build on Apple M6 (macOS 27.2.1, Xcode 27.2) reached the title screen, loaded an isolated save and rendered Catwoman's opening fight without missing shader keys or runtime `[RED]` lines. Later scenes and iOS are untested.

## What it needs

| Setting | Evidence |
|---|---|
| `modules main sdk` | `main` imports from `sdk`. The rewriter applies the existing shared SDK rules without a game patch. |
| 4 GiB guest block and `sys_resource 0x0` | The NPDM declares no system resource. The game sets a 3.14 GiB heap at startup and it fits in the profile's 3.25 GiB heap region. |
| `depth_mode zero` | The game selects near-zero depth at NVN device initialization. Offline pipeline bases use `main0_z`. |
| Compact Unreal shader metadata v2 | The global cache and cooked packages supply 20,550 unique shaders, including 909 two-module vertex programs. See [the compact UE3 shader format](../../../docs/reference/shaders.md#unreal-engine-3-compact-records-without-stored-nvn-control-sections). |

## Frame rate

The game asks NVN to present once every two refreshes. Gameplay reaches 60 fps with its stock engine settings and the [shared display pacing mode](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode). The profile selects one refresh at 60 Hz. The 30 fps option (`DM_FPS_TARGET=30`) uses two refreshes. Both settings apply across builds of this title without executable addresses or cooked config changes.

On an Apple M6 Mac mini at 60 Hz, two runs with the same save, inputs and pipeline archive reached Catwoman's opening fight. Over the same 15 seconds standing in the fight, the display link averaged 29.7 fps with stock pacing and 59.0 fps at the new target. Both the median and 95th-percentile frame intervals dropped from 33.33 ms to 16.67 ms. The following seven seconds averaged 60.0 fps. The fight loaded within 0.2 seconds of the same wall-clock time in both runs, and Catwoman's health matched at four points over 28 seconds. The 30 fps option averaged 29.8 fps over five seconds on the startup warning screen. Metal can still compile pipelines on the first visit.

## Found on this game

- [Compact UE3 metadata version 2](../../../docs/reference/shaders.md#unreal-engine-3-compact-records-without-stored-nvn-control-sections). A boot using the old reader missed 38 shader keys by the front end. Every captured control section and code area matches its corrected offline record.
- [Whole-file-compressed UE3 packages](../../../docs/reference/shaders.md#unreal-engine-3-shader-caches-oodle-packages). The seven additional pixel shaders reported when entering the opening scene all match records recovered from `BmGame.xxx`.
- The loose-shader scan reports a control header at `main+0x16fd0b0` without a code area. The compact-record loader reads that literal to initialize the control section it constructs.
