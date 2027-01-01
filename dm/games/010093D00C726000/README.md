# Downwell (`010093D00C726000`)

Switch update **1.0.2** (`v131072`) uses GameMaker, Nintendo SDK **5.4.0** and OpenGL ES 3.2 through EGL.

## What it needs

- [The profile](game.tsv) loads `main subsdk1 sdk`. The host supplies EGL and OpenGL ES in place of `subsdk0`. `subsdk1` supplies NintendoSDK_movie.
- The NPDM declares no system resource. The runner's 3.14 GiB heap fits the 3.25 GiB heap region.
- The runner compiles [30 vertex and 31 fragment stages](gl_capture.tsv) before user selection. The packer captures them on the Mac and translates them with `gl_shaders.py`. No game-specific code patches are needed.

## Found on this game

**Resolved.** At startup the runner looks up `ShowApplicationError` by name. Calling it at `main+0x4d4778` crashed when reporting that leaderboards and score posting were disabled. [Forced replacements in global runtime symbol lookup](../../../docs/reference/services.md#forced-replacements-in-global-runtime-symbol-lookup) fixed the crash. The offline notice (`2-AR4EA-0001`) is expected. Scripted runs log it and continue.

## Mac check

Select the local user and dismiss the offline notice if shown. Move right into the well and press J (A) to choose Usual Style. The development host reached **Cavern-1** with the offline shader library on an Apple M6 running macOS 27.2.1.

At the well entrance the visible window showed **60.00 fps** (300 frames in 5.000 s). On the first platform in Cavern-1 the game rendered **60.00 fps** (GL frames 3000–4200 in 20.000 s). The window was covered for the latter sample, so the host clock paced it. No dropped draws or audio underruns were reported. The host skipped one signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime) during user selection, with no observed effect.

The base game, later levels and iOS remain untested. Final Mac and iOS packaging was skipped.
