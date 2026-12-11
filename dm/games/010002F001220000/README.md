# NAMCO MUSEUM (`010002F001220000`)

Update 1.0.2 (`v131072`) over the base game. Nintendo SDK 3.5.3; Unity IL2CPP and NVN (device API 53.313 in the Mac run). This is the NAMCO MUSEUM application, not the separately packaged PAC-MAN Championship Edition 2 Plus.

## Profile

Loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The RomFS marker is `Data/resources.assets.resS`. No title-specific executable patches are required. The profile retains the memory layout from the Mac-tested survey; the NPDM declares no system resource. Shader tables are generated from the game files during packing rather than checked in.

## Mac test

The packaged 1.0.2 app built on `43ff3b7906a5` with the equivalent provisional settings and shader chain `b341aeaeeb85`. All 590 shaders compiled. An Apple M6 (16 GB) play session lasted about 7 minutes 45 seconds (27,900 frames sampled) with a median of 60.0 fps, no reported audio underruns, and exit 0 from the Home prompt. The run logged one AVC decoder submission error (`-12909`); it did not stop play. Coverage of individual arcade titles, multiplayer, and iOS has not been established.
