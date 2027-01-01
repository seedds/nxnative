# PICROSS S7 (`01009B2016104000`)

The [profile](game.tsv) registers Switch update 1.2.0 (`v131072`). The game uses Unity 2019.4.29f1 IL2CPP, FMOD and NVN on Nintendo SDK 12.3.6.

## Build and boot

The shared rewrites suffice. In the first 15 seconds of `nnMain`, the game's allocations reached +3.42 GiB within the 4.375 GiB alias region. The profile sets `depth_mode zero` to match the near plane the game selects at boot.

All 543 Mac shader stages compiled, 532 from Unity's `Data/` files and 11 from `main`. The missing shader warnings from the preliminary memory checks cleared with the compiled library.

## Mac controls

Run the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and use the command it prints. Press `J` (A) at the title and dismiss any extra puzzle unlocks from earlier PICROSS S games. Choose **Picross**, skip the tutorial and open **P001**. Select **Buttons** when prompted and decline Hint Roulette.

## Mac testing

On an Apple M4 Pro running macOS 27.2.1, the development host reached P001, moved the cursor and filled a square with `J`. All three short runs exited cleanly with no runtime `[RED]` lines.

P001 averaged **59.50 displayed fps** at 2560 × 1440 with the Metal HUD enabled. Frames 1201–1800 covered 600 presentation intervals in 10.084 seconds, with six long intervals and no discarded frames. This run used `DM_WINDOW_TOP=1` because the window was covered during the earlier runs.

Later puzzles, other modes, the base game alone and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
