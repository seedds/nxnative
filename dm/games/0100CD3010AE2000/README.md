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

## Frame rate

Two independent limits apply with NVN already at interval one. In the 1.3.0 language menu, changing only the setting gave 45.4 fps, changing only the renderer stayed near 30 fps, and changing both gave 60.0 fps.

- [ini_defaults.tsv](ini_defaults.tsv) raises `sys_maxfps` from 30 to 60 in the staged `engine/config/nx.cfg`.
- [patches.py](patches.py) changes the high half of the renderer's 0.022-second minimum from `0x3cb4` to `0x3c87`, retaining the low half `0x3958` for a 16.51 ms minimum. The constructor stores the period at `+0x8c8`. The render thread compares it with elapsed time and sleeps for the remainder.

One [function fingerprint](../../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds) matched uniquely on 1.3.0 and v0. The instructions are at `main+0x13c8554` and `main+0x138a8a4` respectively, with the elapsed-time comparisons at `main+0x13c2928` and `main+0x1384c78`. Only 1.3.0 was played.

On the M4 Pro in the windowed Mac development host with Metal HUD, Basic Training went from **30.0 fps** (450 displayed frames, 2601–3050) to **59.7 fps** (900 frames, 4251–5150). Median display time fell from 33.33 to 16.67 ms. Both samples lasted about 15 seconds. The patched run included a right-stick turn. Before the sample, frames 3985 and 3986 took 456 and 474 ms entering the scene while Metal built new pipelines.

The tutorial warning ran at comparable speed. From the return to 25 draws after the 29-draw fade to the 3-draw black screen took 12.63 seconds at stock speed (frames 2051–2430) and 12.75 seconds patched (3159–3924).

## Open

- One fresh save stopped at frame 1098 on confirming English. The main thread waited for a renderer flush (`main+0x14329cc` via `main+0x1354fe0`) while RenderThread waited at `main+0x12690dc` on a mutex owned by the main thread. Two further fresh saves reached training, including one with confirmation at frame 1095. The trigger remains unknown.
- The host reported `nvnDeviceApplyDeferredFinalizes` at startup and [conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization) (`nvnCommandBufferSetConservativeRasterDilate`, now implemented on the host; retest open) in training. Neither blocked that run. Later missions, including the Canyon tile, and iOS remain untested.
