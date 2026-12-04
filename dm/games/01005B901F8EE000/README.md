# LEGO Voyagers (`01005B901F8EE000`)

Switch update 1.1.0 (`v262144`), Nintendo SDK 18.3.2, Unity 2022.3.52f1 IL2CPP, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000` | The NPDM declares 16 MiB of system resource. The Mac host used a 64 GiB alias region and logged mappings up to offset +6.01 GiB during Chapter 1. An iPhone build needs its own address-region check. |
| `shader_groups /Data/=data /.nrr/=nrr /nro/=nro /.nrs/=nrs` | The [Unity reader](../../../docs/reference/shaders.md#unity-20203-shader-objects-in-unityfs-bundles) handles the Unity assets. The split also scans the module paths. The Mac package compiled all 5,191 shader targets. |
| `depth_mode zero` | The game sets near depth to zero during startup. The offline pipeline archive uses that mode. |

## Mac playtest

Completed Chapter 1 in two-player local co-op with two DualSense controllers on Apple M6 and macOS 27.0.1. Game networking was off. The provisional Mac package used `230a4668aaf6` and shader chain `c530e37ad90e`. The host reported the Full Version Unlocker and loaded the [Epic Online Services NRO offline](../../../docs/reference/services.md#online-sdks-in-nros).

The session lasted about seven and a half minutes. The host logged about 25,200 presented frames, a median window p50 of 16.68 ms and p95 of 17.12 ms, 15 save commits, and exit status 0 after quitting from the Home prompt. The log recorded a 5.22-second frame and one thread-suspend warning early in the session. Audio reported 132 underruns in the first callback window and zero in later windows. The host saved 54 pipeline bases on exit. Later chapters, online play and iPhone gameplay remain unverified.
