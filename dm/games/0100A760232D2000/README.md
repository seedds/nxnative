# LEGO Party! (`0100A760232D2000`)

Switch update 1.6.62 (`v524288`), Nintendo SDK 21.4.7, Unity IL2CPP, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The Mac package included the Pre-Order Pack add-on `0100A760232D3001` (`v0`).

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x10000000` | The NPDM declares 256 MiB of system resource and the game maps its memory in the alias region instead of setting a heap. The initial 15-second region check reached alias +1.84 GB within the 4.375 GiB alias region. |
| `depth_mode zero` | The region-check boot observed the game choosing zero-to-one depth; offline pipeline bases need the same mode. |
| `shader_groups /Data/=data` | The existing [Unity shader reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles) handles the assets. All 16,998 Mac shader targets compiled. |

## Mac playtest

The December 3 session on Apple M6 and macOS 27.0.1 used the provisional app from `2da152b29d08` (shader chain `8a3bc2cc8e34`). The game requested present interval 2, and the host retained the original pacing: 17,400 logged frames (about 9.7 minutes at 30 FPS), nine save commits and a clean exit from the Home prompt. Median 300-frame window p50 and p95 were 33.35 ms and 34.015 ms; the longest logged frame was 768.26 ms. The host wrote 280 pipeline bases on exit. No `[RED]` diagnostics were logged.

One DualSense connected as player 1. The host reported one owned add-on content index. Local multiplayer, the add-on content in gameplay, later gameplay and iPhone gameplay remain unverified.

## Found on this game

- **Open:** the first 2,000 audio callbacks logged 92 underruns (456.3 ms of zero padding). The subsequent 58 reported callback windows had none. The cause of the startup underruns is not established.
- **Current:** advanced haptic players were unavailable on both handles of player 1 (`NSCocoaErrorDomain 4097`); the front end reported falling back to plain players. Actual rumble output was not independently verified.
