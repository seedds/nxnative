# Yakuza 0 Director's Cut (`0400BBB020FF0000`)

The [profile](game.tsv) registers Switch 2 version 1.15. The supplied NUP
contains a single base package (`v0`) with no separate update. The game uses
Nintendo SDK 20.5.14, NVN2 and CRIWARE. Its movie module is `subsdk0`.
The RomFS registers one minigame NRO.

## Mac playtest

On 2026-12-16, a windowed development run with the Metal HUD enabled on an
Apple M6 (16 GB, macOS 27.2.1, Xcode 27.2 build 27B52) reached Chapter 1
from a fresh save. Select English for text and voices, choose New Game on
Normal, skip the opening movies with **+**, **A**, **Left**, **A** and
advance the pager dialogue with **A**.

With Kiryu standing in Kamurocho at **Find Nishikiyama**, the game averaged
**59.9 FPS at 1920 × 1080** over 900 frames (15,001–15,900). Median frame
time was 16.67 ms and p99 was 17.24 ms. The display link took 900 frames
in 15.00 seconds with one tick per frame. Metal provided no usable drawable
presentation timestamps. The game sets interval 1 without a frame-rate patch.

The run exited cleanly with no missing shaders, `[RED]` lines or reported
audio underruns. Combat, later chapters, minigames, save reload and iOS
remain untested. Final Mac and iOS packages were skipped.

## Memory

The game reserves 32 GiB at alias +1.50 GiB (return to `main+0xd55118`).
Other regions bring the total reach to +33.57 GiB. The Mac run used the
profile's 36 GiB alias and 256 MiB stack sizes via `DM_ALIAS_SIZE` and
`DM_STACK_SIZE`. The application pool stays at 9 GiB. The layout requires
enough virtual address space on iOS.

## Shaders

On this build, the four PARC shader archives contain 3,152 shader records.
The version 4 reader found 2,269 distinct stages and no effect pairs.
Reading the version 5 stage tables recovers 523 graphics pairs from the
archives. The 60 compressed records in `main` add 58 distinct stages,
nine graphics pairs and nine vertex–geometry pairs. The Mac build compiled
all 2,327 stages and prebuilt all 532 graphics pairs using near-zero depth.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) with the NUP
folder and `--platform mac`, then use the command it prints. Press **J** for
**A**, **Return** for **+** and **WASD** for the left stick.

## Found on this game

- [Version 5 shader records in PARC archives and the executable](../../../docs/reference/shaders.md#sllz-compressed-shaders-in-parc-archives-and-the-executable).
- [Queue builder command flush threshold](../../../docs/reference/nvn-objects.md#queue-builder-size-getters).
