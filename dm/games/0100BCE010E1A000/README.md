# NAMCO MUSEUM ARCHIVES Vol 2 (`0100BCE010E1A000`)

Base 1.0.0 (`v0`), SDK 9.3.1 and NVN. This is the second NES/Famicom collection, the one that includes Battle City.

## Profile

Loads `main` and `sdk`, with `alldata.bin` as the RomFS marker. The NPDM declares no system resource; the profile keeps the Mac-tested memory layout. NVN shader tables are generated from the game files during packing. No title-specific executable patches are needed.

## Mac test

The packaged Mac app built on `43ff3b7906a5` with equivalent provisional settings and shader chain `b341aeaeeb85`; all 484 shaders compiled. The Apple M6 play session (16 GB, macOS 27.0.1) lasted about 3 minutes, with 11,100 sampled frames at a median 60.0 fps, a DualSense assigned to player 1, no red errors or crash, and exit 0. The first audio callback report logged 131 underruns (355 ms zero-padded); subsequent reports had none. The longest logged frame was about 101 ms. Coverage of individual games, multiplayer and iOS was not established.
