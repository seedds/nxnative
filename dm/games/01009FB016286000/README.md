# Sonic Origins (`01009FB016286000`)

Update 2.0.2 (`v393216`), Nintendo SDK 13.3.0, NVN and CRIWARE. The same program loads the optional Sonic Origins Plus content.

## Profile

Loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The RomFS marker is `raw/sound/SCD_music.awb`. No title-specific executable patches. The NPDM declares zero system resource; the profile keeps the memory layout used in the Mac playtest. Shader tables are generated at build time. The existing pipeline prewarm manifest is unchanged.

## Mac test

The packaged Mac app on `43ff3b7906a5` used the equivalent provisional settings and shader chain `b341aeaeeb85`. All 4,474 shaders compiled. On an Apple M6 (16 GB, macOS 27.0.1), the play log reached 11,700 sampled frames with a median 59.9 fps, DualSense assigned to player 1, no logged audio underruns, and exit 0. One NVN texture-type mismatch was logged; it did not interrupt the session, and its visual impact was not verified.

The Mac build reported and mounted all four add-ons: Start Dash Pack, Premium Fun Pack, Classic Music Pack, and Plus Content Pack. This confirms add-on loading, not play coverage of every game or mode. Multiplayer and iOS are unverified.
