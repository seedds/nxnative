# CAPCOM FIGHTING COLLECTION (`01002DD016E50000`)

Switch update 1.0.5 (`v327680`) over the base NSP. The game uses Capcom's MT Framework on NVN with Nintendo SDK 16.2.4. The shared host and rewriter load `main` and `sdk`. [Game profile](game.tsv)

## Profile and shaders

- The NPDM declares zero system resource. The game requested a 3.04 GiB heap within the 3.25 GiB heap region.
- The game sets NVN's near depth to zero. The profile uses the same mode to build offline pipelines.
- RomFS has 544 ARC v7 archives. The single headed SPK in `nativeNXx64/sa/NX_64/root.arc` supplies 81 vertex and 81 pixel shaders. The shared reader split all 162, and all compiled for macOS with Xcode 27.2 (27B52). [MT Framework shader packages](../../../docs/reference/shaders.md#spk-shader-package-in-an-mt-framework-arc)

## Mac playtest

On a Mac mini with Apple M6 and macOS 27.2.1 (26B131), the game reached the title, created a save and rendered a standing **Darkstalkers: The Night Warriors** training match (Demitri vs. Jon Talbain). The match averaged 59.6 fps over 601 frames, with a 16.7 ms median and a 17.1 ms p95 frame time. Resident memory held near 966 MB during the match. The host produced stereo audio, with four underruns during startup and zero in the later samples. The smoke run ended cleanly with no `[RED]` lines.

Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. Press A at the title and follow the save prompts. Scroll to the end of the play-data notice to enable the choices, then choose Decline for an offline test. Select **Offline Play**, leave **Darkstalkers: The Night Warriors** selected, press Plus for **Training**, then confirm both fighters.

## Open

The other games in the collection, online play, the base NSP alone and iOS gameplay remain untested. The final Mac app and iOS IPA were skipped.
