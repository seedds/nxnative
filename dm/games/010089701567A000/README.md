# Picross S GENESIS & Master System edition (`010089701567A000`)

The [profile](game.tsv) registers Switch update 1.1.0 (`v65536`). It uses Unity 2019.4.8f1 IL2CPP, FMOD and NVN with Nintendo SDK 10.4.1. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` without game-specific patches.

## Build and boot

The NPDM requests 16 MiB of system resource. Address regions reached +3.30 GiB within the 4.375 GiB alias region during the first 15 seconds of `nnMain`. The game sets near depth to zero, so pipeline prebuilds use `depth_mode zero`. All 542 shaders compiled for Mac, including 532 from Unity data and 10 from `main`.

## Mac controls

Run the command printed by the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press `J` (A) to choose **Picross** and **P001**. Choose **No** for the tutorial and Hint Roulette to go straight to the grid. Move with the arrow keys, fill with `J` and mark an X with `K` (B).

## Mac testing

On an Apple M4 Pro running macOS 27.2.1 (Xcode 27.2 build 27B52), the development host created save data and opened P001. The first two cells showed a fill and an X after moving right. The first run averaged 58.9 submitted fps over 24.2 seconds of play, including display link interruptions. A repeat showed 60.0 fps at the Hint Roulette prompt over 10 seconds.

The active P001 grid displayed **60.0 fps** (600 Metal presentation timestamps in 10 seconds) with a 2560 × 1440 drawable, Metal HUD enabled and the original one-refresh interval at 60 Hz. Neither repeat had display link interruptions. All three runs exited cleanly with no runtime `[RED]` lines or logged audio underruns.

Later puzzles, other modes, the standalone base game and iOS gameplay remain untested. Final Mac app and iOS package builds were skipped.
