# Owlboy (`0100BC2004FF4000`)

The [profile](game.tsv) registers Switch update 1.0.5 (`v327680`) over the base game. It loads `main` and `sdk` (Nintendo SDK 4.5.0). MonoGame uses NVN and requests a 3.14 GiB heap in the 3.25 GiB heap region. The NPDM declares no system resource. The profile sets `depth_mode zero` to match the near plane selected at runtime. There are no title-specific code patches or frame-rate overrides.

## Found on this game

The original split found only the vertex and pixel shaders in `Resources/SpriteEffect.dx11.mgfxo`. Reading [length-prefixed zlib XNB files](../../../docs/reference/shaders.md#length-prefixed-zlib-xnb-files) recovered 30 pixel shaders from 29 MGFX version 5 effects in `Content/Effects`. All 32 shaders built on Mac.

## Mac check

With an empty save, open the slot menu, press Down to select the first **Start New Game** slot, then A to confirm and advance the dialogue. The foreground run used `DM_KEYS="f790:A,f910:A,f1020:Down,f1080:A,f1390:A*125/25"` with the Metal HUD on.

On an Apple M4 Pro running macOS 27.3.1, the 1280×720 opening scenes with Otus and his teacher averaged 59.8 game fps over frames 3001–5700. The nine 300-frame samples ranged from 59.6 to 60.0 fps with median frame times of 16.66–16.67 ms. The display log counted 13 late frames and no discards. Both runs produced stereo audio at 48 kHz with no logged underruns, red diagnostics or unimplemented calls.

Testing stopped during the opening dialogue. Free movement, combat, later levels, the base game alone and iOS remain untested.
