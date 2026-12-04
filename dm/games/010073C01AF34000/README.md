# LEGO Horizon Adventures (`010073C01AF34000`)

Switch update 1.4.0 (`v262144`), Nintendo SDK 16.2.0, Unreal Engine 5, Wwise and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1400000` | The NPDM declares 20 MiB of system resource. The Mac playtest used the host's 64 GiB alias region and mapped approximately 1 GiB of that region during the session. |
| `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | Split the engine and game shader archives. The [IoStore patch reader](../../../docs/reference/shaders.md#iostore-patch-containers-keep-their-shader-groups-in-the-base-container) resolves groups across the base and update containers. The Mac package compiled all 20,880 shader targets. |
| `depth_mode zero` | The game sets near depth to zero during startup. The offline pipeline archive uses that mode. |

## Mac playtest

Completed the prologue with one DualSense controller on Apple M6 and macOS 27.0.1. The provisional app used source `40cb584772cc` and shader chain `854f46101cd4`. The host logged about 29,400 presented frames at roughly 30 FPS, committed 13 saves and exited with status 0 after quitting from the Home prompt. The median 300-frame window had a p50 of 33.36 ms and a p95 of 34.80 ms. The longest frame was 1.94 seconds during shader-library and pipeline setup. The audio log reported zero underruns. The host cached 686 pipeline bases at exit.

The host reported both add-ons. In-game add-on unlocks, later levels, co-op and iPhone gameplay remain unverified.
