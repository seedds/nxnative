# BOXBOY! + BOXGIRL! (`010018300D006000`)

Switch update 1.0.1 (`v65536`), Nintendo SDK 6.4.2, Unity 2017.4.16f1 IL2CPP, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The Mac run logged a 3.14 GiB guest heap in a 3.25 GiB region. The NPDM declares no system resource. |
| `shader_groups /Data/=data` | The existing [Unity reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles) reads the shaders in the game's UnityFS bundles and player data. |

## Shaders

Both the playtested app and the registered-profile build compiled 621 distinct shader targets, including 309 vertex, 300 pixel and 12 compute stages. The regenerated shader map, facts and pair tables matched the playtested app’s tables byte for byte.

## Mac playtest

Open the packaged app in Finder and continue from the title screen into the puzzle stages. A 43-minute playtest on Apple M6 and macOS 27.0.1 used the same profile values in a provisional build from `e237dca70272` (shader chain `8a3bc2cc8e34`). A DualSense controller connected as player 1. The host exited normally with no `[RED]` lines. Across 520 windows of 300 frames, the median window p50 was 16.67 ms and the median window p95 was 16.88 ms. The longest frame was 433 ms during startup, when the audio log also recorded 17 underruns. iPhone gameplay still needs validation.
