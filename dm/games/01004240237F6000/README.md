# Biped 2 (`01004240237F6000`)

Switch update 2.0.1 (`v393216`), Nintendo SDK 20.5.15, Unity IL2CPP, Wwise and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000` | These are the tested survey values. The NPDM declares 16 MiB of system resource. The Mac playtest used a 64 GiB host alias region and mapped up to +2.75 GiB in that session. |
| `shader_groups /Data/=data /.nrr/=nrr /nro/=nro /.nrs/=nrs` | The [Unity reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles) handles the Unity assets. The split also scans the module paths. The Mac pack compiled 100,344 shader targets. |
| `depth_mode zero` | The game sets near depth to zero during startup. The offline pipeline archive uses that mode. |

## Mac playtest

Open the packaged Mac app, confirm the agreement on a fresh save, then choose New Game. The Mac playtest used these settings in a provisional build from `a4d0469cec30` (chain `9b855bd11295`) with game networking off. The session logged 11,400 presented frames at about 30 FPS, committed four saves and exited normally from the Home prompt. The longest logged frame was 1.23 seconds during early shader-library and pipeline work. The host cached 118 new pipeline bases on exit. Co-op, online play and iPhone gameplay remain unverified.

## Found on this game

- [Online SDKs in NROs](../../../docs/reference/services.md#online-sdks-in-nros). An older pack with a legacy refused manifest row aborted with Result `0x216`. The repacked Mac app registered the NRR and loaded the Epic Online Services NRO with game networking off.
