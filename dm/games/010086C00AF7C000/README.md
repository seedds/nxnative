# Yo-kai Watch 4 PuraPura (`010086C00AF7C000`)

The [profile](game.tsv) registers Switch update 2.2.0 (`v917504`). Level-5's engine uses Nintendo SDK 7.3.2, NVN and CRIWARE. The game offers Japanese, Simplified Chinese and Traditional Chinese. The supplied add-on content is mounted as `aoc100:` at startup.

## What it needs

- The NPDM declares no system resource. The game requested a 3.14 GiB heap within the 3.25 GiB heap region on the Mac.
- The existing [HBH1 reader](../../../docs/reference/shaders.md#level-5-hbh1-shader-files) finds 1,337 shaders in `data/nx/shader/shader.cpk` and 16 in loose files beside it. All 1,353 compiled for the Mac on shader chain `87a4d946e0bb` with Xcode 27.2. The game sets an upper-left window origin and near = 0 depth mode.
- The game requests a two-vblank present interval. The profile keeps its original frame pacing.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the printed run command. Use J (Switch A) to advance the notices and select the first title-menu item for New Game.

The HUD-enabled runs covered startup, the title menu, New Game, both name prompts, the prologue and the Chapter 1 opening. The game committed its system save. Both runs shut down cleanly with zero runtime `[RED]` lines or audio underruns.

On an Apple M6 Mac mini running macOS 27.2.1, a 10-second sample of the opening bedroom scene at 1920×1080 averaged 29.9 fps submitted and 30.0 fps on screen, with a 35.85 ms p95 submitted frame time and zero discarded presents. An earlier 10-second sample in the prologue averaged 29.7 fps submitted and 29.8 fps on screen. First-use Metal pipeline compilation caused frames of up to 305 ms on entry to the prologue.

## Open

The base version, free movement, DLC gameplay and iOS runtime remain unchecked. Final Mac app and iOS IPA builds were skipped.
