# PICROSS S4 (`0100C250115DC000`)

The [profile](game.tsv) registers Switch update 1.4.1 (`v589824`). It uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 13.3.2. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` without game-specific patches.

## Build and boot

The NPDM requests 16 MiB of system resource. In the first 15 seconds of `nnMain`, address regions reached +3.43 GiB within the 4.375 GiB alias region. The shared SDK rewrites matched the address-region manager and large allocation alignment.

The game sets near depth to zero at boot, so the profile uses `depth_mode zero` for pipeline prebuilds.

All 543 shader stages compiled for Mac, including 532 from Unity data and 11 from `main`. The missing shader warnings in the preliminary memory checks cleared once the libraries were built.

## Mac controls

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Use `J` (A) to select **Picross** and **P001**. Choose **No** for the tutorial and Hint Roulette to go straight to the grid.

If the menus respond but the puzzle cursor stays put, check **Pause → Edit Options → Puzzle Controls → Input Modes**. The first run selected **Touch (Hold)**. Choose **Buttons** to move with the arrow keys, fill with `J` (A) and mark an X with `K` (B).

## Mac testing

On an Apple M4 Pro running macOS 27.2.1, the development host opened P001, moved the cursor, filled a cell and marked another with an X. The runs exited cleanly with no runtime `[RED]` lines or logged audio underruns.

With the Metal HUD enabled at a 2560 × 1440 drawable, P001 displayed **60.0 fps** over 600 presentation intervals in 10.00 seconds (frames 5400–6000). An earlier visible grid sample averaged 59.6 fps (frames 1500–2100). Both samples exclude time when the window was covered.

Later puzzles, other modes, the standalone base game and iOS gameplay remain untested. Touch input was not verified. Final Mac app and iOS builds were skipped.
