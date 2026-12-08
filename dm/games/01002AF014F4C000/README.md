# NINJA GAIDEN 3: Razor's Edge (`01002AF014F4C000`)

Switch update 1.0.1 (`v65536`) uses Team Ninja's KTGL on NVN, KTSL audio and Nintendo SDK 10.4.1. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The game requests a 3.06 GiB heap, sets the window origin to upper left and selects zero for near depth. Its shipped present interval is 1.

## Mac verification

The development host built all 1,179 shader stages with Xcode 27.2 and ran the opening movie, title menu and the Day 1 rooftop tutorial on an Apple M6 Mac mini running macOS 27.2.1. The run logged no crashes, shader errors or audio underruns.

Use Return (Plus) at the title screen, then choose **New Game** with J (A). Confirm Normal, a costume and the brightness setting. To skip the Hayabusa Village cutscene, press Return and choose **Skip Movie**.

## Frame rate

Standing on the Day 1 rooftop before the glide, the game submitted 598 frames in 10 seconds at 1280 × 720, or 59.8 fps. Game frame time was 16.76 ms at the median and 17.68 ms at the 95th percentile. The display link scheduled 597 presents in that window. macOS did not return actual on-screen timestamps for that sample.

## Found on this game

- [Team Ninja's indexed databin archives](../../../docs/reference/shaders.md#team-ninjas-indexed-databin-archives). The splitter found 1,179 distinct shader stages, including 873 in `main` and 306 in `databin/databin`.
- [AudioOut played samples come from the host output](../../../docs/reference/audio.md#audioout-played-samples-come-from-the-host-output). Before the shared fix, the opening movie crashed at `sdk+0x568f4` when `GetAudioOutPlayedSampleCount` dereferenced a missing service session.

## Open

- The base release, combat and later stages await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
