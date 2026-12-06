# Sayonara Wild Hearts (`010010A00A95E000`)

Switch update 1.3.3 (v458752) over the base game. Unity 2018.2.17f1 IL2CPP with FMOD, Nintendo SDK 6.4.0, and NVN 53.310. The modules are `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## Profile

The NPDM declares no system resource. Unity requests a 3.14 GB heap, which fits the 3.25 GB heap region in the [profile](game.tsv). The game sets the window origin to upper left, depth near plane to zero, and present interval to one. The profile records the depth mode for offline pipeline prebuild. The host uses the mode set by the game at runtime.

The standard shader split reads Unity shader objects under `Data/` and four embedded GLSLC outputs in `main`. All 1,533 Mac shader libraries built with Xcode 27.2 (762 vertex, 759 pixel, 12 compute).

## Mac verification

The development host booted from an empty save on an Apple M6 Mac mini (macOS 27.2.1), reached the title screen, and entered Clair De Lune. The skateboard progressed through Bittersweet Starway and collected hearts without steering input. The runs used the Metal HUD, a 1920×1080 game image, and the game's original 60 Hz present pacing. The gameplay run had no `[RED]` lines or logged audio underruns.

| Scene | Sample | On-screen FPS |
| --- | ---: | ---: |
| Title screen | 10 s | 60.0 (600 frames) |
| Bittersweet Starway in Clair De Lune | 9 s | 60.0 (540 frames) |

The longest frame during startup pipeline creation was 3.9 s with an empty pipeline archive and 0.64 s on a run reusing that archive. The gameplay sample was taken after startup. Final Mac and iOS builds were skipped. The base release on its own, the rest of the game, and iOS remain unchecked.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. After the intro, press A (J on the Mac keyboard) for Start Game, then A again for Play on Clair De Lune.
