# Spelunker HD Deluxe (`010042B015582000`)

The [game profile](game.tsv) covers the Switch base release 1.0.0 (`v0`). It uses Unity 2019.4.21f1 (IL2CPP), FMOD, Nintendo SDK 10.4.1 and NVN. The game imports the movie module (`subsdk0`) alongside `sdk`. No game-specific code patches are needed.

## Memory and graphics

The NPDM declares 16 MiB of system resource memory. In the first 15 seconds of `nnMain`, address reservations reached 3.27 GiB into the 4.375 GiB alias region. The profile keeps the full application pool.

Unity sets the NVN near depth to zero at startup, so `depth_mode zero` matches it during pipeline creation. The shader split found 74,102 stages under `Data/` and 11 in `main`.

## Playing on Mac

Press **L + R** at the title screen. Use **A** to select **Adventure → Solo Excursion (Solo Play) → New Game**. Keep **Area 1** and **3D** and confirm with **A**.

The Mac development build compiled all 74,113 shaders and reached Stage 1 on an Apple M4 Pro running macOS 27.2.1 with audio and the Metal HUD enabled. Standing still in the starting lift from 54 to 64 seconds after launch, the game rendered 599 frames (59.9 fps). Median frame time was 16.66 ms and p95 was 16.95 ms. The display averaged 60.0 fps with no reported drops.

The game created a save and exited cleanly. The gameplay log had no `[RED]` lines or audio underruns. Later stages, multiplayer and iOS remain untested.
