# Wreckfest (`0100DC0012E48000`)

The update `v131072` has display version 1.0.2. It uses Bugbear's own engine, Nintendo SDK 12.3.9, NVN and Wwise. [Game profile](game.tsv)

**Mac racing verified.** On the Mac the game reached the title screen and drove a race.

## Build

The profile loads `main` and `sdk`. `main` imports nothing from a subsdk that the host does not supply. The NPDM declares no system resource. `main` sets a 2.96 GB heap in a 3 GB heap region: the pool less 64 MB and its 189 MB of bss. The rewriter applies its standard instruction transformations.

The Mac development build compiled all 468 shaders (234 vertex and pixel pairs, no compute shaders). The game selects near-zero depth at startup, and the profile selects the same depth mode for offline pipelines.

## Frame rate

The game asks for present interval 2 (30 FPS) and steps by the time that passed. The profile uses display pacing (`present_interval display`) with a 60 FPS target. [Shared display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

At 60 FPS the race timer matched a stopwatch over about 30 seconds of a race, so the game runs at real speed.

Two runs went from boot through the title screen into a race. They were measured on an Apple M3 Max with 36 GB on macOS 27.3 and Xcode 27.2 (27B52), at 1920 × 1080 in a window:
- The first run, about 3 minutes, averaged 59.6 FPS.
- The second run averaged 59.7 FPS.
- In both runs the 5-second averages ranged from 56.0 to 60.0 FPS.

Select **30 fps** in the launcher's **Frame rate** setting, or set `DM_FPS_TARGET=30` for a development run. 120 FPS is not offered (`fps_max`), because its speed has not been checked against 60.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py --platform mac` with the package folder and key file, then use the command it prints. Add `DM_METAL_HUD=1` to show the performance HUD.

The boot and race logs had no `[RED]` lines once `nvnQueueBuilderGetMemorySize` was implemented. iOS, online play and the DLC car packs remain unverified.

## Found on this game

- [Queue builder size getters](../../../docs/reference/nvn-objects.md#queue-builder-size-getters): the game reads back its queue memory size with `nvnQueueBuilderGetMemorySize` at start-up.
