# Rogue Legacy (`010056500AD50000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base game. It uses MonoGame, XACT sound banks, Nintendo SDK 5.4.0, and NVN API 53.209. The host loads `main` and `sdk`. The SDK build is shared with [Bastion](../010038600B27E000/README.md).

## Profile and shaders

- The NPDM declares no system resource. The game requests a 3.14 GiB heap, which fits in the profile's 3.25 GiB heap region.
- The standard shader split reads MGFX version 5 effects from `Content/Shaders` and `Resources`. All 70 programs (37 pixel, 33 vertex) built on the Mac with shader chain `0097adfa5125`. The game selects near-zero NVN depth, which the profile also selects for offline pipeline bases.
- The port uses the existing rewriter, NVN renderer, and SDK 5 audio path without a title-specific patch.

## Mac validation

From a fresh save, the opening narration leads directly to the castle prologue without input. The smoke run checked the rendered room, the pause menu with **+**, a local save write, and non-silent stereo output from the audio renderer.

Standing still in the prologue on an Apple M6 Mac mini with macOS 27.2.1, the game averaged **58.9 displayed FPS** and submitted **59.6 game frames per second** over 15 seconds. The median display interval was 16.67 ms and p95 was 27.19 ms. The game surface was 1280 × 720, drawn in a 2560 × 1440 Mac window with the Metal HUD enabled. The game requested one tick per frame at 60 Hz. No pipelines were created during the sample.

Both boots reached the prologue without crashes or `[RED]` lines. The first run logged temporary audio underruns with PCM capture enabled. The repeat with capture disabled logged zero underruns. macOS reported the window covered during the repeat's 15-second sample, which measured 59.5 game frames per second.

## Open

Later rooms, the standalone `v0` package, and iPhone and iPad remain untested. Final Mac and iOS packages were skipped.
