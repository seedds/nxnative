# Hand of Fate 2 (`01003620068EA000`)

The [profile](game.tsv) registers Switch update 1.0.5 (`v327680`) over the base game. It uses Unity 2017.4.0f1 IL2CPP, FMOD, Nintendo SDK 4.5.0, and NVN 53.313. The `sdk` and `NintendoSDK_movie` modules match [Sega Mega Drive Classics](../0100F7300B24E000/README.md).

## Found on this game

- The NPDM declares zero system resource. The initial 3.14 GiB heap request fits the standard 3.25 GiB heap region. The opening also ran with the profile's 256 MiB alias region enforced. The rewriter found zero references in its optional `ALLOC_BUCKET` scan and kept the original allocator.
- The game selects near-zero NVN depth, which the profile records for offline pipelines. The standard splitter and translator built all 27,630 Mac shader stages from Unity assets and `main`, with zero unresolved binding slots.
- The host reported all three supplied DLC licenses. New Game wrote `player_data` in the test save.

## Mac check

On 2026-12-04, the Mac development build on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2, Metal 32023.922) reached the first card choice and accepted **A**, advancing to the table. With stock pacing, a window with the Metal HUD, and 1920×1080 output, the display link averaged **60.0 fps** at the main menu, **59.4 fps** in the opening sequence, and **60.0 fps** at the first card choice over 10 seconds each. The median display-link interval was 16.67 ms in all three samples. Metal returned no actual display timestamps in this run, so the rates count frames taken by the display link.

The windowed run exited cleanly with no red diagnostics, shader failures, or crashes. CoreAudio reported one underrun, with 1 ms of silence, during the opening. Combat, later encounters, DLC gameplay, and iOS runtime remain untested. Final Mac and iOS builds were skipped.

## Running on the Mac

Pass the NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Add `DM_METAL_HUD=1` to the printed launch command for the performance HUD. Select **New Game** with **A** (**J** on the Mac keyboard), then wait for the Dealer to offer a card.
