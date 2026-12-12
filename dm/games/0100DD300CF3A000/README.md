# Timespinner (`0100DD300CF3A000`)

The profile registers Switch update 1.0.2 (`v131072`) over the base NSP. The game uses FNA on .NET NativeAOT. Its SDL GPU backend selects Vulkan with Nintendo SDK 19.3.3. The host supplies Vulkan and loads `main` and `sdk`. [Game profile](game.tsv)

## Address space

The NPDM declares 16 MiB of system resources. With the Mac's 64 GiB alias region, the game's `StandardAllocator` reserves 40 GiB from `main+0x321120` and .NET's garbage collector reserves 20 GiB from `main+0xf7808`. Together with the smaller regions, they reach alias +60.09 GiB at boot.

In the 4.375 GiB compact layout, the default allocator cap leaves about 256 MiB for later reservations, and the guest exits before its first frame. The profile uses the existing `stdalloc_cap` and `DOTNET_GCRegionRange` controls to give malloc 2.5 GiB and the GC 1.5 GiB. With the same capped host and the GC setting cleared, the guest still exits before its first frame. With both settings, the compact layout reaches the title and loads a new game. [NativeAOT address reservations](../../../docs/reference/memory.md#net-nativeaot-malloc-and-the-gc-region-range)

## Shaders

The NSP script captures four SPIR-V modules at startup. All four compiled into the Mac Vulkan library. The host can compile further modules on demand. [Capture list](vk_capture.tsv), [Vulkan runtime SPIR-V fallback](../../../docs/reference/rendering.md#vulkan-runtime-spir-v-fallback)

## Mac verification and frame rate

On an Apple M4 Pro MacBook Pro running macOS 27.2.1, the development host loaded a fresh Normal Mode game with `DM_ALIAS_SIZE=0x118000000` and `DM_STACK_SIZE=0x10000000`. Live address reservations reached alias +4.07 GiB. Both the title and gameplay runs exited cleanly with zero `[RED]` lines and zero skipped Vulkan draws. The first run logged one 2.7 ms audio underrun during the opening dialogue. The replay through the first playable scene logged zero underruns.

Press A (J on the default Mac keyboard layout) at the title, confirm the language on a fresh save, and choose **New Game** and **Normal Mode**. In the opening cutscene, press Start twice to skip to the first playable area.

The samples count frames shown by Metal, with audio and the Metal HUD enabled, a 1920 × 1080 game image and a 2560 × 1440 drawable.

| Scene | Frames shown | Sample | Displayed FPS |
|---|---:|---:|---:|
| Title screen | 600 | 10.034 s | 59.80 |
| Lunais standing in the first playable area | 900 | 15.083 s | 59.67 |

Final Mac app and iOS IPA builds were skipped. The standalone base version, later gameplay and iOS runtime are unverified.
