# Yoku's Island Express (`010002D00632E000`)

Switch update 1.0.2 (`v131072`) uses Nintendo SDK 4.4.0, Villa Gorilla's engine and Wwise. The Mac boot presents through desktop OpenGL over EGL. The profile loads `main`, the movie module `subsdk0`, and `sdk`. The host supplies the OpenGL calls. [Game profile](game.tsv) · [Interview with Villa Gorilla](https://gamingrespawn.com/features/20144/interview-villa-gorillas-mattias-snygg/)

## Build and boot

The game changes the version directive of its packaged GLSL from `430` to `450 core` before submitting it. For example, its basic textured fragment shader changes from `424bcdd502f2f8e6` on disc to `714ef3403a53eb75` at `glShaderSource`. The regular NSP development build boots the game to collect the 41 stages listed in `gl_capture.tsv`. All 41 compiled into the 117-stage Mac library. One additional offline source, `processed_gl/shaders/skinning_vs.glsl`, contains malformed `.xm_lMats` references. The traced boot and opening did not load that file or report a missing shader. Its use later in the game is unverified. [GLSL capture and packaged sources](../../../docs/reference/rendering.md#embedded-main-glsl-or-glsl-templates-suppressing-dm_gl_capture)

## Mac testing

Verified the title menu, intro movie, first beach, initial save and resume with the development host on an Apple M6 Mac mini, macOS 27.2.1 and Xcode 27.2 (27B52). With Yoku standing at the first tutorial prompt, the host recorded 600 OpenGL swaps in 10.00 seconds at 1920×1080, or 60.0 FPS. Audio output was active, and the gameplay log reported no missing shaders, dropped draws or audio underruns.

The base release, later levels and iOS remain unverified. Final Mac and iOS packages were skipped. The original rendering report remains open for an iPhone retest. [Issue #3455](https://github.com/seedds/nxnative/issues/3455)

## Found on this game

- [GLSL uniform blocks with explicit bindings](../../../docs/reference/rendering.md#glsl-uniform-blocks-with-explicit-bindings) restored the title art and scene after capture had restored the missing draws.
- [OpenGL shader clip-distance enables](../../../docs/reference/rendering.md#opengl-shader-clip-distance-enables) implement the four planes the game enables at startup.

## Running on the Mac

Use `--platform mac` with the NSP build script and run the command it prints. Add `DM_METAL_HUD=1` to see the frame rate. Select **Start Game** and let the intro finish to reach the beach. [NSP build script](../../../scripts/build_ipa_from_nsp.py)
