# Capcom Arcade 2nd Stadium (`0100DC60167B4000`)

Switch update 1.0.5 (`v327680`) over the base NSP. Capcom's RE Engine uses NVN and Nintendo SDK 13.3.0. The shared host and rewriter load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. [Game profile](game.tsv)

## Profile and shaders

- The NPDM declares zero system resource. At boot the game requested a 3.14 GiB heap within the 3.25 GiB heap region.
- The game selects NVN's near = 0 depth mode. The provisional build used the default offline depth mode and rebuilt its pipeline bases at first boot in 60 seconds. The profile sets the mode the game uses so the offline build can prepare the right bases.
- The shared KPKA reader extracted 5,797 shaders from the six RE Engine PAKs. All compiled for macOS with Xcode 27.2 (27B52). [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks)

## Mac playtest

On a Mac mini with Apple M6 and macOS 27.2.1 (26B131), the development build played the opening movies, created and reloaded a save, and mounted all 34 supplied DLC entries. The arcade selection screen and Round 1 of **Savage Bees** rendered with the HUD enabled. A 600-frame standing-still sample averaged 59.9 fps with a 16.95 ms p95 host frame time. Metal did not report on-screen timestamps. Resident memory held near 2.4 GB after loading, and the stereo audio samples showed zero underruns. Both runs exited cleanly with no `[RED]` lines.

Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. On a fresh save, acknowledge the notices and choose **Type 1** controls. Choose **No** at the network prompt, scroll to the end of the play-data notice and choose **Disagree**. Choose **Start Game** and dismiss the introductory guides. In **Select Game**, move down from **SonSon** to **Savage Bees**, press A and choose **Start Game**. Click the right stick to insert a coin, then press Minus. Press B to dismiss the rewind guide if it appears.

## Open

The other arcade titles, online features, the base NSP alone and iOS gameplay remain untested. The final Mac app and iOS IPA builds were skipped.
