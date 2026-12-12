# NAMCO MUSEUM ARCHIVES Vol 1 (`010084E010E18000`)

Update 1.0.3 (`v196608`) over the base game, SDK 9.3.1 and NVN. This is the NES/Famicom collection's first volume, not the arcade NAMCO MUSEUM or Archives Volume 2.

## Profile

Loads `main` and `sdk`, with `alldata.bin` as the RomFS marker. The profile keeps the tested memory settings; the NPDM declares no system resource. The packer generates the NVN shader tables from the game files. No title-specific executable patches are needed.

## Mac test

The packaged Mac app on `43ff3b7906a5` used the equivalent provisional settings, shader chain `b341aeaeeb85`, and all 484 shaders compiled. On an Apple M6 (16 GB, macOS 27.0.1), a play session of about 5 minutes 45 seconds reached 20,700 sampled frames at a median 60.0 fps. DualSense was connected as player 1. The log recorded no audio underruns or red errors and exit 0; the longest logged frame was 101 ms. Individual game coverage, multiplayer, and iOS were not verified.
