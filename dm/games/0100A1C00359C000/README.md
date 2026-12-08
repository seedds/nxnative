# TowerFall (`0100A1C00359C000`)

Switch update 1.4.1.6 (`v262144`), Nintendo SDK 7.3.2, MonoGame on NVN. The host reports NVN API 53.311. The game uses XACT sound banks through the SDK audio renderer. The profile loads `main` and `sdk`. Its `sdk` build matches Super Mario Odyssey 1.4.1. [TowerFall profile](game.tsv) · [Super Mario Odyssey](../0100000000010000/README.md)

## Mac verification

The development build booted from a fresh save and reached the first wave of Sacred Ground on Normal in solo Quest mode. The HUD-enabled window showed the level, player, and enemies. The host logged zero runtime `[RED]` lines and produced non-silent stereo audio.

On an M6 Mac mini running macOS 27.2.1, Metal reported 602 on-screen presents in 10 seconds (**60.2 fps**) during the first wave with the player standing still. The median interval on screen was 16.67 ms at the game's native frame rate. The first entry into the arena had a 131 ms frame, including 129 ms spent loading a shader library and building a pipeline. The game presented a 1280×720 image. Resident memory held near 970 MB from arena entry to the end of the run.

The first run recorded 164 audio underruns, totaling 410 ms of zero-padding, while navigating the menus. The measured gameplay window and a second menu boot had zero underruns. The cause of the first run's intermittent stalls is unknown.

To reproduce, enter **Co-op → Quest**, confirm the first archer with A, press +, then select **Sacred Ground → Normal**. Press A on the controls card and again on the level title to start the first wave.

## What it needs

The standard host and rewriter run the game with the surveyed profile values. The NPDM declares zero system resource and the game uses a 3.14 GB heap. The rewriter recognizes the existing SDK address-region functions by their fingerprints.

All four shaders compiled for Mac. The stock effect in `main` supplies one vertex and one pixel shader. `Content/Misc/NX/LightingEffect.xnb` and `Content/Misc/NX/ScreenEffects.xnb` each supply one pixel shader. The existing MonoGame effect reader extracts all four.

## Open

- Validation covers update 1.4.1.6 on Mac through the first Quest wave. The base build, other modes, multiplayer, and iOS remain untested.
