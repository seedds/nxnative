# Valkyria Chronicles 4 (`01005C600AC68000`)

The registered build is the Western Switch base game, 1.0.0 (`v0`). It uses Sega's Fenrir engine with CRIWARE, Nintendo SDK 4.5.0 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares no system resource. The game requests a 3.14 GiB heap within the standard 3.25 GiB heap region. The SDK uses the existing [VammManager rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area).
- The game sets zero-to-one depth and an upper-left window origin. The profile records `depth_mode=zero` so offline pipeline preparation uses the game's depth mode. The full virtual pad provides the D-pad used to select units in Command Mode.
- The existing [Fenrir shader reader](../../../docs/reference/shaders.md#gzip-wrapped-bnsh-records-in-fenrir-shader-packages) found 6,712 shaders in `FEN_0000.CPK` and 158 in `main`. All 3,435 vertex and 3,435 pixel shaders compiled for the Mac development host.

## Frame rate

Fenrir selects present interval two at startup and when entering scenes. Its timing setter also configures the simulation to advance by two 60 Hz ticks per update. Raising the display rate alone leaves that simulation step in place. The effective step identified in Hazerou's 60 fps cheat helped locate the engine's timing setters. [Original cheat notes](https://raw.githubusercontent.com/ChanseyIsTheBest/NX-60FPS-RES-GFX-Cheats/main/titles/01005C600AC68000/Valkyria%20Chronicles%204.txt)

The profile targets 60 fps. After each present, the [frame-step patch](patches.py) uses Fenrir's setters to apply the host's next one- or two-tick step to presentation and simulation, preserving any game-authored speed multiplier. The host uses two ticks when it falls back to 30 fps or plays a 30 fps movie. Set `DM_FPS_TARGET=30` for a 30 fps cap or `DM_FPS_TARGET=0` for the original timing.

The rewriter requires a unique match for the frame routine and all three timing routines. It reads the data addresses from the matched code. Rewriting a copy of the Western 1.0.0 executable with a different build ID produced identical patched code. Western 1.0.0 is the release tested in gameplay.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the run command it prints. On a fresh save, press A (J on the Mac) to leave the title movie, then select **New Game** and a difficulty. Minus (Tab) skips the opening movie and the following cutscene. Continue with A to reach the Command Mode tutorial.

The Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2) rendered the title, opening and prologue battle at 1280×720 with the Metal HUD enabled. Before the frame-step patch, a windowless replay reached the Command Mode tutorial and responded to input. At the command map, the 300-frame window ending at frame 4,800 had a median of 33.36 ms and p95 of 34.06 ms.

At the 60 fps target, the windowed prologue battle held 16.67 ms median and 17.54 ms p95 over a steady 300-frame interval. The host switched to 30 fps for the opening movie and returned to 60 fps afterward. A windowless replay measured one tick in Fenrir's timing fields during steady gameplay and two during the movie. Both the 30 fps cap and the original timing also kept a two-tick step at the title. In a separate windowless replay, the step counter recorded 30.00 seconds of game time in 30.00 seconds of wall time over 1,800 frames. The runs had no red diagnostics.

The supplied 12 DLC entries were recognized and mounted at startup. The windowed audio output reported no underruns over its first 34,000 device callbacks.

## Open

- One windowed run had opening-movie stalls of up to 3.50 s. The stalls did not recur windowless or on a second windowed run, which decoded 2,162 pictures from 2,162 packets before the skip. A separate 1.50 s startup pause coincided with opening the USB audio output on the second windowed run. The causes of the pauses are unconfirmed.
- A windowed 60 fps run also had intermittent GPU stalls that caused frames to miss the target. The windowless replay held 60 fps during its steady sections.
- Later missions, DLC gameplay and iOS device gameplay await testing. Final Mac and iOS packages were skipped.
