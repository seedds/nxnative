# Yakuza Kiwami (`0100C9801FEE6000`)

The [profile](game.tsv) registers Switch update 1.01 (`v65536`). It uses Nintendo SDK 18.3.2, NVN and CRIWARE. The build rewrites the one minigame NRO registered by the RomFS NRR. The game selects near-zero NVN depth, which the profile also selects for pipeline prebuilds.

## Address space

The NPDM declares 64 MiB of system resource. The game makes a 32 GiB reservation returning to `main+0x6b630` and puts other regions on either side. In the first 15 seconds, the reservations reached +33.65 GiB within the Mac's 64 GiB alias region. The profile sets a 36 GiB alias region to preserve the original allocation layout and keeps the Switch's 3.21 GiB application pool. iOS needs sufficient virtual address space for that layout. Device compatibility is unverified.

## Mac build and playtest

On 2026-12-05, the development build on an M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52) compiled all 2,462 shader stages and prebuilt 544 graphics pipeline bases. A windowed run with the Metal HUD and the profile's 36 GiB alias size reached the first playable street in Kamurocho from a fresh save.

The original run logged no missing shaders or `[RED]` lines. The longest cold transition frame took 430 ms, with 236 ms of pipeline work. The intro logged two audio underruns totaling 5 ms.

Later chapters, save reload and the minigame remain untested. Final Mac and iOS packages were skipped.

## Frame rate

The engine starts at two display ticks per frame and seeds its interval stack with the same default. It pushes scene-specific intervals onto that stack and restores the previous value when they end. The [patch](patches.py) sets both defaults to one tick in the initializer, leaving the push and pop behavior in place. The engine still passes its chosen interval to NVN and advances the gameplay clock using elapsed seconds.

The rewriter matches the entire initializer and checks both original instructions before applying the pair. Version 1.00 has the same two initializations as 1.01 at different addresses. Both fingerprints are enrolled. A build with a different initializer keeps its original timing and the rewriter reports the missed match.

The original 1.01 run held **30.0 FPS** at 1280 × 720 with Kiryu standing at the first Peace Finance objective in Kamurocho. The 10-second sample had median and 99th-percentile display-link intervals of 33.33 ms.

With the patch, 1.01 held **60.0 FPS** at the same spot and resolution on the same M6 Mac mini. The display link took 600 frames in 10 seconds. The median and 99th-percentile intervals were both 16.67 ms. The gameplay clock advanced 10.20 seconds over 10.20 seconds of wall time. The opening cutscenes still requested two display ticks per frame, and the street restored the one-tick default. The run logged no missing shaders or `[RED]` lines. The intro logged eight audio underruns totaling 20 ms, with zero during the street sample.

The base 1.00 executable passed the rewrite check. The patched playtest used 1.01.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. On the keyboard, press **J** for **A**, **Return** for **+** and **WASD** for the left stick.

## Found on this game

- [SLLZ-compressed shaders in PARC archives and the executable](../../../docs/reference/shaders.md#sllz-compressed-shaders-in-parc-archives-and-the-executable).
