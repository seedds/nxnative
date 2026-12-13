# Crysis Remastered

Switch, `0100E66010ADE000`, update v524288 (1.8.0), Saber's CryEngine port, SDK 10.8.0, NVN.

## Profile

The game requests a 2.60 GiB heap. The profile leaves 2.625 GiB for it and 1.875 GiB for aliases. During the first 15 seconds in `nnMain`, allocations reached 0.69 GiB into that alias region. The NPDM requests 16 MiB of system resource. The game sets zero-to-one depth at startup.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). Four sites mask pointers to 39 bits. At `main+0x2840760`, CryEngine masks x8 with `0x7fffffffff` and loads through the result at `main+0x2840768` if nonzero. `mem_39bit on` keeps the Mac allocations in range.
- [CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives). The split found 11,822 shaders. Five raw tiles failed CRC checks in the Harbor, Ice, Rescue and Village `terraintexture.pak` archives. Each archive lists only 64 `.raw` tiles.

## Mac gameplay

On a fresh save, select English, press Plus at the autosave notice and title screen, then choose Campaign → New Game → Normal. Let the opening of **Contact** play through the aircraft sequence. During the skydive, pressing Down at the night vision prompt switched the view to green and brought up the battery gauge.

On an M4 Pro running macOS 27.2.1 with the windowed host and Metal HUD, the skydive averaged **30.0 fps** over 450 frames (9300–9749, 14.98 seconds), including the night vision toggle. Median frame time was 33.30 ms. The game ships with `sys_maxfps = 30` in `engine/config/console_nx.cfg`. The profile leaves it unchanged.

## Open

The host reported two unimplemented NVN calls, `nvnDeviceApplyDeferredFinalizes` and [`nvnCommandBufferSetConservativeRasterDilate`](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented). Neither blocked the opening. No missing shaders were logged with the compiled libraries. Later resource lifetime, rendering in the levels with tile warnings, and iOS remain unverified.
