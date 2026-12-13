# Crysis 3 Remastered

Switch, `0100CD3010AE2000`, update v262144 (1.3.0), Saber's CryEngine port, SDK 10.8.0, NVN.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). CryEngine's lock-free lists use only the low 39 bits of a pointer. `mem_39bit on` keeps the heap, stacks and alias region below that limit on Mac.
- [CPCK shader caches](../../../docs/reference/shaders.md#cryengines-cpck-shader-caches-in-backslash-named-pak-archives). The engine and level archives include the colour grading shader needed for the 3D scene behind the HUD.
- [CryNetwork](../../../docs/reference/services.md#so_no_offload-and-so_no_ddp-are-accepted) needs the local socket manager even for the offline tutorial.
- **Resolved for packing.** The original NSP extraction passed NCA verification. Two Deflate placeholders (`Libs/Particles/test.txt` and `Shaders/LensOptics.ext`) have zero bytes in both size fields. In `c3/levels/canyon/terraintexture.pak`, `tile7_7.raw` declares a 512 × 512 image of 786,440 bytes including its header. Its stream ends at 783,084 bytes with a different CRC. The scanner recognizes terrain data without decoding the pixels. The game files stay unchanged.

## Mac gameplay

On macOS 27.2.1 (M4 Pro), the game requested a 2.60 GiB heap in a 2.625 GiB region and selected zero-to-one depth. The strict shader split found 3,149 shaders and all compiled for Mac. The prewarm list included 65 keys outside this map. No missing shader was reported in play.

Confirm English, press Plus at the autosave and title screens, and confirm brightness and safe area. Choose Campaign → New Campaign → Recruit → Yes for the tutorial. In Virtual Training Mode the skyline, ground reflections and HUD rendered. Moving the right stick turned the view at the “Look Up” prompt.

In the windowed Mac development host with Metal HUD enabled, standing still in Basic Training measured **30.0 fps** at the stock cap. Frames 2601–3050 spanned 15.000 seconds of display time (`@presented_ms`, median 33.33 ms, maximum 50.0 ms).

## Open

- One fresh save stopped at frame 1098 on confirming English. The main thread waited for a renderer flush (`main+0x14329cc` via `main+0x1354fe0`) while RenderThread waited at `main+0x12690dc` on a mutex owned by the main thread. Two further fresh saves reached training, including one with confirmation at frame 1095. The trigger remains unknown.
- The host reported `nvnDeviceApplyDeferredFinalizes` at startup and [conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented) (`nvnCommandBufferSetConservativeRasterDilate`) in training. Neither blocked that run. Later missions, including the Canyon tile, and iOS remain untested.
