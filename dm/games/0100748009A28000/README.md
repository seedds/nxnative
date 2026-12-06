# Manual Samuel (`0100748009A28000`)

The registered Switch build is the base NSP, 1.0.0 (`v0`). It uses Unity 5.6.4p2 IL2CPP with FMOD, Nintendo SDK 3.5.3 and NVN API 53.313. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares no system resource, so the profile reports virtual address memory disabled. The game requests a 3.14 GiB heap within the 3.25 GiB heap region.
- The SDK matches the existing [VammManager rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area).

## Shaders

The existing Unity reader and GLSLC scanner split 487 shaders, 471 from `Data` and 16 from `main`. All 240 vertex, 235 pixel and 12 compute shaders compiled for the Mac development host. The game requests present interval 1 at 60 Hz.

The [prewarm seed](pso_manifest.tsv.gz) records 15 render pipelines from startup through the first café tutorial. On the M4 Pro, the seed prepared all 15 before the first frame in 128 ms. Submit-thread pipeline compilation through frame 300 fell from 126 ms on a fresh boot with prewarm off to 0 ms with the seed.

## Mac check

Press A (J on the Mac keyboard) to continue past the Joy-Con notice, start at the title, select an empty slot and choose **Single Player**, **Story Mode**, then **New Game**. Hold B (K) at the opening skip prompt. At the café, press D-pad Up (Up arrow) when the game prompts Sam to get up.

The M4 Pro development host on macOS 27.2.1 with Xcode 27.2 reached the first café tutorial at 1920×1080 and responded to D-pad Up. In the 300 frames ending at frame 3300, median frame time was 16.67 ms and p95 was 16.93 ms. The route had no red diagnostics, and the stereo AudioOut stream reported zero underruns.

## Open

- One run paused for 7.2 s in submit and present after the intro-skip input. The same input timing from a fresh save did not reproduce the pause. The cause is unknown.
- Later chapters, motion controls, co-op and iOS device gameplay remain untested. Final Mac and iOS packages were skipped.
