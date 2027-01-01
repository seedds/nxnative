# The Cosmic Wheel Sisterhood (`010013401ABDC000`)

The [profile](game.tsv) registers Switch update 1.1.1 (`v262144`), built with Nintendo SDK 15.3.2. The GameMaker runner reads `game.win`. The standard rewriter handles `main`, `subsdk1` (NintendoSDK_movie), `sdk` and both registered NROs, YYSwitchOutputLib and GMS_SwitchCaptureAndShareExtension.

## Graphics

The sharing extension imports `nvnBootstrapLoader`, so automatic detection selects NVN. The runner imports `eglCreateWindowSurface` and `eglSwapBuffers` and creates an OpenGL ES 3.2 context on the Mac. The profile selects `graphics gl` so the packer uses the EGL capture path. The host supplies EGL and OpenGL ES in place of `subsdk0`.

The [startup capture list](gl_capture.tsv) identifies 25 vertex and 25 fragment shaders. All 50 matched the Mac Metal library.

## Mac testing

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. On first launch, press `J` (A) to confirm the language. Wait for the studio logos to finish. Use the left stick (`WASD`) to highlight **New Game** in teal, press A, then move down onto an empty slot and press A again.

The development host loaded both NROs and advanced through the illustrated opening dialogue with A. No missing shaders or dropped draws were logged. At startup the host skipped one signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime). Audio continued with no reported underruns.

Card creation, later chapters, save reload, the base game without the update and iOS remain untested. The standalone Mac app and IPA were skipped.

## Frame rate

The opening dialogue averaged **59.7 submitted fps** on an Apple M4 Pro (1,200 EGL swaps in 20.10 seconds, frames 1,800–3,000). The display link merged no frames during that sample. The game used a 1920 × 1080 surface in a 2560 × 1440 window with audio and the Metal HUD enabled on macOS 27.3.1, Xcode 27.3 (27C47).
