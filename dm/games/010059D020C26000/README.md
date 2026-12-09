# MARVEL Cosmic Invasion (`010059D020C26000`)

Switch update 1.10 (`v589824`, title screen `1.0.0.14793 - 10`), SDK 20.5.29. Tribute Games' ParisEngine uses FNA on .NET NativeAOT, Vulkan for graphics, and FMOD for audio.

The opening of New York City, “Road to Annihilation,” averaged 59.96 fps over 1,500 Vulkan presents in 25.02 s on an Apple M6 Mac mini running macOS 27.2.1. Captain America stood still outside the Daily Bugle while enemies moved. The frame, including the game HUD, rendered at 1920×1080. The run logged no skipped draws, and the audio output reported no underruns during the sample. The title and intro each averaged 60 fps over 30-second samples on the same Mac.

## What it needs

- `main` and `sdk`. The host answers `vkGetInstanceProcAddr` and the Vulkan calls resolved through it. The Switch Vulkan and unused OpenGL drivers stay unloaded. The existing NRO path loads the game's EOS module.
- The NPDM declares 16 MiB of system resources. The unconfigured game reserves 40 GiB through `StandardAllocator` (`main+0x518280`) and 20 GiB for .NET's garbage collector (`main+0x102cb8`). To fit the 4.375 GiB compact alias region used on iOS, the profile uses the host's existing `stdalloc_cap` and .NET's `DOTNET_GCRegionRange` to reserve 2.5 GiB and 1.5 GiB respectively. With `DM_ALIAS_SIZE=0x118000000`, the Mac host booted and the initial regions fit within 4.07 GiB. Clearing only the GC setting reproduced an SDK abort at `sdk+0x1447f4`. [Allocator and GC controls](../../../docs/reference/memory.md#net-nativeaot-malloc-and-the-gc-region-range)
- Both supplied DLC packages contain licences. The NSP script extracted indices 1 and 2.

## Shaders

The merged RomFS contains `.fxb` effect files (13 in base `v0`, 14 in `1.0.6`, 15 in `1.10`) plus stock FNA effects embedded in `main`. FNA3D / MojoShader translates them to SPIR-V and creates Vulkan shader modules lazily on first draw. The NSP script uses [the capture list](vk_capture.tsv) to capture startup modules into `vk_shaders.metallib`; any gameplay or update shader absent from the offline library is translated and compiled on demand by the host's [Vulkan runtime SPIR-V fallback](../../../docs/reference/rendering.md#vulkan-runtime-spir-v-fallback).

## Mac route

Use the base NSP and `v589824` with the NSP script's `--platform mac`. Run the printed development command with `DM_METAL_HUD=1` for the HUD. At the title screen press A (J on the Mac keyboard), review the licence on a fresh save, and dismiss any announcements. Choose **Campaign**, **New Game**, **No** at the prologue prompt, then **New York City**. Confirm Captain America and Nova to start the mission.

- 2026-12-08, MacBook Pro M4 Pro: update `1.0.6` (`v327680`) built with only two offline startup shaders; Stage 1 gameplay compiled the three additional gameplay modules (`2ae3c4521ead02c0`, `f301c86b4b626bd7`, `3d6296bf81fb83cf`) on demand via the runtime SPIR-V fallback, rendering Nova and the HUD with 0 skipped draws and 0 `[RED]` lines across 3,000 frames.

## Found on this game

- **Vulkan runtime SPIR-V fallback** (`dm/gfx/vk/vk_spirv.cpp`, `dm/gfx/vk/hle_vk.m`): translates and compiles SPIR-V modules absent from `vk_shaders.metallib` on demand on both macOS and iOS; [Vulkan runtime SPIR-V fallback](../../../docs/reference/rendering.md#vulkan-runtime-spir-v-fallback) (resolved [issue #3830](https://github.com/seedds/nxnative/issues/3830)).

## Open

- The prologue, later campaign sections, local co-op and DLC characters are untested. The bundled EOS module logged a missing overlay file and network timeouts. Online play is untested.
- Base build `1.0.0.11890` (`v0`) on the reporter's Mac app and iOS are awaiting retest; the compact-region run checks address sizing on macOS.
