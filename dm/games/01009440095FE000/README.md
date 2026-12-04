# Pode (`01009440095FE000`)

Switch update 2.0.0 (`v262144`), Nintendo SDK 4.5.0, Unity 2017.4.1f1 IL2CPP, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The layout gives the guest a 3328 MiB heap region. The NPDM declares no system resource. |
| `shader_groups /Data/=data` | The [Unity reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles) handles the game's Unity assets. The Mac package compiled all 13,174 shader targets. |

## Mac playtest

Played Pode for about five minutes on Apple M6 and macOS 27.0.1 with the provisional app from `f316f3a2be4f` (shader chain `a9991526bbf5`). The host logged about 12,000 presented frames at around 60 FPS, 10 save commits, zero reported audio underruns and a clean exit from the Home prompt. The median 300-frame window had a p50 of 16.68 ms and a p95 of 17.46 ms. The longest logged frame was 1.25 seconds. The host saved 122 pipeline bases on exit.

Two DualSense controllers connected. The game requested one player, and the host routed the second controller's input to player 1. Independent two-player co-op, later gameplay and iPhone gameplay remain unverified.
