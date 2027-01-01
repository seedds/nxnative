# PICROSS S6 (`010025901432A000`)

The [profile](game.tsv) registers Switch update 1.3.1 (`v393216`). It uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 13.3.2.

## Build and boot

The game reached +3.45 GiB within the 4.375 GiB alias region in the first 15 seconds of `nnMain`. The shared SDK rewrites suffice. The profile sets `depth_mode zero` to match the game's near plane at boot.

All 543 Mac shader stages compiled, 532 from Unity's `Data/` files and 11 from `main`. The missing shader warnings in the preliminary memory checks cleared once the libraries were built.

## Mac controls

Use the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the command it prints. Press `J` (A) to advance at the title and dismiss any extra puzzle unlocks from earlier PICROSS S saves. Choose **Picross**.

Select **Buttons** when prompted, open **P001** and decline Hint Roulette. Move with the left stick and press `J` to fill a square.

## Mac testing

On an Apple M4 Pro running macOS 27.2.1, the development host reached P001, moved the cursor, filled a square and showed the game's autocorrect prompt for a mistake. All four short runs exited cleanly with no runtime `[RED]` lines.

With the Metal HUD enabled at 2560 × 1440, P001 averaged **59.85 displayed fps** over frames 2701–3000 (300 presentation intervals in 5.013 seconds). Two intervals ran one refresh long. Metal discarded frames later in the run and again with the window kept on top. The repeat produced 56.8 fps over frames 1201–1500 during puzzle input, but Metal marked all 300 as discarded. The cause remains open, so only the first sample establishes displayed fps.

Later puzzles, other modes beyond their menus, the base game alone and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
