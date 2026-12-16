# Layton's Mystery Journey: Katrielle and the Millionaires' Conspiracy – Deluxe Edition (`0100FB700D224000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over `v0`. SDK 7.3.2, CRIWARE audio, EGL/OpenGL and NintendoSDK_movie. The host supplies the GL imports in place of `subsdk0` and loads the movie module (`subsdk1`). The [capture list](gl_capture.tsv) covers the seven vertex and fifteen fragment shaders built at startup.

## Running on Mac

Run `python3 scripts/build_ipa_from_nsp.py "<NSP folder>" -k "<prod.keys>" --platform mac` and use the command it prints. Confirm the autosave notice on first launch. Select **New game** with A, enter a player name and confirm. For a scripted opening, set `DM_KBD=Kat` and press A periodically through the menus and dialogue. During a movie, press B to show **Skip**, B again to select it and A to confirm **Yes**.

Verified in American English on the Mac development host through autosave (`head.lmj`), the title screen, name entry, movie playback and skipping, the prologue **Lady and a Tramp** and the interactive board of Puzzle 001, **Care for a Cake?**. The run logged no missing shaders, dropped draws or audio underruns. Puzzle completion, later cases, standalone v0 and iOS are unverified. Final Mac app and IPA packaging were skipped.

## Frame rate

Apple M4 Pro at 1920 × 1080 with audio enabled. Timing uses elapsed wall time between the host's GL frame records. The opening movie presented at 60.0 fps (frames 4200–5400 in 20.00 seconds). The decoder reported 24 pictures per second. Puzzle 001 averaged **59.7 fps** (frames 9600–10500 in 15.07 seconds, including a screenshot at the start). No frame-rate patch.

## Found on this game

- [OpenGL struct arrays and scalar boolean mix](../../../docs/reference/rendering.md#opengl-struct-arrays-and-scalar-boolean-mix) (resolved). Seven fragment shaders failed to compile during capture before a null access at `main+0x2e0b48`. A clean capture now compiles all 22 stages and reaches the frame loop.
- [Monotonic clock context conversion during SDK initialization](../../../docs/reference/services.md#monotonic-clock-context-conversion-during-sdk-initialization) was observed on the separate Korean release (1.0.0, SDK 5.4, `0100BEA00B9A4000`).
