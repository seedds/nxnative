# SANABI (`01000AA018F24000`)

Switch update 1.0.11 (`v720896`) uses Unity 2019.4.41f1 IL2CPP, FMOD and NVN 55.15 from Nintendo SDK 14.3.1. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared host and rewriter.

## Build and boot

The NSP script built all 2,909 shader stages for the Mac. It found 2,898 in Unity assets under `Data` and 11 GLSLC stages in `main`. The game selects near-zero NVN depth, which the profile uses for pipeline prebuilds. In the first 15 seconds of `nnMain`, the application's memory regions reached 3.92 GiB into its 4.38 GiB alias region.

## Mac testing

On 2026-12-05, the development host booted from an empty save, opened Main Story and advanced the opening dialogue. A second run skipped the rest of the dialogue and reached the first movement tutorial, where the player stood still for the sample. Both runs used an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2 build 27B52), a 1920×1080 game window with the Metal HUD, and the game's default 60 Hz present pacing. Both exited cleanly without `[RED]` lines.

| Scene | Sample | On-screen FPS |
| --- | ---: | ---: |
| Title screen | 10 s | 60.0 |
| Opening dialogue | 10 s | 60.0 |
| First movement tutorial, standing still | 10 s | 60.0 |

Each sample contained 600 presented frames. On the first launch, Metal pipeline creation during the move from menu to story caused a frame to take 167 ms. Resident memory held near 2.1 GB during the tutorial. Audio was enabled and the second run logged three short underruns during the opening, totaling 11.3 ms of inserted silence. Movement and combat, later chapters, the spin-off, the base release and iOS remain unverified. Final Mac and iOS builds were skipped.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. Choose Start Game, Main Story and New Game.
