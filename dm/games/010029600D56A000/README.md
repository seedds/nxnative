# Katana ZERO (`010029600D56A000`)

Switch update **1.0.5** (`v262144`, Nintendo SDK 5.4.0) reached gameplay on an iPhone 17 Pro.

## Profile

The GameMaker runner uses OpenGL ES through EGL. The host supplies EGL, so the profile skips
`subsdk0` (NintendoSDK_OpenGL). It keeps `subsdk1` (NintendoSDK_movie) between `main` and `sdk`.
The RomFS marker is `game.win`. This build needs no game-specific rewriter patches.

## Shader data

The fragment strings precede the vertex strings in this runner. The Windows build used offline
reconstruction of the runner's built-ins and the SHDR entries in `game.win`.
[gl_capture.tsv](gl_capture.tsv) lists the 54 distinct source hashes by stage
(26 vertex, 28 fragment). The iOS Metal library contains all 54 functions.

The list comes from offline reconstruction. A Mac boot capture still needs to confirm which stages
the runner requests at startup. The Mac packer waits for every listed stage.

## iPhone check

The tester built the game on Windows with NX2Apple 1.5.4 and a local shader parser workaround.
The packaged engine identified its upstream revision as `100a5f2fe9e5ec6425ac80c54e3ea555ca089baf`.
The shared IPA was 460,253,639 bytes across 13 games. The separate Katana ZERO image,
including its Metal library and shader table, was 197,851,200 bytes.

The tester reported a stable frame rate during play, working Russian text, visual effects and audio.
No numeric frame rate was recorded. Save persistence, a full playthrough, the base game
and macOS gameplay remain unverified.
