# PICROSS S9 (`010021A0197BA000`)

The [profile](game.tsv) registers the Switch base game 1.0.0 (`v0`). It uses Unity 2019.4.40f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 14.3.0.

## Build and boot

The shared SDK patches handle address allocation. In the first 15 seconds of `nnMain`, allocations reached +3.45 GiB within the 4.375 GiB alias region. The profile uses `depth_mode zero` for pipeline prebuilds because the game sets near = 0 at boot.

All 543 Mac shader stages compiled, 532 from Unity's `Data/` files and 11 from `main`. The missing shader warnings from the preliminary memory checks cleared with the compiled libraries in place.

## Mac controls

Run the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and use the command it prints. Press `J` (A) to advance and dismiss any extra puzzle unlocks from earlier PICROSS S saves. Choose **Picross**, decline the tutorial, open **P001** and decline Hint Roulette. Press `J` to fill a square.

## Mac testing

Two short development runs on an Apple M4 Pro with macOS 27.2.1 exited cleanly without runtime `[RED]` lines. The game recognized earlier save data, opened P001 and corrected an incorrect first move to an X. The puzzle timer continued after the autocorrect prompt was dismissed.

With the Metal HUD enabled and a 2560 × 1440 drawable, P001 averaged **58.12 displayed fps** from frame 1500 to 2250, including the prompt dismissal. Metal recorded 742 displayed frames after the starting timestamp in 12.767 seconds and discarded eight. The first 300 intervals averaged 59.02 fps. The cause of the discards is unknown.

Other modes, later puzzles and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
