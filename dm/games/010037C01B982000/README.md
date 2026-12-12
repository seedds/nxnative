# Xuan Yuan Sword: Mists Beyond the Mountains (`010037C01B982000`)

The Switch base package `v0` has display version 4.0.5 and uses Nintendo SDK 15.3.2. SWD3engine presents through SDL's OpenGL ES 2.0 renderer and uses NVN in the opening movie path. [Game profile](game.tsv)

## Build

The profile loads `main`, Nintendo's movie player (`subsdk3`), its GLSLC compiler (`subsdk4`) and `sdk`. The host provides EGL and GL. `subsdk2` is byte-for-byte identical to `sdk`. The engine allocates its arena in `main`'s BSS, and the NPDM declares no system resource.

The packer captures four GLSL stages at the title screen and selects **A New Beginning** to collect the movie's fifth GLSL stage and two GLSLC outputs. The game needs both shader libraries. [GLSL capture list](gl_capture.tsv)

## Mac testing

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), the development build reached the title menu, played the opening movie, and entered the prologue at the Venice tavern. At 1920 × 1080, the title menu averaged 60.0 FPS over 5 seconds and the stationary tavern scene averaged 60.0 FPS over 10 seconds, counted from the Metal display link. The movie decoded 30 pictures per second. The run logged one 3.7 ms movie audio underrun, zero tavern audio underruns, and zero missing shaders or dropped draws.

The test stopped in the opening dialogue. Later gameplay and iOS remain unverified. Final Mac and iOS builds were skipped.

## Running on the Mac

Build with `scripts/build_ipa_from_nsp.py --platform mac` and use the command it prints. Add `DM_METAL_HUD=1` to show the performance HUD. At the title screen select **A New Beginning** to start the opening movie. Press B to skip the movie and continue to the tavern.

## Found on this game

- [OpenGL ES loaders that require glShaderBinary](../../../docs/reference/rendering.md#opengl-es-loaders-that-require-glshaderbinary) explains the renderer startup failure.
