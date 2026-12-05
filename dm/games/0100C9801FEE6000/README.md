# Yakuza Kiwami (`0100C9801FEE6000`)

The [profile](game.tsv) registers Switch update 1.01 (`v65536`). It uses Nintendo SDK 18.3.2, NVN and CRIWARE. The build rewrites the one minigame NRO registered by the RomFS NRR. The game selects near-zero NVN depth, which the profile also selects for pipeline prebuilds.

## Address space

The NPDM declares 64 MiB of system resource. The game makes a 32 GiB reservation returning to `main+0x6b630` and puts other regions on either side. In the first 15 seconds, the reservations reached +33.65 GiB within the Mac's 64 GiB alias region. The profile sets a 36 GiB alias region to preserve the original allocation layout and keeps the Switch's 3.21 GiB application pool. iOS needs sufficient virtual address space for that layout. Device compatibility is unverified.

## Mac build and playtest

On 2026-12-05, the development build on an M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52) compiled all 2,462 shader stages and prebuilt 544 graphics pipeline bases. A windowed run with the Metal HUD and the profile's 36 GiB alias size reached the first playable street in Kamurocho from a fresh save.

With Kiryu standing still at the first Peace Finance objective, the display link took 300 frames in 10 seconds (**30.0 FPS**) at 1280 × 720 with the game's original pacing. The median and 99th-percentile times between display-link targets were both 33.33 ms. The run logged no missing shaders or `[RED]` lines. The longest cold transition frame took 430 ms, with 236 ms of pipeline work. The intro logged two audio underruns totaling 5 ms.

Later chapters, save reload and the minigame remain untested. Final Mac and iOS packages were skipped.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. On the keyboard, press **J** for **A**, **Return** for **+** and **WASD** for the left stick.

## Found on this game

- [SLLZ-compressed shaders in PARC archives and the executable](../../../docs/reference/shaders.md#sllz-compressed-shaders-in-parc-archives-and-the-executable).
