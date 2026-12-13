# Crysis 2 Remastered

Switch, `0100582010AE0000`, update v196608 (1.3.0), Saber's CryEngine port, SDK 10.8.0, NVN. Tested with the English language setting on an M4 Pro Mac.

## Profile

The 2.60 GiB heap request fits a 2.625 GiB heap region. The NPDM reserves 16 MiB of system resource. The game sets the NVN depth range to zero-to-one at startup. No game code patches are needed.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). The provisional host placed the heap and stacks past 2³⁹. At `main+0x2f68cc8`, `ands x21, x8, #0x7fffffffff` reduced `0x100de1ed800` to `0xde1ed800`. The load through x21 at `main+0x2f68cd0` faulted. With `mem_39bit on`, the heap, stacks and a 16 GiB alias region fit below 2³⁹ on the test run.
- [CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives). All 9,016 Mac shaders compiled. The splitter flagged `gamecrysis2/gamedata.pak` because `libs/Particles/test.txt` declares Deflate with zero compressed and uncompressed bytes. The archive has no .fxcb or .cfxb entries.
- [CryNetwork](../../../docs/reference/services.md#so_no_offload-and-so_no_ddp-are-accepted) uses the host's existing socket support.

## Mac gameplay

On a fresh save, press Plus at the autosave screen, then Down and A for Campaign. Choose New Campaign and Recruit, then press A when the loading movie offers to enter the game. In **In at the Deep End**, wait for the “Look around” prompt aboard USS Nautilus. Moving the right stick changed the view and cleared the prompt.

The windowed development host with Metal HUD measured **30.0 fps** during that interaction (M4 Pro, 450 frames, 4100–4549, about 15 seconds, no dropped presents in the NVN timing log). No missing shaders were reported in the full-library run.

## Open

The host reported `nvnDeviceApplyDeferredFinalizes` at startup and [conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented) in the mission (`nvnCommandBufferSetConservativeRasterDilate`). Neither blocked the opening. Their effect on later rendering and resource lifetime is unknown. Later missions and iOS remain untested.
