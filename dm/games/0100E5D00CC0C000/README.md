# Unravel TWO (`0100E5D00CC0C000`)

Update 1.0.1 (`v65536`) over the Switch base game, Nintendo SDK 6.4.0, PhyreEngine, FMOD and NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The existing loader supplies the imports needed from the GLSLC module.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_reserve 0xf0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `sys_resource 0x0` | The NPDM declares no system resource. The game requested a 2.98 GiB heap on the tested Mac layout, which has a 3 GiB heap region. |
| `shader_groups /NVNKits/=nvnkits /NVN/=nvn` | The shader split reads the indexed Phyre effects from [split KIT archives](../../../docs/reference/shaders.md#phyre-effects-in-split-kit-archives). |

## Shaders

The full Mac build compiled 2,629 distinct shaders, including 438 vertex, 1,793 pixel and 398 compute stages.

## Mac playtest

Open the packaged app in Finder and proceed from the title into gameplay with a controller. The registered profile passed a Mac gameplay session on Apple M6, macOS 27.0.1, built from `2727c6f40aa8` with this profile and shader chain `e885e184f677`. Two DualSense controllers were recognized. The session ran for about 87 minutes and exited cleanly with no `[RED]` lines. Across 519 windows of 300 frames, the median window p50 was 33.35 ms and p95 was 33.39 ms. A first-use burst of 74 pipelines coincided with a 349.8 ms hitch. Audio logged one underrun across 1.04 million callbacks.
