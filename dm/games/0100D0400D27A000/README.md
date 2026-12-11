# Romancing SaGa 3 (`0100D0400D27A000`)

Switch update 1.0.2 (`v131072`), Unity 2017.4.20f2 IL2CPP with FMOD, Nintendo SDK 7.3.0 and NVN API 53.311. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), a fresh save reached the title, accepted controller input through character setup and rendered Julian's opening dialogue outside the inn. At the original 30 fps, the game requested present interval 2 at 60 Hz. At rest in the opening scene, the host logged a median frame time of 33.33 ms and p95 of 33.46 ms over 300 frames, with about 800 MB resident and 736 MB of Metal allocations. FMOD opened a six-channel AudioOut stream. The run emitted no `[RED]` lines.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x0`, 4 GiB address layout | The NPDM declares no system resource. The game opened a 3.14 GiB heap in the 3.25 GiB heap region. |
| `depth_mode zero` | The game sets the NVN near depth to zero. The offline pipeline archive uses the same vertex entry point as the live renderer. |
| `romfs_marker Data/StreamingAssets/data.bin` | This game archive identifies the bundled RomFS. |

The splitter found 620 shaders (309 vertex, 299 pixel and 12 compute) in Unity's `Data` files and `main`. All 620 compiled for Mac and iOS.

The packaged Mac host opened the bundled pipeline archive and rendered the startup sequence using the app's bundled resources.

## Frame rate

The profile defaults to the experimental **60 fps** mode. Select **30 fps** in the launcher or set `DM_FPS_TARGET=30` for a direct host launch to restore the original rate. At 60 fps the host sets `QualitySettings.vSyncCount` to one and the game asks for present interval one. [Shared Unity detector](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

Changing the Unity setting alone plays the opening at roughly double speed. `GameMain.Update` submits transient draws and advances game timers on each call. Running the entire callback every other frame produced empty frames between draws. The correction keeps drawing each frame. It advances script timers, opening logo timers, SpriteStudio frame indices, field character positions and scripted camera scroll every other frame. It also adjusts the per-draw increment of fades and transitions that already count in 60 Hz units.

The rewriter locates the game functions by fingerprint and validates the patched instructions and direct script call sites. All 17 sites matched in Switch 1.0.0 and 1.0.2. If a build lacks a required match, the native frame target override stays disabled. The adjustments follow frame cadence, so a sustained drop below 60 fps can slow the corrected timers.

On the Apple M6 Mac mini, the packaged 1.0.2 app averaged 60.0 fps over four seconds of the opening, up from 29.9 fps at the original setting. The median frame interval fell from 33.33 to 16.67 ms. Captures around 13 and 18 seconds showed the same opening scenes at both rates. Earlier 1.0.2 tests logged 26–28 draw calls per frame at both rates and reached Julian's opening dialogue on a fresh save at 60 fps.

## Mac controls

Press J (A) to advance from the intro to the title, then select **New Game**. Choose **No** when asked to start with previous data. Select a character, keep or edit the name, then select the star and signature weapon. Press J to advance dialogue, K (B) to go back, and use WASD or the arrow keys for directional input. `DM_METAL_HUD=1` enables the performance overlay.

## Open

- Player movement, combat, and saving and reloading still need a gameplay check. Special battle and minigame timing at 60 fps remains unverified.
- The unsigned iOS build needs an iPhone test. The base Switch build has not been tested.
