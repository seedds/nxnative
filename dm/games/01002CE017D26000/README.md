# PICROSS S8 (`01002CE017D26000`)

The [profile](game.tsv) registers the Switch base game 1.0.0 (`v0`). It uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN on Nintendo SDK 13.3.2.

## Build and boot

The shared SDK rewrites suffice. The game reached +3.45 GiB within the 4.375 GiB alias region in its first 15 seconds in `nnMain`. The profile sets `depth_mode zero` for pipeline prebuilds to match the game's near plane at boot.

All 543 Mac shader stages compiled, 532 from Unity's `Data/` files and 11 from `main`. The missing shader warnings from the preliminary memory checks cleared with the compiled libraries.

## Mac controls

Run the command printed by the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) at the title and dismiss any extra puzzle unlocks from earlier PICROSS S saves. Choose **Picross**, open **P001**, confirm and decline Hint Roulette. Move with the left stick and press `J` to fill a square.

## Mac testing

The development host reached P001, moved the cursor and filled a square in the first row.

On an Apple M4 Pro running macOS 27.2.1 with the Metal HUD enabled and a 2560 × 1440 drawable, P001 averaged **60.00 displayed fps** over frames 1801–2100 (300 Metal presentation intervals in 5.0001 seconds, none discarded). This short sample includes the end of Hint Roulette and the start of play. The window was covered during the earlier input test, so the measurement uses a repeat with `DM_WINDOW_TOP=1`.

All three short runs exited cleanly with no runtime `[RED]` lines. Later puzzles, other modes and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
