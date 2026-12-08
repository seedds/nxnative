# Shantae: Risky's Revenge - Director's Cut (`0100ADA012370000`)

Update 1.01 (v65536) uses WayForward's engine on NVN, FMOD for game audio and NintendoSDK_movie for the publisher logo. The game loads `main`, `subsdk0` and `sdk` (SDK 9.3.1). The profile registers the tested update.

## What it needs

- The SDK requests a `0xa7a00000`-byte heap at boot. The host's existing accounting includes the 537 MB of BSS in `main`. The profile reserves 2,816 MiB for the heap within a 3.5 GiB reservation and records the NPDM's zero-byte system resource.
- The existing GLSLC scanner reads 644 unique shaders from `_wfshaders.pak` (310 vertex, 334 pixel), all of which compile on the Mac. `global.pak` is the RomFS marker.

## On the Mac

Build with `scripts/build_ipa_from_nsp.py --platform mac`. Use its printed run command with `DM_METAL_HUD=1`. Press A (J on the keyboard) at the title, then select File A and press A again. The opening camera pans down from the sky. Press A to advance the dialogue.

On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the Mac host played through the logo with sound and rendered file select, the opening area, sprites and dialogue. A fresh slot wrote `data0.sav`.

## Found on this game

- **The logo stalled when the AVC input queue filled.** Five consecutive Mac retry boots completed the logo with decoder tracing off. [AVC input slots let an interleaved stream reach its audio](../../../docs/reference/movies.md#avc-input-slots-let-an-interleaved-stream-reach-its-audio)
- **The opening pauses when the game loses focus.** The original blue screen appeared after the game's focus notification. The game handles it at `main+0xe08c8` and pauses the scene while the border keeps drawing. Two scripted loss-and-return tests paused the camera during the opening and resumed the scene into the dialogue. Click the game window to resume.

## Open

- Later areas, save reload and iPhone gameplay still need validation.
