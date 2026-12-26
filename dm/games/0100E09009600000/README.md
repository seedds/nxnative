# ibb & obb (`0100E09009600000`)

Switch base 1.0.0 (`v0`), Nintendo SDK 9.3.0, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The Mac host logged a 3.14 GiB guest heap in a 3.25 GiB region. The NPDM declares no system resource. |
| `shader_groups` | The loose GLSLC files under `shaders/`, `octarine/` and `test/` are scanned using the provisional build's RomFS groups. |

## Shaders

The playtested app built all 51 shader targets (21 vertex, 30 pixel). The shader tables record the split from that build. The first run compiled pipelines on demand and saved 48 pipeline bases on exit.

## Mac playtest

Open the packaged app and connect two controllers for local co-op. A December 3, 2026 playtest on Apple M6 with macOS 27.0.1 used two DualSense controllers, assigned to players 1 and 2. The app used the same profile settings in a provisional build from `5727e09bcb7c` with shader chain `da51882ee408`.

The host ran for about 42 minutes and 40 seconds through 153,300 logged frames, then exited with status 0 after quitting from the Home prompt. The log contained no `[RED]` lines. Across 511 windows of 300 frames, the median window p50 was 16.68 ms and the median window p95 was 16.85 ms. The largest startup frame was 620 ms at 7.6 seconds, and the largest frame after the first minute was 101 ms at 10 minutes and 49 seconds. Audio reported zero underruns in 255 sampled windows. iPhone gameplay is pending.
