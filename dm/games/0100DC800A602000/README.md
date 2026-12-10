# GRID Autosport (`0100DC800A602000`)

Switch update 1.10.1_70328 (`v655360`) uses Codemasters' EGO engine, Wwise and NVN 55.15 from Nintendo SDK 15.3.2. Feral Interactive developed the Switch version. The [profile](game.tsv) loads `main`, NintendoSDK_movie (`subsdk0`), GLSLC (`subsdk1`) and `sdk` through the standard rewriter. [Feral's Switch release page](https://www.feralinteractive.com/en/games/gridautosport/switch/)

## Profile

- The NPDM declares zero system resource. The SDK requests a 3.14 GiB heap and the profile reserves a 3.25 GiB heap region.
- The renderer selects zero-to-one depth. The prebuild uses the same vertex entry point as the live renderer.
- The optional DLC from the NSP mounts read-only as index 1.

## Frame rate

The [build defaults](feral_defaults.tsv) set the Graphics preset's `gfxconfig_max_fps` to 60 in Feral's `resources/specifications.xml`. The NSP packer matches the registry path and preference name across versions. The game applies the default when it creates preferences and uses its own frame pacing. A test boot with existing preferences kept the saved 30 fps Graphics setting. Those saves can select the built-in Performance preset, which already targets 60 with reduced graphics detail. Power Saver keeps its 30 fps target. [Feral's description of the Switch presets](https://www.reddit.com/r/NintendoSwitch/comments/ifrj34/)

At Red Bull Ring GP Circuit Reversed, the 16-car race started in a Chevrolet Cruze with the Graphics preset. Ten seconds on the starting straight with no driving input averaged 30.0 on-screen FPS on the stock specification and 59.6 FPS with the new default. A second 10-second sample averaged 59.9 FPS. Median and 95th-percentile intervals fell from 33.33 to 16.67 ms. The game requested two refreshes per frame at 30 FPS and one at 60 FPS. There were zero discarded presents. The first 60 FPS sample included an 83 ms display interval during first-use pipeline compilation. The race clock and wall time both advanced about 23.9 seconds between screenshots.

## Shader capture

The existing GLSLC reader finds 822 stages in `resources/nvn_shader_cache`. The default capture boot saw 88 stage keys, all supplied by that cache. The game compiles more shaders when the player creates a competitor, including programs for the forename and surname screens. The profile's extended headless capture starts the game with L + R and enters the names on a disposable save. It reproduced all three GLSLC outputs from windowed setup. The offline split produced 828 stages and included all 149 stage keys submitted during headless capture.

## Found on this game

- [Inline keyboard closing requires a visible state first](../../../docs/reference/services.md#inline-keyboard-closing-requires-a-visible-state-first).
- [Inline keyboard `Appear` is answered with the starting text](../../../docs/reference/services.md#inline-keyboard-appear-is-answered-with-the-starting-text) (v0 `1.4RC9`, SDK 8.2.0).
- [Live thread stacks exceeding the 256 MB unentitled stack region](../../../docs/reference/memory.md#live-thread-stacks-exceeding-the-256-mb-unentitled-stack-region) (v0 `1.4RC9`, SDK 8.2.0, [issue #3730](https://github.com/seedds/nxnative/issues/3730)).
- The boot log reports an unresolved `llgdIsConnected` lookup. The game also probes `llgdBeginCapture` and `llgdEndCapture`. Its initialization at `main+0xbd5388` discards the entire graphics-debug callback table if any lookup fails. The retail modules export none of the three callbacks.

## Running on the Mac

Use the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the command it prints. Press Q + E at the title screen for L + R. J confirms and K goes back. Set `DM_METAL_HUD=1` to show the performance HUD.

## Mac verification

The development run used Xcode 27.2 (27B52), an Apple M6 Mac mini with macOS 27.2.1, a 2560×1440 drawable, audio and the Metal HUD. The game rendered its opening movies, completed new competitor setup and started a Custom Cup race. The frame-rate comparison reused this development host and shader library, with the race presented from a 1920×1080 game image. A separate 10-second sample in the stock main menu averaged 59.65 FPS with a 16.67 ms median interval.

Final Mac and iOS packages were skipped. iOS gameplay, the standalone base version, the game's other graphics modes and later tracks remain unverified.
