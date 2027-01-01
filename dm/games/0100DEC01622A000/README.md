# Chicory: A Colorful Tale (`0100DEC01622A000`)

The [profile](game.tsv) registers Switch update 1.0.4 (`v262144`). The GameMaker runner reads `game.win` and uses Nintendo SDK 13.3.0. It creates an OpenGL ES 3.2 context through EGL, which the host runs on Metal. The standard rewriter processes `main`, `subsdk1` (NintendoSDK_movie) and `sdk`.

## Build and boot

The [capture list](gl_capture.tsv) records the 28 vertex and 72 fragment stages the runner compiles at startup. The NSP script captures their GLSL and builds one Metal library. All 100 stages translated for the Mac, and the opening run used that library without missing shaders or dropped draws.

The NPDM declares zero system resource. The game's 3.14 GiB heap fits the 3.25 GiB heap region.

## Mac testing

The development host booted from a fresh save through the title menu, name selection and illustrated prologue into the first playable room. The opening room responded to right-stick input, the audio output reported zero underruns and the host exited cleanly.

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) to select Begin, confirm a name and advance the prologue. Use a controller for the right-stick prompt in the opening room.

Two startup diagnostics had no observed effect. The runner disables `GL_DITHER`, which the Metal backend already leaves off, and the host skips a signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime).

Later gameplay, co-op, save reload, the standalone base version and iOS device behavior are unverified. Final Mac app and iOS IPA builds were skipped.

## Frame rate

The opening room averaged **60.00 submitted fps** while standing still (600 EGL swaps in 10.00 seconds, with no display-link frame merges in that sample). Measured windowed on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), with audio and the Metal HUD enabled. The game rendered a 1920 × 1080 surface to a 1280 × 720 drawable.
