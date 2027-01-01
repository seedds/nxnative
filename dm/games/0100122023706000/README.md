# PICROSS S SNK CLASSICS ＆ NEOGEO edition (`0100122023706000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`). It uses Unity 6000.0.52f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 20.5.14. The game loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The shader split found 2,538 stages under `Data/` and 11 in `main`. All 2,549 compiled for Mac with every binding slot decoded. The game selects near depth zero, so the profile uses that mode for pipeline prebuilds.

The NPDM declares 16 MiB of system resource. The SDK matched the existing [address-region node area rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area). The rewriter left Unity's `ALLOC_BUCKET` reservation intact because the name reference did not use register x1. The first 15 seconds of `nnMain` reached +1.62 GiB in the 4.375 GiB alias region. All three Mac gameplay tests enforced that limit with `DM_ALIAS_SIZE=0x118000000`.

## Mac controls

Run the command printed by the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) at the title, select **Picross**, decline the tutorial and open **P001**. Confirm **Play this puzzle?**, choose **Buttons** and confirm. Decline **Hint Roulette**. Use the arrow keys to move, `J` to fill a cell and `K` (B) to mark an X.

## Mac testing

On an Apple M4 Pro (macOS 27.2.1, Xcode 27.2 build 27B52), the development host opened P001 with audio and the Metal HUD enabled. At a 2560 × 1440 drawable, the title screen and active P001 each measured **59.8 fps**. Each 10-second sample had 598 frames with on-screen timestamps, with no screenshot capture during the sample.

A separate input check moved the cursor, filled a cell and marked the next cell with an X. All three gameplay checks exited cleanly without runtime `[RED]` lines.

The standalone base game, later puzzles, other modes and iOS gameplay remain untested. The final Mac app and iOS package builds were skipped.
