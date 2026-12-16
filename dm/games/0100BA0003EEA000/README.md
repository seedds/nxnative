# PICROSS S (`0100BA0003EEA000`)

The [profile](game.tsv) registers Switch update 1.6.1 (`v524288`). It uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 13.3.2.

## Build and boot

In the first 15 seconds of `nnMain`, Unity's address regions reached +3.45 GiB within the 4.375 GiB alias region. The shared SDK rewrites matched the address-region manager and large allocation alignment. No game patches are needed.

All 543 shader stages compiled for the Mac, including 532 from Unity's `Data/` files and 11 from `main`. The profile matches the game's near-zero depth mode for pipeline prebuilds.

## Mac controls

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) at the title, select **Picross**, then **P001** and confirm. Accept the input method on first launch. Use the arrow keys to move and `J` to fill a cell.

## Mac testing

On an Apple M4 Pro running macOS 27.2.1, the development host reached P001, moved the cursor and filled a cell. Both runs exited cleanly with no runtime `[RED]` lines. The shader warnings in the preliminary memory checks disappeared with the compiled libraries.

With the window visible and the Metal HUD enabled at a 2560 × 1440 drawable, P001 displayed **60.0 fps** over frames 2101–2700. Metal reported no dropped frames in that sample. There were occasional drops outside it.

Later puzzles, other modes, the base game without the update and iOS gameplay remain untested. The final Mac app and iOS builds were skipped.
