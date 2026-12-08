# MARVEL Cosmic Invasion (`010059D020C26000`)

Switch update 1.10 (`v589824`, title screen `1.0.0.14793 - 10`), SDK 20.5.29. Tribute Games' ParisEngine uses FNA on .NET NativeAOT, Vulkan for graphics, and FMOD for audio.

The opening of New York City, “Road to Annihilation,” averaged 59.96 fps over 1,500 Vulkan presents in 25.02 s on an Apple M6 Mac mini running macOS 27.2.1. Captain America stood still outside the Daily Bugle while enemies moved. The frame, including the game HUD, rendered at 1920×1080. The run logged no skipped draws, and the audio output reported no underruns during the sample. The title and intro each averaged 60 fps over 30-second samples on the same Mac.

## What it needs

- `main` and `sdk`. The host answers `vkGetInstanceProcAddr` and the Vulkan calls resolved through it. The Switch Vulkan and unused OpenGL drivers stay unloaded. The existing NRO path loads the game's EOS module.
- The NPDM declares 16 MiB of system resources. The unconfigured game reserves 40 GiB through `StandardAllocator` (`main+0x518280`) and 20 GiB for .NET's garbage collector (`main+0x102cb8`). To fit the 4.375 GiB compact alias region used on iOS, the profile uses the host's existing `stdalloc_cap` and .NET's `DOTNET_GCRegionRange` to reserve 2.5 GiB and 1.5 GiB respectively. With `DM_ALIAS_SIZE=0x118000000`, the Mac host booted and the initial regions fit within 4.07 GiB. Clearing only the GC setting reproduced an SDK abort at `sdk+0x1447f4`. [Allocator and GC controls](../../../docs/reference/memory.md#net-nativeaot-malloc-and-the-gc-region-range)
- Both supplied DLC packages contain licences. The NSP script extracted indices 1 and 2.

## Shaders

The merged RomFS contains 15 `.fxb` effect files. The game creates SPIR-V modules at runtime. The NSP script uses [the capture list](vk_capture.tsv) to wait for the four modules generated before the licence prompt. The first launch past the prompt captured one more fragment shader (`3d6296bf81fb83cf`). All five translated for the Mac, and the first mission's opening requested no further modules.

For a fresh development build, add `DM_VK_CAPTURE='<build directory>/extract/v589824/vk_capture'` to the printed Mac run command before the `dmhost` executable. Proceed through the licence prompt to the campaign menu, then quit. Rerun the NSP script with `--platform mac` to translate the additional captured shader. An existing capture of all five is reused on subsequent builds.

## Mac route

Use the base NSP and `v589824` with the NSP script's `--platform mac`. Run the printed development command with `DM_METAL_HUD=1` for the HUD. At the title screen press A (J on the Mac keyboard), review the licence on a fresh save, and dismiss any announcements. Choose **Campaign**, **New Game**, **No** at the prologue prompt, then **New York City**. Confirm Captain America and Nova to start the mission.

## Open

- The prologue, later campaign sections, local co-op and DLC characters are untested. The bundled EOS module logged a missing overlay file and network timeouts. Online play is untested.
- A player using the older build `1.0.0.11890` in a Mac app reported invisible heroes. The log shows skipped draws with two additional missing shader keys, `28292666d988be3d` and `f70244b505683e90`. [Issue #3830](https://github.com/seedds/nxnative/issues/3830)
- The base build and iOS are untested. The compact-region run checks address sizing on macOS.
