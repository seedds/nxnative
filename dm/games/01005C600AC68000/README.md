# Valkyria Chronicles 4 (`01005C600AC68000`)

The registered build is the Western Switch base game, 1.0.0 (`v0`). It uses Sega's Fenrir engine with CRIWARE, Nintendo SDK 4.5.0 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares no system resource. The game requests a 3.14 GiB heap within the standard 3.25 GiB heap region. The SDK uses the existing [VammManager rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area).
- The game sets zero-to-one depth and an upper-left window origin. The profile records `depth_mode=zero` so offline pipeline preparation uses the game's depth mode. The full virtual pad provides the D-pad used to select units in Command Mode.
- The existing [Fenrir shader reader](../../../docs/reference/shaders.md#gzip-wrapped-bnsh-records-in-fenrir-shader-packages) found 6,712 shaders in `FEN_0000.CPK` and 158 in `main`. All 3,435 vertex and 3,435 pixel shaders compiled for the Mac development host.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the run command it prints. On a fresh save, press A (J on the Mac) to leave the title movie, then select **New Game** and a difficulty. Minus (Tab) skips the opening movie and the following cutscene. Continue with A to reach the Command Mode tutorial.

The Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2) rendered the title, opening and prologue battle at 1280×720 with the Metal HUD enabled. A windowless replay reached the Command Mode tutorial and responded to input. At the command map, the 300-frame window ending at frame 4,800 had a median of 33.36 ms and p95 of 34.06 ms. The two battle runs had no red diagnostics.

The supplied 12 DLC entries were recognized and mounted at startup. The windowed audio output reported no underruns over its first 34,000 device callbacks.

## Open

- One windowed run had opening-movie stalls of up to 3.50 s. The stalls did not recur windowless or on a second windowed run, which decoded 2,162 pictures from 2,162 packets before the skip. A separate 1.50 s startup pause coincided with opening the USB audio output on the second windowed run. The causes of the pauses are unconfirmed.
- Later missions, DLC gameplay and iOS device gameplay await testing. Final Mac and iOS packages were skipped.
