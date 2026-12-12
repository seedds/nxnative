# TetherGeist (`0100B05026436000`)

The [profile](game.tsv) registers Switch update 1.0.8 (`v262144`). The GameMaker Studio 2 2024.14.3.260 runner reads `game.win` and uses Nintendo SDK 20.5.19. It creates an OpenGL ES 3.2 context through EGL. The host supplies EGL and runs its GL calls on Metal. The rewriter processes `main`, `subsdk1` (NintendoSDK_movie) and `sdk`.

## Build and boot

The NPDM declares zero system resource. The 3.14 GiB startup heap fits the 3.25 GiB heap region.

The supplied RomFS contains registration files for `YYSwitchOutputLib` and `YYSwitchProfilerLib` but omits the modules. The provisional build waited two minutes for the runner to load them while the game kept submitting frames. `nro_optional` identifies the absent modules by hash so the packer can proceed. The packer still collects them if present in an input package.

The [capture list](gl_capture.tsv) records all 74 stages seen at startup (31 vertex and 43 fragment). The existing GL packer takes 26 of those stages from `game.win` and the other 48 from the runtime capture. All 74 translated into the Mac Metal library.

## Mac verification

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. From the title screen, press A (`J` on the default Mac keyboard map) on **New Game** and again on **File 1**. Use Plus (`Return`), Down and A to select **Skip Cutscene** during the illustrated intro and again during the dialogue in the ruins. Once Mae lands on the platform, move her with the left stick (`WASD`).

The development host reached the first playable area from a fresh save, responded to rightward input and exited cleanly. The run reported zero missing shaders or dropped draws.

The runner disables `GL_DITHER`, which is already off on the Metal path. The host also skips a signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime). Neither startup diagnostic affected the tested route. Audio reported zero underruns after the initial startup padding.

Final Mac app and iOS IPA builds were skipped. Later gameplay, save reload, the standalone base version and iOS runtime are unverified.

## Frame rate

Measured on an Apple M4 Pro MacBook Pro (macOS 27.2.1, Xcode 27.2 build 27B52), windowed with a 1920 × 1080 game image, a 2560 × 1440 drawable, audio and Metal HUD enabled. The samples count EGL swaps over elapsed time. The display link reported no frame merges in either sample.

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| Title screen | 300 | 5.017 s | 59.8 |
| Opening ruins, standing still | 600 | 10.050 s | 59.7 |
