# Devil May Cry 5 (`0400CA902660C000`)

Switch 2, v1.1.0 from the NUP's `v0` record. Capcom's RE Engine uses Havok and Wwise on Nintendo SDK 21.4.3 (`Ounce`) and NVN2 API 231.39. The Mac development host reached the first controllable scene of Nero's prologue. The [profile](game.tsv) uses the shared host and rewriter.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | `subsdk2` is NintendoSDK_movie. The host supplies the imports `main` needs from `subsdk0` (C / libc) and `subsdk1` (NintendoSDK_DLSS). |
| `mem_reserve 0xA28000000`, `mem_alias 0xA00000000`, `mem_stack 0x10000000` | Startup reserves 32 GiB at `main+0x5b29ef4` and another 6.47 GiB at `main+0x6c9e010`, reaching 38.61 GiB into the alias region. The 40 GiB layout reached the prologue on the Mac. The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x1400000` | The Switch 2 application pool is 9 GiB. The NPDM declares 20 MiB of system resource and enables virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The two RE Engine PAKs contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN device initialization. |

## Mac validation

First-start setup includes the age prompt and a data collection agreement. Scroll to the bottom to reveal the consent choices. On the title screen, press A, select Nero/Dante/V, and start the campaign. The standing sample was taken at the start of the prologue without moving Nero.

The split found 103,322 shaders. The development library compiled all 719 shaders selected for the tested route on chain `6cd714702b19`. An earlier library was missing shaders for the first-start UI, the campaign-selection background, and parts of Nero's model. The expanded library rendered the agreement text, the campaign-selection background, and Nero's model. The final standing run reported no missing shader loads.

On an Apple M6 Mac at a 1280×720 drawable (macOS 27.2.1, Xcode 27.2), the title and the standing prologue each reached **60.0 fps** in a 10-second display-link sample. Median game frame time in the prologue was 16.66 ms. Two Metal residency commits took 103 and 152 ms during loading, before the measurement.

## Open

- The full shader library, later gameplay, and iOS remain unverified. The Mac run exercised the 40 GiB alias layout. A device still needs to confirm it can reserve that address space.
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on overflow. The checked scenes showed no visible effect from it.
