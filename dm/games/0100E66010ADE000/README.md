# Crysis Remastered

Switch, `0100E66010ADE000`, update v524288 (1.8.0), Saber's CryEngine port, SDK 10.8.0, NVN.

## Profile

The game requests a 2.60 GiB heap. The profile leaves 2.625 GiB for it and 1.875 GiB for aliases. During the first 15 seconds in `nnMain`, allocations reached 0.69 GiB into that alias region. The NPDM requests 16 MiB of system resource. The game sets zero-to-one depth at startup.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). Four sites mask pointers to 39 bits. At `main+0x2840760`, CryEngine masks x8 with `0x7fffffffff` and loads through the result at `main+0x2840768` if nonzero. `mem_39bit on` keeps the Mac allocations in range.
- [CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives). The split found 11,822 shaders. Five raw tiles failed CRC checks in the Harbor, Ice, Rescue and Village `terraintexture.pak` archives. Each archive lists only 64 `.raw` tiles.

## Mac gameplay

On a fresh save, select English, press Plus at the autosave notice and title screen, then choose Campaign → New Game → Normal. Let the opening of **Contact** play through the aircraft sequence. During the skydive, pressing Down at the night vision prompt switched the view to green and brought up the battery gauge.

## Frame rate

Two limits apply even though NVN already presents at interval one. In 1.8.0 the renderer change alone left the menu at 30 fps. Raising only `sys_maxfps` gave 45.4 fps. Together they reached 60 fps.

- [ini_defaults.tsv](ini_defaults.tsv) raises `sys_maxfps` from 30 to 60 in the staged `engine/config/console_nx.cfg`.
- [patches.py](patches.py) changes the high half of the renderer's minimum frame duration from `0x3cb4` to `0x3c87`, keeping the low half `0x3958`. This shortens the minimum from 22 to 16.51 ms. The constructor stores it at offset `+0x8c8` (1.8.0 address `main+0x3ccf6a0`). The render thread compares it with elapsed time at `main+0x284d2d0` and sleeps for the difference.

The [function matcher](../../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds) found one constructor per version, with the instruction at `main+0x2847f4c` on 1.8.0 and `main+0x661d00` on v0. The base game has the same store and elapsed-time check (`main+0x28648c4`) and accepts the same configuration change. It was checked offline only. Neither constructor matched the local Crysis 2 or 3 Remastered updates.

On an M4 Pro with macOS 27.2.1, the windowed Mac host and Metal HUD, the Contact skydive went from **30.0 fps** (450 frames, 9300–9749) to **59.7 fps** (896 frames, 14070–14965). Both samples covered about 15 seconds including the night vision toggle. Median frame time fell from 33.30 to 16.67 ms. The longest patched frame took 36.07 ms.

The opening advanced at the same speed. The first burst above 3,500 draws in the island sequence and the spike above 6,000 draws entering the aircraft interior were 51.96 seconds apart originally and 51.97 seconds apart patched. From the latter spike to the next one above 3,500 draws at the end of the dive took 113.89 and 113.66 seconds respectively.

## Open

The host reported two unimplemented NVN calls, `nvnDeviceApplyDeferredFinalizes` and [`nvnCommandBufferSetConservativeRasterDilate`](../../../docs/reference/rendering.md#conservative-rasterization) (now implemented on the host; retest open). Neither blocked the opening. No missing shaders were logged with the compiled libraries. Later resource lifetime, rendering in the levels with tile warnings, and iOS remain unverified.
