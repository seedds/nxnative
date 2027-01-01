# Katana ZERO (`010029600D56A000`)

The [profile](game.tsv) registers Switch update **1.0.5** (`v262144`). The GameMaker runner reads `game.win`, uses Nintendo SDK **5.4.0** and creates an OpenGL ES 3.2 context through EGL. The host supplies EGL and OpenGL ES on Metal. The rewriter processes `main`, `subsdk1` (NintendoSDK_movie) and `sdk`.

## Build and boot

- The NPDM declares no system resource. The runner's 3.14 GiB startup heap fits the 3.25 GiB heap region.
- The [capture list](gl_capture.tsv) records all 54 stages compiled at startup (26 vertex and 28 fragment: 6 custom stages from `game.win`'s `SHDR` chunk and 48 built-in runner stages from the runtime capture). All 54 translated cleanly into the Mac Metal library.
- No game-specific code patches or host changes are needed.

## Mac verification

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. On the title screen, move up to **NEW GAME** and press A (`J` on the default Mac keyboard map). Press Y (`U`) at the opening rooftop bullet-deflect prompt to enter playable control on the Factory rooftop walkway, then move with the left stick (`WASD`).

The development host booted from a fresh save through the title screen and opening rooftop bullet-deflect sequence into playable control, responded to rightward stick input and exited cleanly on `SIGTERM`. The run reported zero missing shaders, zero dropped draws, zero audio underruns (54,000 callbacks, 0.0 ms zero-padded) and a steady memory footprint (582 MB, 153 MB Metal allocated at frame 16,200).

One startup diagnostic had no observed effect: the host skipped a signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime).

Later levels, save reload, the standalone base version (`v0`), final Mac app and iOS IPA packaging, and iOS device behavior remain untested.

## Frame rate

Measured on an Apple M6 (`Mac18,5`, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`), windowed with a 1920 × 1080 game surface, a 2560 × 1440 drawable, audio (`DM_AUDIO=1`) and FPS HUD (`DM_SHOW_FPS=1`) enabled. Samples count EGL swaps over wall-clock time while the window was visible on the display link, with zero merged frames.

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| Title screen | 300 | 5.003 s | 59.97 |
| Opening Factory rooftop, standing still | 600 | 10.023 s | 59.86 |
