# PICROSS S CAPCOM CLASSICS edition (`01009AD023F90000`)

The [profile](game.tsv) registers Switch update 1.0.3 (`v196608`). It uses Unity 6000.0.52f1 IL2CPP, FMOD and NVN 55.15 from Nintendo SDK 20.5.14. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The Unity shader split found 2,538 stages under `Data/` and 11 GLSLC stages in `main`. All 2,549 compiled for the Mac with every binding slot decoded. The game sets near depth to zero, which the profile uses for pipeline prebuilds.

The NPDM declares 16 MiB of system resource. The first 15 seconds of `nnMain` reached +1.45 GiB in the alias region, within the profile's 4.375 GiB. The SDK matches the existing [address-region node area rewrite](../../../docs/reference/memory.md#the-sdks-address-region-node-area).

## Mac controls

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) to leave the title screen, choose **Picross**, then choose **P001**. On first launch, choose **Buttons** and confirm. Use the arrow keys to move the cursor, `J` to fill a cell and `K` (B) to mark it with an X. Set `DM_METAL_HUD=1` for the Metal HUD.

## Mac testing

- The development host created save data, opened P001 and accepted a cell mark on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2 build 27B52) with the 4.375 GiB alias region. Both runs exited cleanly without runtime `[RED]` lines. Audio underruns during the first run's pipeline preparation stopped by the title screen. The cached run logged zero underruns.
- At a 1280 × 720 drawable with the Metal HUD enabled, the game submitted **59.8 fps** at the title and **59.8 fps** in P001, each from 598 presents in a 10-second sample. It used its original one-refresh present interval on a 60 Hz link. Metal returned no usable on-screen timestamps in these runs.
- Later puzzles, other modes, the standalone base game and iOS gameplay still need validation. The final Mac app and iOS package builds were skipped.
