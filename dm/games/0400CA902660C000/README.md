# Devil May Cry 5 (`0400CA902660C000`)

Switch 2, v1.1.0 from the NUP's `v0` record. Capcom's RE Engine uses Havok and Wwise on Nintendo SDK 21.4.3 (`Ounce`) and NVN2 API 231.39. The Mac development host reached the first controllable scene of Nero's prologue. The [profile](game.tsv) uses the shared host and rewriter.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | `subsdk2` is NintendoSDK_movie. The host supplies the imports `main` needs from `subsdk0` (C / libc) and `subsdk1` (NintendoSDK_DLSS). |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | Unpatched startup reservations reach 38.61 GiB into the alias region (32.00 GiB at `main+0x5b29ef4` and 6.47 GiB at `main+0x6c9e010`). The engine-wide `alias_only` rule in `dm/tools/engine_patches.py` ([RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2)) shrinks the virtual allocator (`main+0x5b0ae20`) to 1.25 GiB and caps both `QueryMemoryInfo` GPU budget functions (`main+0x5b0cc80`, `main+0x6dbc018`) at 2.75 GiB on iOS (`+4.14 GiB` reach inside the standard 4.375 GiB unentitled free-signed iPhone alias region); Mac restores the original 32 GiB / 6.47 GiB layout automatically under its 128 GiB alias region. The heap request was 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x1400000` | The Switch 2 application pool is 9 GiB. The NPDM declares 20 MiB of system resource and enables virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The two RE Engine PAKs contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The boot log shows the game selecting near = 0 at NVN device initialization. |

## Mac validation

First-start setup includes the age prompt and a data collection agreement. Scroll to the bottom to reveal the consent choices. On the title screen, press A, select Nero/Dante/V, and start the campaign. The standing sample was taken at the start of the prologue without moving Nero.

The split found 103,322 shaders. The development library compiled all 719 shaders selected for the tested route on chain `6cd714702b19`. An earlier library was missing shaders for the first-start UI, the campaign-selection background, and parts of Nero's model. The expanded library rendered the agreement text, the campaign-selection background, and Nero's model. The final standing run reported no missing shader loads.

On an Apple M6 Mac at a 1280×720 drawable (macOS 27.2.1, Xcode 27.2), the title and the standing prologue each reached **60.0 fps** in a 10-second display-link sample. Median game frame time in the prologue was 16.66 ms. Two Metal residency commits took 103 and 152 ms during loading, before the measurement.

- **Free-signed iPhone 4.375 GiB alias layout (`DM_ALIAS_SIZE=0x118000000`):** with the 3-cut engine-wide `alias_only` rule (`main+0x5b0ae20`, `main+0x5b0cc80`, `main+0x6dbc018`), the rewritten binary booted cleanly to frame 2100 at **60.0 fps** (frame time p50 **16.66–16.67 ms**) with total alias reach **`+4.14 GiB`** inside `4.375 GiB` (virtual allocator mapped `0x1db50000` / end `0x22400000` = 548 MiB inside 1.25 GiB; GPU pool 2.75 GiB; total mapped physical memory 3.25–3.58 GiB; resident 2,021–2,249 MB). Under the default 128 GiB Mac alias region, `loader.c` logged `main: 3 cuts for a small alias region undone` and restored the original 32.00 GiB + 6.47 GiB layout (`+38.61 GiB`).

## Found on this game

- [RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2): engine-wide `alias_only` rule (`main+0x5b0ae20`, `main+0x5b0cc80`, `main+0x6dbc018`) brings startup alias reach from `+38.61 GiB` to `+4.14 GiB` inside the standard 4.375 GiB free-signed iPhone alias region without `extended-virtual-addressing`.

## Open

- The full shader library, later gameplay, and on-device free-signed iPhone validation remain open.
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on overflow. The checked scenes showed no visible effect from it.
