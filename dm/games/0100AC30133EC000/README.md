# PICROSS S5 (`0100AC30133EC000`)

The [profile](game.tsv) registers Switch update 1.3.1 (`v524288`). It uses Unity 2019.4.35f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 13.3.2.

## Build and boot

The NPDM requests 16 MiB of system resource. During the first 15 seconds of `nnMain`, address regions reached +3.43 GiB within the 4.375 GiB alias region. The shared SDK rewrites matched the address-region manager and large allocation alignment. No game-specific patches are needed.

The game selects near depth zero at boot, so pipeline prebuilds use `depth_mode zero`. The shader split found 532 stages in Unity data and 11 in `main`.

## Mac controls

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) at the title, dismiss any unlock notices and select **Picross** → **P001** → **Yes**. Choose **No** for Hint Roulette. Use the arrow keys to move and `J` to fill a square.

## Mac testing

The development host created a save and reached the 5 × 5 grid. Filling the top left square worked. Moving right and filling the next square triggered the game's autocorrection and its explanation.

On first launch the game reported PICROSS S3 play data and unlocked E005. The host only exposes this game's save. The reason for the notice and eligibility for bonus puzzles remain unverified.

On an Apple M4 Pro running macOS 27.2.1, P001 displayed **59.9 fps** with a 2560 × 1440 drawable and the Metal HUD enabled. Frames 1551–2150 included cursor movement and one dropped frame. Screenshots were taken outside this 10-second sample. All three runs exited cleanly with no runtime `[RED]` lines or logged audio underruns. The missing shader warnings from the preliminary memory checks cleared once all 543 Mac stages compiled.

Other modes, later puzzles, the standalone base game and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
