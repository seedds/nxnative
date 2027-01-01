# Crash Bandicoot N. Sane Trilogy (`0100D1B006744000`)

The Switch base version 1.0.0 (`v0`) uses Vicarious Visions' Alchemy engine, Havok, FMOD, Bink and NVN from Nintendo SDK 3.5.3. The three games are one program: `main` loads them from the archives of the RomFS. The [profile](game.tsv) loads `main`, the GLSLC compiler (`subsdk0`) and `sdk` through the standard rewriter.

## Profile

- The NPDM declares zero system resource. `main` sets a heap of at most the application pool minus 64 MB: a 3,328 MB heap region.

## Shaders

`archives/shaders_nx.pak` is an Alchemy IGA archive of version 12, where [Crash Team Racing Nitro-Fueled](../0100F9F00C696000/README.md#shaders) has version 13; the layout is the same. The split takes 1,635 stages from that archive and the executable, and a boot capture adds the ones `main` compiles at run time from its 5 GLSL sources. All 1,635 translate for the Mac and for iOS.

## Frame rate

The game asks for two refreshes per frame. `CClock::update` advances it by the elapsed system ticks. The [profile](game.tsv) uses the existing [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) at 60 FPS, with one refresh per frame. The Frame rate setting or `DM_FPS_TARGET=30` uses two.

The same scripted moves in N. Sanity Beach (Crash Bandicoot), with the player's position and the game clock read once per frame from the Mac host's memory by a local test build, at each setting:

| | 30 FPS | 60 FPS |
|---|---|---|
| Frames per second of game time | 30.0 | 59.8 |
| Game clock / real time | 0.9999 | 1.0000 |
| Height of a held jump (5 jumps) | 177.0 to 183.4 | 180.1 to 180.2 |
| Time in the air, held jump | 0.83 to 0.87 s | 0.78 to 0.80 s |
| Height of a tapped jump (3 jumps) | 106.1 to 114.8 | 115.3 to 118.9 |
| Median running speed (units / s) | 458.1 | 459.2 |

The time in the air is read to the nearest frame, 33 ms at 30 FPS. The physics of the vehicle levels was not measured.

## Found on this game

- [LZMA-compressed shaders in Alchemy IGA archives](../../../docs/reference/shaders.md#lzma-compressed-shaders-in-alchemy-iga-archives) (version 12).

## Running on the Mac

Run the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`, then run the command it prints.

Buttons, found by playing: B jumps, Y spins, A or R crouches and slides (Crash Bandicoot 2), X skips a cutscene, + pauses. In Crash Bandicoot: Warped, with the powers unlocked, ZL aims the bazooka and A fires it, and ZR runs; on the motorcycle B accelerates and Y brakes; in the plane Y shoots.

## Verification

On a Mac Studio (M2 Max, 32 GB) running macOS 27.0.1, headless and driven through `DM_CTL`, on the build of 2026-12-28 at 1280x720: a fresh save from the logos to the title and the license page; from a save, Crash Bandicoot's map and the start of Jungle Rollers, and the opening of Crash Bandicoot 2 up to its first moves. No `[RED]` line. In 300-frame windows the title ran at 59.6 to 60.0 FPS. With two or three copies running at once, play ran at 55 to 60 FPS and the windows that hold a level load at 29 to 58. It took about 1.7 GB resident and 0.8 GB of Metal allocations.

On a checkout of 2026-12-27, the same Mac also played N. Sanity Beach, and in Crash Bandicoot: Warped the hub, a level on foot, a motorcycle level and a plane level.

The license page of a fresh save starts on Decline: press up, then A, once the board has stopped moving.

On an iPhone Duo (`iPhone19,4`, A20 Pro, iOS 27.3), a personal build from a checkout of 2026-12-27 (`65ef5cb`) with this profile plus the author's own touch-control, picture-shape and startup changes ran two short sessions: across 22 post-start 300-frame windows, 58.9 to 60.0 FPS (except two windows at 51.1 and 55.6 FPS and two while backgrounded), footprint up to 767 MiB, thermal state 0; the log had 10 `[RED]` lines from one moment (frames 1472 to 1475, command buffers discarded as `InnocentVictim` half a second after losing focus, cause unknown, game continued). The IPA of this profile alone builds (95 MB with `--romfs separate`, the RomFS image is 5.6 GB); it has not been run on an iPhone or iPad.

Not checked: the jet ski and submarine levels, most of Crash Bandicoot 2, a whole playthrough of any of the three games.
