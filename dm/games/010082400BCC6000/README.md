# Untitled Goose Game (`010082400BCC6000`)

Switch update 1.1.2 (`v458752`) uses Unity 2018.4.1f1 IL2CPP, FMOD and NVN 53.312 from Nintendo SDK 8.2.0. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The NSP script built all 4,511 shader stages for the Mac. It found 4,507 stages in Unity assets under `Data` and four GLSLC stages in `main`. The game selects near-zero NVN depth, which the profile also uses for pipeline prebuilds. In the first 15 seconds of `nnMain`, the title's memory regions reached 3.21 GiB into its 4.38 GiB alias region.

## Found on this game

- The existing Unity `ThreadedStreamBuffer` rule matched all eight load-acquire sites in this build. The game booted past the loading screen where the Unity graphics worker previously stalled. [Unity's stream buffer handshake](../../../docs/reference/threads.md#unitys-stream-buffer-handshake-loses-a-wake-up-on-apple-cores)

## Mac testing

On 2026-12-04, the Mac development host booted from an empty save, reached the title, started a single-player game and responded to the opening honk. It exited cleanly with audio enabled and no `[RED]` lines. The run used an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2 build 27B52), a 60 Hz display and 1920×1080 game output in a window with the Metal HUD. The game used its default frame pacing.

| Scene | Sample | On-screen FPS |
| --- | ---: | ---: |
| Title screen | 6 s | 60.0 |
| Opening path after honking, standing still | 10 s | 60.0 |

Neither sample dropped a frame. The base version, save reload, later gameplay, two-player mode and iOS remain unverified. Final Mac and iOS packages were skipped.

## Running on the Mac

Use `--platform mac` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py) and run the command it prints. Choose Begin, Single player and an empty save slot, then press Y to honk when prompted.
