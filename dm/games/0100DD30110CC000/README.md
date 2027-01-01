# Exit the Gungeon (`0100DD30110CC000`)

Switch update 2.1.3 (`v262144`) over the base game. Unity 2018.4.16f1 IL2CPP with Wwise, Nintendo SDK 9.4.1 and NVN 53.313. The Mac development host reached the opening tutorial area. Combat, later floors and iOS remain untested.

## Profile

[`game.tsv`](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares 16 MiB of system resources. Unity reserved a 3.14 GiB address region ending at +3.21 GiB, within the profile's 4.375 GiB alias budget. The game uses the shared rewriter and its own frame limit.

The Mac shader build had all 16,785 shaders ready, 16,780 from `Data` and five from `main`. Unity selected near-zero depth at startup, so `depth_mode zero` matches the offline pipelines to the game.

## Mac check

With a fresh save, use `DM_KEYS="f210:Plus,f290:Plus,f370:A,f430:A,f650:A*48/30"` to skip the intro and advance the dialogue until the guards point out Sir Manuel. Pressing Plus again in the room opens the pause menu.

On an Apple M4 Pro running macOS 27.3.1, the game wrote `SlotA.save` and the host reported no red diagnostics, unimplemented calls or audio underruns during the 65-second check.

For timing, a separate run kept the window visible with `DM_WINDOW_TOP=spaces` and the Metal HUD off. At 1920×1080, the four 300-frame samples ending at frames 2100–3000 measured 59.6, 59.6, 59.8 and 59.8 fps as the character entered the corridor and stood still. Median frame times were 16.66–16.67 ms. The earlier sample spanning the initial load into the room measured 40.6 fps.
