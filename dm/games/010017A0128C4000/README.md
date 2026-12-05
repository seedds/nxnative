# JoJo's Bizarre Adventure: All-Star Battle R (`010017A0128C4000`)

Switch update 2.3.3 (`v1048576`) uses CyberConnect2's engine, CRIWARE and NVN from Nintendo SDK 13.3.2. The [profile](game.tsv) loads `main`, NintendoSDK_movie (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares 32 MiB of system resource. The game requests a 2.01 GiB heap, which fits in the profile's 2.125 GiB heap region. The startup address-region check found no additional reservations to size.
- The existing shader readers pick up 365 stages from `data/` and two from `main`, for 161 vertex, 181 pixel and 25 compute stages. Most of the RomFS is in CRI CPK archives.
- The 12 supplied add-ons are license-only. The host reported all 12 indexes during startup.

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints. J on the Mac keyboard maps to A. The first launch prompts to create a save and presents Bandai Namco's license agreement. The opening tutorial's controls pages lead to Jonathan Joestar versus Will A. Zeppeli. Set `DM_METAL_HUD=1` to show the performance HUD.

## Mac verification

The development build compiled all 367 shader stages with Xcode 27.2 (27B52). On an Apple M6 Mac mini running macOS 27.2.1 (26B131), the headless boot reached frame 600. The visible run created a fresh save, played the tutorial intro and reached the fight and its results screen. Audio output contained non-silent samples. The runs showed no crashes, missing shaders or pipeline errors.

The tutorial fight at Dio's Castle averaged **29.8 on-screen FPS** during five seconds with Jonathan standing against the CPU-controlled Zeppeli. The median and 95th-percentile display intervals were 33.33 ms, with a 133.33 ms maximum and zero discarded presents. The game used its native pacing and presented a 1920×1080 image in a 2560×1440 drawable. Logs, frame timings and screenshots are in `<NSP folder>/010017A0128C4000_build/run/boot-smoke/`.

The castle load logs a skipped buffer-to-texture copy at mip level 8 of an eight-level texture. In a traced Practice run at Dio's Castle, the game requested one upload past the declared mip range on each of 59 textures. The first skipped copy (`main+0xa78a68`) specified mip 8 for a 2048×1024 BC3 texture with eight levels. The Metal texture had the same dimensions and level count. The existing bounds check skipped the extra uploads. The arena, fighters and HUD rendered in both runs, with no visible defect attributed to the skipped mips. The trace is in `run/copy-check/` beside `run/boot-smoke/`.

Other stages and modes beyond the tutorial and Practice, the standalone base version, and iOS remain untested. Final Mac and iOS builds were skipped.
