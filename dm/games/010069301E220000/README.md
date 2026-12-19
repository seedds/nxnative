# MARVEL vs. CAPCOM Fighting Collection: Arcade Classics (`010069301E220000`)

Switch update 1.0.4 (`v262144`) over the base NSP. The game uses Capcom's MT Framework on NVN with Nintendo SDK 16.2.4. The shared host and rewriter load `main` and `sdk`. [Game profile](game.tsv)

## Profile and shaders

- The NPDM declares zero system resource. The game requested a 3.14 GiB heap within the 3.25 GiB heap region.
- The game sets NVN's near depth to zero. The profile uses `depth_mode zero` to match when building offline pipelines.
- RomFS has 619 MT Framework ARC archives. The single headed SPK in `nativeNXx64/sa/NX_64/root.arc` supplies 108 vertex and 108 pixel shaders. The shared reader split all 216, and all compiled for macOS with Xcode 27.2 (27B52). [MT Framework shader packages](../../../docs/reference/shaders.md#spk-shader-package-in-an-mt-framework-arc)

## Mac playtest

On a MacBook Pro (Mac16,7) with Apple M4 Pro and macOS 27.2.1 (26B131), the game reached the title screen, created a save, navigated the menus, and rendered a live **Marvel vs. Capcom 2: New Age of Heroes** training match (Ruby Heart / SonSon / Amingo vs. Cable / Marrow / Cyclops) with responsive controls. Over the final 601 frames of the standing match, it averaged 60.0 fps with a 16.67 ms median and 16.84 ms p95 frame time (59.9 fps over the final 3,600 frames, 16.67 ms median, 16.82 ms p95). Resident memory held steady at 1474 MiB during the match (~907 MiB in the collection menu). The host produced stereo 48 kHz audio, with startup underruns during initial loading and zero underruns across the subsequent 152,000 callbacks. The run logged no `[RED]` lines.

Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. Press A at the title screen and confirm save creation, enter an age, scroll to the bottom of the play-data notice to enable the choices, and select Decline for an offline test. Choose **Offline Play**, select **Marvel vs. Capcom 2: New Age of Heroes**, press Plus for **Training**, and confirm both teams.

## Open

The other six games in the collection, online play, the base NSP alone, and iOS gameplay remain untested. The final Mac app and iOS IPA were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
