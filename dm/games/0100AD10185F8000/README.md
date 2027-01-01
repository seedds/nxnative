# Nintendo World Championships: NES Edition

Switch update 1.1.1 (`v131072`), SDK 15.3.4, NintendoWare Bezel Engine
1.59.0, NVN. [Profile](game.tsv) · [Games](../README.md#games)

## Profile

The game loads GLSLC in `subsdk0` and NintendoSDK_movie in `subsdk1`.
The NPDM declares 16 MiB of system resource. During the Mac address check,
StandardAllocator reserved 60 GiB and mapped 1.84 GiB in the first 15 seconds.
The host already fits this reservation to the alias region. No game patch
was needed.

The game sets NVN near depth to zero at boot. The existing Bezel archive
reader and main executable scan found 2,648 shaders. All compiled on Mac,
and the 1.1.0 prewarm list built 43 render pipelines and one compute pipeline
on 1.1.1 without failures.

## Mac gameplay

Select One Player with A. On a fresh save, advance the introduction and
choose a player icon and Hype Tag. In Speedrun Mode, select Super Mario Bros.,
Mushzoom, then Start. After the countdown, the player view shows World 1-1
and the challenge timer advances alongside the personal best replay panel.

On an M4 Pro running macOS 27.2.1, the 1920×1080 output measured 59.5 and
60.0 fps in consecutive 300-frame samples while standing at the start
(frames 15,601–16,200). The test ended before completing the challenge.
Other challenges, Party Mode, online play and iOS remain untested.
