# DELTARUNE (`0400303021AAC000`)

The [profile](game.tsv) registers Switch 2 update `v655360`. The NUP lacks display-version metadata. GameMaker Studio 2 uses desktop OpenGL through EGL with Nintendo SDK 19.3.7 (Ounce). The host supplies those graphics imports and loads the game, the movie module and the SDK. Startup requests an 8.94 GiB heap. The executable uses the standard rewriter without title-specific patches.

## Mac testing

The Mac development build selected a local user, saved the launcher settings, restarted the same program with Chapter 1's command line and displayed the opening dialogue. All five chapters drew their first frames in separate boot checks using the offline library. The library contains 169 stages, from the 48 built-in stages in [`gl_capture.tsv`](gl_capture.tsv) and 121 distinct stages from the chapter data.

Chapter 1's opening ran at **30.0 fps** on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode 27.2), with audio and the Metal HUD enabled. The game used a 1920 × 1080 surface. Metal submitted 900 frames across 1,800 ticks of the 60 Hz display link with zero frames dropped by merging in that sample. The host keeps the game's original timing.

Build with the [NSP script](../../../scripts/build_ipa_from_nsp.py) using `--platform mac`, then run the command it prints. Choose a local user when prompted. The Mac keyboard maps `J` to A, `K` to B, and `W`, `A`, `S` and `D` to directions.

## Found on this game

- [Advertise GL's ES 2.0 compatibility entry points](../../../docs/reference/rendering.md#advertise-gls-es-20-compatibility-entry-points)
- [Query the current GL draw buffer](../../../docs/reference/rendering.md#query-the-current-gl-draw-buffer)
- [GameMaker custom shaders in game.win](../../../docs/reference/shaders.md#gamemaker-custom-shaders-in-gamewin)
- [Shared memory maps in the ASLR region](../../../docs/reference/memory.md#shared-memory-maps-in-the-aslr-region)
- [Restart the current program with a launch parameter](../../../docs/reference/services.md#restart-the-current-program-with-a-launch-parameter)

## Open

- Startup logs `glDisable(GL_DITHER)`. The Metal backend already draws without dithering. The host also discards a signal to a destroyed system event. The opening ran through both warnings. [Service-event producers follow the binding lifetime](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime)
- Later gameplay, the standalone base version and iOS device behavior remain unverified. Final Mac and iOS packages were skipped.
