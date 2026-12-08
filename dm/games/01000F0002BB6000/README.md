# Wargroove (`01000F0002BB6000`)

Update 2.1.7 (`v917504`), Halley on NintendoSDK 9.3.0 with NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The included add-on is index 1. Its content already ships in the game archives.

## What it needs

- The NPDM declares zero system resource, so the game uses the application pool for its heap. The provisional 4 GiB address layout worked on the Mac.
- The RomFS holds 14 Halley archives. `shaders.dat` contains 34 BNSH programs for Switch. The shader split yields 42 distinct stages and 28 vertex/pixel pairs. All 42 stages compile for Metal. The base game's unencrypted pack also splits, yielding 41 distinct stages.
- The host recognizes Halley's Switch movie player and reports the [SDK's AAC buffer capacity](../../../docs/reference/movies.md#the-aac-output-capacity-and-the-decoded-frame) during the intro.

## Audio startup

Halley's audio worker can ask for another buffer while the main thread is still returning from `StartAudioOut`. In a failing trace, the output was open at `main+0x870680` and its started byte at object offset `0x11` was still zero when the worker entered `std::terminate` at `main+0x87072c`. The main thread then returned from `StartAudioOut` and set that byte. The worker's readiness check at `main+0x870800` only looked at the open flag. The [rewriter cut](patches.py) tests the started flag and takes the existing false-return path until the output starts. Once started, it polls and returns buffers as usual. The base build has a different implementation, so the cut is keyed to the verified 2.1.7 executable. Eight real-audio startup runs with the cut reached the first decoded video frame.

## Mac checks

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the intro played through with real audio to the Double Trouble title menu. A fresh save reached the main campaign's first scene through Story → Campaign. The map, sprites and dialogue rendered correctly through 61 texture pools and 61 sampler pools, with no `[RED]` diagnostics. The 300-frame window ending at frame 4800 measured 16.57 ms median and 21.90 ms p95.

The packaged Mac app also reached the first campaign map with its bundled shaders and add-on content. On the Mac keyboard, use the arrows or WASD to navigate, J to confirm and K to go back.

The Mac app and unsigned IPA use the same profile and shader set. iPhone gameplay and online play are open.

## Found on this game

- [Halley asset packs](../../../docs/reference/shaders.md#halley-asset-packs).
- [The AAC output capacity and the decoded frame](../../../docs/reference/movies.md#the-aac-output-capacity-and-the-decoded-frame).
- [Decoded output includes its media type](../../../docs/reference/movies.md#decoded-output-includes-its-media-type).
- [Texture and sampler pools have independent descriptor IDs](../../../docs/reference/nvn-objects.md#texture-and-sampler-pools-have-independent-descriptor-ids).
