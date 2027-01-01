# Resident Evil 7 Biohazard Gold Edition (`0400101024F7A000`)

Switch 2, Capcom's RE Engine, Havok and Wwise. SDK 20.5.15 (`Ounce`), NVN2 API 231.30. The tested NUP is named `v131072` and stores the complete build as `v0` with no display version metadata. The profile registers the main build ID in that container.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | These modules and the host's hooks supply the game's imports. The two other subsdks are unused. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | Unpatched startup reservations reach 38.79 GiB into the alias region (32.00 GiB at `main+0x5ff74d4` and 6.64 GiB at `main+0x72ba25c`), which previously faulted at `main+0x602702c` under 4.38 GiB. The engine-wide `alias_only` rule in `dm/tools/engine_patches.py` ([RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2)) shrinks the virtual allocator (`main+0x5fc97e4`) to 1.25 GiB and caps both `QueryMemoryInfo` GPU budget functions (`main+0x5fcb978`, `main+0x73eafe4`) at 2.75 GiB on iOS (`+4.14 GiB` reach inside the standard 4.375 GiB unentitled free-signed iPhone alias region); Mac restores the original 32 GiB / 6.64 GiB layout automatically under its 128 GiB alias region. The heap check reported 0.12 GiB. |
| `app_pool 0x240000000`, `sys_resource 0x1400000` | The Switch 2 application pool is 9 GiB. The NPDM declares 20 MiB of system resource, enabling virtual address memory. |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib`, `shader_groups re_chunk=sdf` | The three RE Engine PAKs contain [SDF shader definitions](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks). |
| `depth_mode zero` | The game selects near = 0 at NVN device initialization. |

The profile uses the shared host and rewriter. [Game profile](game.tsv)

## Mac validation

The development build ran from an empty save through first-start setup, the opening videos and the first controllable outdoor scene. The camera responded to the right-stick prompt. Peak startup reservations still reached only 38.79 GiB with the 40 GiB alias override. The run took about five minutes with the Metal HUD enabled.

On an Apple M6 Mac mini with 16 GB, macOS 27.2.1 and Xcode 27.2, the 1280×720 drawable reached **59.9 fps** in a 10-second standing sample outdoors after the camera check. The opening video reached **60.0 fps** over 10 seconds. These use display-link present targets. Median game frame time was 16.67 ms outdoors. Pipeline prebuild was off, and first-use compilation caused a 1.35 s hitch at a scene transition.

- **Free-signed iPhone 4.375 GiB alias layout (`DM_ALIAS_SIZE=0x118000000`):** with the 3-cut engine-wide `alias_only` rule (`main+0x5fc97e4`, `main+0x5fcb978`, `main+0x73eafe4`), the rewritten binary booted cleanly to frame 2100 at **60.0 fps** (frame time p50 **16.66–16.67 ms**) with total alias reach **`+4.14 GiB`** inside `4.375 GiB` (virtual allocator mapped `0x22610000` / end `0x25e20000` = 606 MiB inside 1.25 GiB; GPU pool 2.75 GiB; total mapped physical memory 3.48–3.50 GiB; resident 2,842–3,099 MB). Under the default 128 GiB Mac alias region, `loader.c` logged `main: 3 cuts for a small alias region undone` and restored the original 32.00 GiB + 6.64 GiB layout (`+38.79 GiB`).

## Shaders

The split found 43,590 shaders and 81,173 variation pairs. On chain `14a172aebdec`, the gameplay build translated 43,572 shaders. The 18 rejected pixel shaders all came from `FowardVisibility` or `FowardVisibility2`, and the tested opening requested none of them. All 18 compiled into Mac Metal libraries in a focused build on chain `6cd714702b19` after the shared decoder gained support for the uniform bitmask instruction. [UBMSK](../../../docs/reference/shaders.md#ampere-bmsk-and-the-read-of-a-covered-pixel)

## Found on this game

- [RE Engine's 32 GiB virtual allocator and 6.9 GiB GPU pool on Switch 2](../../../docs/reference/memory.md#re-engines-32-gib-virtual-allocator-and-69-gib-gpu-pool-on-switch-2): engine-wide `alias_only` rule (`main+0x5fc97e4`, `main+0x5fcb978`, `main+0x73eafe4`) brings startup alias reach from `+38.79 GiB` to `+4.14 GiB` inside the standard 4.375 GiB free-signed iPhone alias region without `extended-virtual-addressing`.

## Open

- Later gameplay and on-device free-signed iPhone validation remain open.
- Eight compute shaders (FSR3's luma pyramid, local exposure, four depth downsamplers and two inpainting passes) use [push-constant image handles (`c[24]`)](../../../docs/reference/shaders.md#images-with-their-handle-in-nvn2-push-constants-c24); decoded by `img_push` / `NVN_RB_IMGQ` on chain `bb98d64bede3`, pending rebuild/retest in later scenes or non-DLSS graphics modes.
- The game enables [float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), which Metal cannot reproduce on floating-point overflow. The opening showed no visible artifact from it.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports an 18-minute check of the profile build on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **54–60 fps** in the forest at 1.4–2.4 GB. Longer play remains untested.
