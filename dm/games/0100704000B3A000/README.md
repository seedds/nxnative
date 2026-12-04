# Snipperclips – Cut it out, together! (`0100704000B3A000`)

Switch update 1.1.0 (`v65536`), Nintendo SDK 1.7.0, Unity IL2CPP, FMOD and NVN. The profile loads `main`, `subsdk0` through `subsdk4`, and `sdk`. The Mac package also included add-on content `0100704000B3B001` (`v0`).

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The layout gives the guest a 3328 MiB heap region; the NPDM declares no system resource. |
| `shader_groups /Data/=data` | The Unity assets are handled by the existing [Unity shader reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles). The Mac package compiled all 649 shader targets. |

## Mac playtest

The December 3 session on Apple M6 and macOS 27.0.1 used the provisional Mac app from `e237dca70272` (shader chain `8a3bc2cc8e34`). It logged 33,900 frames (about 9.4 minutes at 60 FPS), four save commits, zero reported audio underruns and a clean exit from the Home prompt. The median 300-frame window had a p50 of 16.68 ms and a p95 of 18.16 ms; the longest logged frame was 90.28 ms. The host saved 42 pipeline bases on exit.

Two DualSense controllers connected as players 1 and 2; the game enabled controller IDs for four players, Handheld and Other. The host reported one owned add-on content index. Independent co-op actions, add-on levels, later gameplay and iPhone gameplay remain unverified.

## Found on this game

- **Current:** two `[RED]` lookups of `nvnDeviceWaitForError` at startup, the non-blocking SDK 1 diagnostic also seen in [Rayman Legends](../01005FF002E2A000/README.md#rendering). Gameplay continued.
- **Current:** player 1's advanced haptic players were unavailable on both handles (`NSCocoaErrorDomain 4097`); the front end reported falling back to plain players. Rumble output was not independently verified.
