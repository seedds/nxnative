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

The game requests a presentation interval of two refreshes on the test display at 60 Hz. The profile uses the game's own interval. Standing in Catwoman's opening fight, the display link averaged 30.0 fps over a 15-second sample (450 frames, 33.33 ms median and 95th-percentile interval). On the first visit, individual frames took up to 86 ms while Metal built new pipelines.

## Found on this game

- [Compact UE3 metadata version 2](../../../docs/reference/shaders.md#unreal-engine-3-compact-records-without-stored-nvn-control-sections). A boot using the old reader missed 38 shader keys by the front end. Every captured control section and code area matches its corrected offline record.
- [Whole-file-compressed UE3 packages](../../../docs/reference/shaders.md#unreal-engine-3-shader-caches-oodle-packages). The seven additional pixel shaders reported when entering the opening scene all match records recovered from `BmGame.xxx`.
- The loose-shader scan reports a control header at `main+0x16fd0b0` without a code area. The compact-record loader reads that literal to initialize the control section it constructs.
