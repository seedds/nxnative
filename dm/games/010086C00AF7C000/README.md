# Yo-kai Watch 4 PuraPura (`010086C00AF7C000`)

The [profile](game.tsv) registers Switch update 2.2.0 (`v917504`). Level-5's engine uses Nintendo SDK 7.3.2, NVN and CRIWARE. The game offers Japanese, Simplified Chinese and Traditional Chinese. The supplied add-on content is mounted as `aoc100:` at startup.

## What it needs

- The NPDM declares no system resource. The game requested a 3.14 GiB heap within the 3.25 GiB heap region on the Mac.
- The existing [HBH1 reader](../../../docs/reference/shaders.md#level-5-hbh1-shader-files) finds 1,337 shaders in `data/nx/shader/shader.cpk` and 16 in loose files beside it. All 1,353 compiled for the Mac on shader chain `87a4d946e0bb` with Xcode 27.2. The game sets an upper-left window origin and near = 0 depth mode.

## Frame rate

Update 2.2.0 defaults to 60 fps through the [Level-5 startup interval](../../../docs/reference/frame-rate.md#level-5s-startup-frame-interval). Set `DM_FPS_TARGET=30` for two vblanks or `DM_FPS_TARGET=0` for the game's original timing. The game caches this setting at startup.

On an Apple M6 Mac mini running macOS 27.2.1, 10-second samples from the same Chapter 1 bedroom autosave at 1920×1080 showed 30.0 versus 60.0 fps on screen (30.0 versus 59.9 fps submitted). P95 submitted frame time fell from 34.05 to 17.81 ms, with zero discarded presents in either sample. Over separate 12-second standing checks, the engine's elapsed-time counter stayed within 0.01 s of wall time at both rates. The same 0.35-second stick input from the autosave shifted the doorway by 50 versus 51 pixels in 800-pixel-wide captures.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the printed run command. Use J (Switch A) to advance the notices and select the first title-menu item for New Game.

The HUD-enabled runs covered startup, the title menu, New Game, both name prompts, the prologue, the Chapter 1 bedroom and loading its autosave. The game committed its system save and autosave. Both frame-rate modes shut down cleanly with zero runtime `[RED]` lines. Warming the same pipeline archive at startup caused about 0.11 s of audio padding in both modes, with zero later underruns. A cold prologue load during the original port saw a 305 ms frame during first-use pipeline compilation.

## Open

The base version, later gameplay, DLC gameplay and iOS runtime remain unchecked. Final Mac app and iOS IPA builds were skipped.
