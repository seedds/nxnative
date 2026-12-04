# NINJA GAIDEN Σ (`0100E2F014F46000`)

Update 1.0.4 (`v262144`), Nintendo SDK 10.9.0, Team Ninja's KTGL on NVN and KTSL audio. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The game requests a 3.14 GiB heap, sets upper-left window origin and selects zero for near depth. Its shipped present interval is 1.

## Mac verification

The development build compiled all 1,296 distinct shader stages. On the Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2, the intro played, the title and difficulty menus drew, and Normal mode reached the opening mountain path in Chapter 1. Both the game renderer and the movie opened CoreAudio outputs.

At the title screen, press J (A) to proceed. Use A to select New Game and confirm Normal. Chapter 1 starts after the opening movie.

## Frame rate

The Chapter 1 opening at 1280 × 720 averaged 60.0 presented fps over a 10-second window on the M6 Mac mini. The host recorded 600 displayed frames, with median and 95th-percentile on-screen intervals of 16.67 ms. The game used its own interval of one refresh per frame. No shader errors or crashes occurred during the run.

## Found on this game

- [Team Ninja's indexed databin archives](../../../docs/reference/shaders.md#team-ninjas-indexed-databin-archives)
- [AudioOut played samples come from the host output](../../../docs/reference/audio.md#audioout-played-samples-come-from-the-host-output)

## Open

- The base release alone, later chapters and extended play await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
