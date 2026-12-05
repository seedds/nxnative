# GRID Autosport (`0100DC800A602000`)

Switch update 1.10.1_70328 (`v655360`) uses Codemasters' EGO engine, Wwise and NVN 55.15 from Nintendo SDK 15.3.2. Feral Interactive developed the Switch version. The [profile](game.tsv) loads `main`, NintendoSDK_movie (`subsdk0`), GLSLC (`subsdk1`) and `sdk` through the standard rewriter. [Feral's Switch release page](https://www.feralinteractive.com/en/games/gridautosport/switch/)

## Profile

- The NPDM declares zero system resource. The SDK requests a 3.14 GiB heap and the profile reserves a 3.25 GiB heap region.
- The renderer selects zero-to-one depth. The prebuild uses the same vertex entry point as the live renderer.
- The optional DLC from the NSP mounts read-only as index 1. The profile uses the game's own graphics and frame-rate settings.

## Shader capture

The existing GLSLC reader finds 822 stages in `resources/nvn_shader_cache`. The default capture boot saw 88 stage keys, all supplied by that cache. The game compiles more shaders when the player creates a competitor, including programs for the forename and surname screens. The profile's extended headless capture starts the game with L + R and enters the names on a disposable save. It reproduced all three GLSLC outputs from windowed setup. The offline split produced 828 stages and included all 149 stage keys submitted during headless capture.

## Found on this game

- [Inline keyboard closing requires a visible state first](../../../docs/reference/services.md#inline-keyboard-closing-requires-a-visible-state-first).
- The boot log reports an unresolved `llgdIsConnected` lookup. The game also probes `llgdBeginCapture` and `llgdEndCapture`. Its initialization at `main+0xbd5388` discards the entire graphics-debug callback table if any lookup fails. The retail modules export none of the three callbacks.

## Running on the Mac

Use the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the command it prints. Press Q + E at the title screen for L + R. J confirms and K goes back. Set `DM_METAL_HUD=1` to show the performance HUD.

## Mac verification

The development run used Xcode 27.2 (27B52), an Apple M6 Mac mini with macOS 27.2.1, a 2560×1440 drawable, audio and the Metal HUD. The game rendered its opening movies, completed new competitor setup and started a Custom Cup race with 16 cars at Red Bull Ring GP Circuit Reversed. The game rendered the race at 1920×1080 and requested a two-refresh present interval in its default graphics mode.

A 10-second sample on the starting straight with no driving input averaged **30.0 on-screen FPS**. The median and 95th-percentile display intervals were both 33.33 ms, with zero discarded presents. A separate 10-second sample in the main menu averaged **59.65 FPS**, with a 16.67 ms median interval. The measured race used the offline shader libraries without compiling an additional shader.

Final Mac and iOS packages were skipped. iOS gameplay, the standalone base version, the game's other graphics modes and later tracks remain unverified.
