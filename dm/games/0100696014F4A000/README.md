# NINJA GAIDEN Σ2 (`0100696014F4A000`)

Switch update 1.0.2 (`v131072`), Nintendo SDK 10.9.0, Team Ninja's KTGL on NVN and KTSL audio. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. Startup requests a 3.14 GiB heap. The game uses an upper-left window origin and a near depth of zero, which the profile also selects for offline pipelines.

## Mac verification

The development build compiled all 699 shader stages. On an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the intro movie, title screen, save notice, difficulty selection, and the Chapter 1 opening all ran. Acolyte mode reached the first fight in Sky City Tokyo with stereo audio output and no missing shaders or crashes.

On a fresh save, A confirms the save notice. Press Plus at the title, then use A to start a New Game, select Acolyte / Normal, and proceed from the chapter card. Plus skips the opening cutscene. The Mac keyboard uses J for A.

## Frame rate

The first fight at 1280 × 720 averaged **60.0 fps** over 10 seconds while Ryu stayed in place as enemies attacked. The 60 Hz display link took 600 game frames, with a median callback interval of 16.67 ms and a 95th percentile of 16.69 ms. The game set a one-refresh present interval for combat and a two-refresh interval for the opening cutscene, which averaged 29.7 displayed fps over a separate 10-second sample. The first cold cutscene frame spent 358 ms compiling 40 pipelines on demand.

## Found on this game

- The shared shader splitter reads the compact databin layout. The base archive adds 260 distinct stages to the 439 in `main`. The update's `patchbin` adds none. [Team Ninja's indexed databin archives](../../../docs/reference/shaders.md#team-ninjas-indexed-databin-archives)

## Open

- The base release alone, save reload, later chapters, and extended play await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
