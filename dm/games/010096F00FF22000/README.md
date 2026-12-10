# Borderlands 2: Game of the Year Edition (`010096F00FF22000`)

Switch update 1.0.2 (`v131072`) over the base game. Gearbox's Unreal Engine 3 (package version 884, licensee 46), Wwise audio, Bink movies, SDK 9.3.0, NVN 53.313. The Mac development build reached first-person gameplay in Windshear Waste after the full intro.

## What it needs

| Setting | Evidence |
|---|---|
| `modules main sdk` | The 64-bit `main` imports from `sdk`. The SDK build matches [Borderlands: Game of the Year Edition](../010064800F66A000/README.md). The rewriter used its existing SDK rules and applied zero cuts to `main`. |
| 4 GiB reservation and `sys_resource 0x0` | The NPDM declares no system resource. The Mac boot accepted the initial 3.00 GB heap in a 3.25 GB heap region. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near depth zero. Offline pipeline bases use `main0_z`. |

## Files and shaders

- The merged RomFS has 3,537 files and includes expansion content under `WillowGame/DLC/Switch`. The split recognized 1,727 Oodle-compressed UE3 packages. It uses the game's decoder in the Mac host and reads the `BMSG` global cache, `WillowGame/CookedSwitch/GlobalShaderCache-Switch.bin`, through the [existing UE3 reader](../../../docs/reference/shaders.md#unreal-engine-3-shader-caches-oodle-packages).
- All 45,296 shaders (41,655 pixel and 3,641 vertex) built on macOS 27.2.1 with Xcode 27.2 and Metal `metalfe-32023.922.4`. The boot loaded the stamped library and logged zero missing shader keys. The c1 bounds check retained the conservative allocation for one shader whose reads it could not prove bounded.

## Frame rate

The game requests a two-tick present interval at 60 Hz. At 1920×1080 game output in a window on an Apple M6 Mac mini running macOS 27.2.1, standing still in Windshear Waste after the focus fix delivered **30.0 fps** over 20 seconds with Finder active. All 600 frames reached the screen at **33.33 ms** intervals. With desktop focus on the game in earlier runs, the same scene measured **29.9–30.0 fps** across two 20-second samples. The profile uses the game's original pacing. The main menu measured **29.8 fps** over 10 seconds on the same Mac.

## Mac route and open findings

- With a fresh save, press A at the title, choose **New Game**, and let the 316-second intro finish. At **Class Select**, press A to select Axton, then A on **Confirm Character**. Dismiss the Golden Key notices when prompted in Windshear Waste.
- **Resolved for scripted Mac play:** the class overlay could show a ready check with a blank preview and give the player no pawn. An earlier stalled run had one confirmed player, zero players counted as having opened class selection, and no pawn. The rebuilt development host played the entire intro and accepted Axton with Finder active. The game advanced to `SGS_Started` and spawned the first-person pawn.
- Final Mac app and iOS builds were skipped. Character saves, iOS, multiplayer and expansion gameplay are unverified.

## Found on this game

- [Scripted input can confirm a class while the game is paused](../../../docs/reference/services.md#scripted-input-can-confirm-a-class-while-the-game-is-paused) explains the Mac focus policy that avoids the stall.
