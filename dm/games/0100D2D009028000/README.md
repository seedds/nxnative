# INSIDE (`0100D2D009028000`)

The registered build merges the base NSP with update 1.0.3 (`v196608`). The game uses Unity 5.6.4p2 IL2CPP, Wwise and NVN 53.313 from Nintendo SDK 3.5.2. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The NPDM declares no system resource, which disables virtual address memory. The host's 3.25 GiB heap region fits the 3.14 GiB heap requested at startup. The SDK and movie module are the same builds used by [Night in the Woods](../0100921006A04000/README.md). The SDK uses the existing [address-region node area rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area).

All 2,246 shader stages compiled for the Mac. The split found 2,230 in Unity assets under `Data` and 16 in `main`. The game selects near-zero NVN depth, which the profile also selects for pipeline prebuilds.

The first run with no prewarm list or pipeline archive spent 12.7 seconds in one frame compiling pipelines as the opening forest loaded. With the [1,142-pipeline seed](pso_manifest.tsv.gz) recorded from that run, a fresh Mac run with an empty per-game archive prepared the pipelines in 3.7 seconds before the first frame. The forest load compiled no pipelines on the submit thread, and the stall warning did not recur. The development build's prebuilt archive reduced preparation to 1.1 seconds.

## Mac playtest

On 2026-12-05, the development host loaded the opening forest from a fresh save and responded to scripted movement input. After moving the boy to the right, the window's display link took 300 frames in a 10-second sample while he stood still (**30.0 FPS**). Frame time was 33.33 ms median and 33.42 ms at the 99th percentile. The run used the game's native 30 FPS pacing, 1920×1080 output and the Metal HUD on an M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52). The gameplay run logged zero audio underruns, missing shaders or `[RED]` lines.

Later areas, save and reload, and iOS device gameplay remain unverified. Final Mac and iOS packages were skipped.

## Frame rate

INSIDE requests NVN present interval 2, or 30 fps at 60 Hz. The profile defaults to 60 fps using the host's [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode). The launcher can select 30 fps with **Frame rate** (`DM_FPS_TARGET=30` in a development run).

On 1.0.3, the same timed walk from fresh saves ended just left of the same tree at both rates. The player positions in the screenshots were within about 20 pixels after aligning nearby ground details. In the following 10-second standing sample on the M6 Mac mini at 1920×1080, the display link took 299 frames with stock pacing (**29.9 FPS**, 33.33 ms median) and 598 frames with the profile (**59.8 FPS**, 16.67 ms median). Both runs had zero audio underruns and `[RED]` lines.

The base NSP (1.0.0, `v0`) inherited the two frame-rate settings through the derived profile. It reached the same scene and also measured **59.8 FPS** with a 16.67 ms median in the 10-second standing sample.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. After the forest appears behind the title, press **B** (**K** on the Mac keyboard) to begin. Use the left stick or **A** and **D** on the keyboard to move.
