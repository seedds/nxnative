# DEAD OR ALIVE Xtreme 3 Scarlet (`01009CC00C97C000`)

Switch update 1.0.6 (`v393216`) over the base NSP, with 55 add-on content packages. The game uses Team Ninja's KTGL on NVN with Nintendo SDK 6.4.2. The shared host and rewriter load `main`, `subsdk0` (GLSLC), `subsdk1` (`NintendoSDK_movie`) and `sdk` with no game-specific patches. [Game profile](game.tsv)

## Profile and shaders

- The NPDM declares zero system resource. Startup requests a 3.00 GiB heap within the 3.25 GiB heap region.
- The game sets upper-left window origin, keeps NVN's default `near = -w` depth mode, and runs at native present interval 2 (30 fps).
- `main` holds 274 GLSLC outputs and compiles 7 more at run time through `glslcCompile` in `subsdk0` (captured on the Mac). RomFS stores the remaining 270 distinct shader stages inside `/00/data_00.lnk` (`tdpack` and `_S2G3000` G2S members, most compressed with 16-byte-aligned chunked zlib).
- The shared splitter extracts all 551 distinct shaders (141 vertex, 403 pixel, 6 geometry, 1 compute), all 551 compile for macOS with Xcode 27.2 (27B52) on chain `007821e1e2e5` (0 failures), and pipeline prebuild compiles all 218 entries in the existing [prewarm list](pso_manifest.tsv.gz) (209 render pipelines across 148 bases plus 1 compute pipeline, 0 failures).

## Mac playtest

On a MacBook Pro (`Mac16,7`, Apple M4 Pro, 48 GB, macOS 27.2.1), 1920 × 1080 windowed with audio and FPS overlay enabled:

1. **First boot & island arrival:** Reached the title screen (`Ver. 1.06`), verified 55 DLC indices reported by `nn::aoc`, played the 1920 × 1080 opening video (`MOV_OPENING.mp4`) at 30 fps through `NintendoSDK_movie` / VideoToolbox, skipped to character select, entered Day 1 on New Zack Island (Kasumi / Leifang arrival and partner prompt), and saved `SAVEGAME.DAT` / `SAVESYS.DAT` cleanly.
2. **Save reload:** Reloaded the saved vacation directly onto New Zack Island (`Owner Level 1`, Tutorial 1/10) with clean 3D rendering and UI.

Measured native 30 fps (present interval 2, 300-frame settled windows):

| Scene | Frame rate | Frame time (p50 / p95) | GPU time (p50 / p95) | Resident memory |
|---|---|---|---|---|
| New Zack Island 3D character scene (frames 1801–2100) | 29.7 fps | 33.36 / 33.93 ms | 10.33 / 12.17 ms | 1,740 MiB (1,747 → 1,740 MiB) |
| Save reload on New Zack Island (frames 1014–1313) | 29.8 fps | 33.33 / 33.83 ms | 4.94 / 5.80 ms | 1,302 MiB (1,299 → 1,302 MiB) |

All pipelines hit the prewarm archive with zero runtime base compiles (`pso_user.tsv` remained empty). `nn::audio` rendered 48 kHz audio with zero underruns across 14,000 + 8,000 device callbacks. Both runs logged zero `[RED]` lines and zero `UNIMPL` calls.

Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. Press `A` through the title screen and menu to select **TRAVEL TO NEW ZACK ISLAND**, press `Plus` to skip the opening movie, and press `A` to start or resume a vacation.

## Found on this game

- [Team Ninja's `.lnk` archives](../../../docs/reference/shaders.md#team-ninjas-lnk-archives)

## Open

Activities and minigames (volleyball, rock climbing, casino, Owner Paradise), DLC costume browsing, the base NSP alone, and iOS runtime remain untested. Final Mac app and iOS IPA builds were skipped.
