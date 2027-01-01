# PICROSS S2 (`0100C9600A88E000`)

The [profile](game.tsv) registers Switch update 1.5.2 (`v458752`). The game uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 13.3.2.

## Build and boot

The shared SDK rewrites matched the address-region manager and large allocation alignment. No game-specific patches are needed.

In the first 15 seconds of `nnMain`, allocations reached +3.45 GiB within the 4.375 GiB alias region. The profile uses the near-zero depth mode observed at boot for pipeline prebuilds. All 543 Mac shader stages compiled, 532 from Unity data and 11 from `main`.

## Mac controls and testing

Build with [the NSP script](../../../scripts/build_ipa_from_nsp.py) and `--platform mac`, then run the command it prints. Press `J` (A) to select **Picross** and **P001**. Confirm the input method on first launch and choose whether to use Hint Roulette. Move with the arrow keys and press `J` to fill a square.

Two brief runs reached P001 on an Apple M4 Pro running macOS 27.2.1. The cursor moved right and an incorrect fill triggered the game's autocorrect prompt. Both runs exited cleanly. The preliminary checks ran before shader compilation and logged missing shaders. Neither gameplay log contained a `[RED]` line.

With the Metal HUD enabled at a 2560 × 1440 drawable, P001 ran at **59.8 fps** over frames 1701–2300 (600 frames in 10.03 seconds). Recorded presentation intervals averaged 16.67 ms (60.0 fps). Metal reported one dropped frame and one frame lacked a presentation sample.

Later puzzles, other modes, the unupdated base game and iOS gameplay are untested. Final Mac app and iOS builds were skipped.
