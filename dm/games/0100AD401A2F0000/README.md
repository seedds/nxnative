# Wargroove 2 (`0100AD401A2F0000`)

Update 1.2.12 (`v983040`), Halley 3.3.48 on NintendoSDK 20.5.17 with NVN. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares zero system resource. The game starts with the 4 GiB address layout and uses the application pool.
- The RomFS has 12 Halley asset packs. `shaders.dat` contains 71 Switch BNSH programs. The split yields 92 distinct shader stages and 60 vertex/pixel pairs. All 92 stages compile for Metal and all 60 pipeline bases prebuild successfully.
- Halley sets NVN depth to zero-to-one at graphics initialization. The profile uses that mode when preparing its pipeline archive.
- The host recognizes Halley's Switch movie player and [reports 8,192 bytes for stereo AAC](../../../docs/reference/movies.md#the-aac-output-capacity-and-the-decoded-frame). Halley allocates half that capacity and receives a 4,096-byte PCM frame. The frame-sized answer left it with 2,048 bytes and stalled startup.

## Mac check

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), both logo movies played through with real audio. From the title screen, Story → Campaign opened Memorial Isle. Use the arrow keys or WASD to navigate, J to confirm and K to go back.

The 90-second run reached about 5,400 frames with no host `[RED]` diagnostics. Resident memory settled at 1,487 MiB and Metal allocation at 861 MiB in the opening scene. Halley reported two missing reef sprite variants during load. Both names are absent from the shipped image pack, which contains the neighboring variants. The opening rendered without visible texture corruption. The USB audio output logged one interval with 71 ms of zero padding. The following intervals were clean.

The automatic AAC check reached the title menu twice. On `SIGTERM`, the host suspended graphics and began saving new pipelines. Halley then timed out waiting for a fence and aborted. The original Wargroove logged the same shutdown fence timeout with its earlier, profile-configured host.

The base build, later campaign gameplay, multiplayer and iOS remain untested.

## Found on this game

- [Halley asset packs](../../../docs/reference/shaders.md#halley-asset-packs).
- [The AAC output capacity and the decoded frame](../../../docs/reference/movies.md#the-aac-output-capacity-and-the-decoded-frame).
