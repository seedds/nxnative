# Hollow Knight: Silksong – Nintendo Switch 2 Edition (`040013C00E930000`)

Display version 1.0.30000, supplied as the NUP's base record (`v0`). Unity 6000.0.50f1 IL2CPP and FMOD on Nintendo SDK 20.5.14 and NVN2 API 231.30. See the [original Switch edition](../010013C00E930000/README.md) for its separate profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | This SDK includes the movie library. The Switch 2 build ships no separate movie module. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | Unity maps its own address regions. The shared SDK rule reduces the node area when running with the smaller alias region. |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | The Switch 2 application pool is 9 GiB. The NPDM declares 16 MiB of system resource and enables virtual address memory. |
| `romfs_marker Data/globalgamemanagers`, `shader_groups /Data/=data` | Unity assets are under `Data/`, including 2,068 Addressables bundles in `StreamingAssets/aa/Switch2`. |
| `depth_mode zero` | The game sets near = 0 when initializing its NVN device. |

## Mac validation

The Mac development host played through the opening cinematic and reached Moss Grotto from a fresh save. Hold A at the Bind prompt, use the left stick to move, B to jump and Y to attack. The playtest exercised those controls and created the first slot's restore data. The 4.375 GiB alias region reached +3.50 GiB in the first room with the shared node-area cut active.

The Mac shader build compiled all 2,450 stage shaders on chain `2a6cb62569e4` and the opening run reported no missing shaders. FMOD used one polling 48 kHz stereo stream. The Mac run used an Apple M6 with macOS 27.2.1, Xcode 27.2, a 2560×1440 drawable and a 3840×2160 game image during play.

In 10 seconds standing in Moss Grotto after moving and attacking, the visible window showed 57.5 fps. The median game frame took 16.67 ms and the 95th percentile was 16.84 ms. The opening cinematic showed 30.0 fps. The repeat with PCM capture and screenshots disabled reached 59.9 game frames per second in the same room with a 34.3 ms maximum frame time. The window was covered for that sample, so the host paced frames by its clock. The repeat logged no audio underruns.

## Found on this game

- [NUP files compressed with LZ4B](../../../docs/reference/packing.md#a-nup-with-lz4b-files-stops-at-codec-2).
- [Unity's Switch 2 shader program header](../../../docs/reference/shaders.md#unitys-switch-2-shader-program-header).
- [Virtual audio output enumeration, format queries and polling streams](../../../docs/reference/audio.md#enumerating-virtual-audio-outputs-and-opening-a-polling-stream).

## Open

- The visible capture run recorded up to 316 ms between frames in Moss Grotto and some audio underruns around the opening cinematic. The repeat ran with different capture and window conditions, so the cause remains unconfirmed.
- Later areas and iOS gameplay remain unverified.
