# Hyper Light Drifter - Special Edition (`01003B200B372000`)

The [profile](game.tsv) registers Switch update 1.3.1 (`v262144`) over the base game. The GameMaker runner uses Nintendo SDK 4.5.0 and opens an OpenGL ES 3.0 context through EGL. The host supplies EGL and OpenGL ES, so the game loads `main`, `subsdk1` (NintendoSDK_movie) and `sdk` without the OpenGL driver in `subsdk0`. No game-specific code patches are needed.

## Memory and shaders

The NPDM declares zero system resource. The runner requests a 3.14 GiB heap in the 3.25 GiB heap region.

GameMaker compiles all 77 [captured stages](gl_capture.tsv) before opening the user picker. The list lets the packer stop the windowless capture there. The Mac shader library contains 35 vertex and 42 fragment stages. The packer reads 29 stages from `game.win` and the other 48 from the capture.

## On the Mac

Run the command printed by [the NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Select the local player in **Choose a user**. Press **A** (Mac **J**) to start a new game on **Standard** and enter a name. The test used `DM_KEYS='f600:A*14/68'` and `DM_KBD=Test` after selecting the user.

The opening movie played through at 960 × 540 and 30 fps with stereo AAC audio. The game committed save data and reached the campfire, where the Drifter responded to the left stick. The host logged one skipped signal to a [destroyed system event](../../../docs/reference/threads.md#service-event-producers-follow-the-binding-lifetime) at startup. It had no visible effect on the opening. The host reported no missing shaders, dropped draws or audio underruns.

## Frame rate

On Apple M6 with macOS 27.2.1, the windowed development host rendered at 1920 × 1080 with a 2560 × 1440 drawable, audio and the Metal HUD enabled. Standing still at the campfire, the game ran at **59.5 fps** before moving (frames 13,200–13,800 in 10.083 s) and **60.0 fps** after moving (frames 15,000–15,600 in 10.000 s). Both samples use elapsed time between EGL swap log entries, exclude screenshots and had no frames dropped by display-link merging. The game controls its own frame rate.

## Open

The base version alone, later areas, save reloads and iOS remain untested. Final Mac and iOS packaging was skipped.
