# Crysis 2 Remastered

Switch, `0100582010AE0000`, update v196608 (1.3.0), Saber's CryEngine port, SDK 10.8.0, NVN. Tested with the English language setting on an M4 Pro Mac.

## Profile

The 2.60 GiB heap request fits a 2.625 GiB heap region. The NPDM reserves 16 MiB of system resource. The game sets the NVN depth range to zero-to-one at startup. The only code change is for the frame rate.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). The provisional host placed the heap and stacks past 2³⁹. At `main+0x2f68cc8`, `ands x21, x8, #0x7fffffffff` reduced `0x100de1ed800` to `0xde1ed800`. The load through x21 at `main+0x2f68cd0` faulted. With `mem_39bit on`, the heap, stacks and a 16 GiB alias region fit below 2³⁹ on the test run.
- [CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives). All 9,016 Mac shaders compiled. The splitter flagged `gamecrysis2/gamedata.pak` because `libs/Particles/test.txt` declares Deflate with zero compressed and uncompressed bytes. The archive has no .fxcb or .cfxb entries.
- [CryNetwork](../../../docs/reference/services.md#so_no_offload-and-so_no_ddp-are-accepted) uses the host's existing socket support.

## Mac gameplay

On a fresh save, confirm English and the brightness setting. Press Plus at the autosave screen, then Down and A for Campaign. Choose New Campaign and Recruit, then press A when the loading movie offers to enter the game. In **In at the Deep End**, wait for the “Look around” prompt aboard USS Nautilus. Moving the right stick changed the view and cleared the prompt.

## Frame rate

Two independent limits hold 1.3.0 to 30 fps. NVN already uses interval one. Changing either limit alone left the menu at 30 fps. Changing both reached 60 fps there.

- [ini_defaults.tsv](ini_defaults.tsv) sets CryEngine's `sys_maxfps` from 30 to 60 in the staged `engine/config/console_nx.cfg`. The renderer looks up `sys_MaxFPS` at `main+0x2f581a4` and reads it at `main+0x2f571fc`.
- [patches.py](patches.py) halves the renderer's separate minimum frame duration. A write watch caught the constructor storing 0.033 seconds at object offset `+0xa78` (`main+0x2f705f0`). The render thread compares that field with elapsed time at `main+0x2f68254` and sleeps for the remainder. Changing the high half of the float to make 0.0165 seconds preserves that check and the game's own clock.

The [function matcher](../../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds) found the constructor uniquely on 1.3.0 (cut at `main+0x2f705d8`) and v0 (`main+0x2f363a8`). Both store the same constant at the same offset and use the same elapsed-time check. The rewriter produced identical code for 1.3.0 with its build ID changed. The base game was checked offline only. Other titles have not been verified to advance at normal speed with this change.

On an M4 Pro with the windowed Mac host and Metal HUD, the “Look around” interaction went from **30.0 fps** (450 frames) to **59.5 fps** (893 frames in 15 seconds, frames 7016–7908, six missed presents). Median frame time fell from 33.31 to 16.67 ms. The longest frame took 88 ms. Two spikes above 650 draws around the transition into the submarine were 18.2 seconds apart at 30 fps and 17.9 seconds apart at 60 fps. The right stick still cleared the prompt. No missing shaders were reported.

## Open

The host reported `nvnDeviceApplyDeferredFinalizes` at startup and [conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization) in the mission (`nvnCommandBufferSetConservativeRasterDilate`, now implemented on the host; retest open). Neither blocked the opening. Their effect on later rendering and resource lifetime is unknown. Later missions and iOS remain untested.
