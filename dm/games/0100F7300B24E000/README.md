# Sega Mega Drive Classics (`0100F7300B24E000`)

Update 1.0.2 (`v131072`) uses Unity 2017.4.4f1 IL2CPP and Nintendo SDK 4.5.0. The room interface and the collection's Mega Drive emulator render through NVN.

## What it needs

The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The NPDM declares zero system resource, so the host uses the standard 4 GiB address-space layout with a 3.25 GiB heap region. The shader split reads the Unity assets and programs in `main`. All 3,068 shaders compiled for Mac and iOS.

## Mac playtest

From the room, turn right toward **Games Library** with the left stick, then press **A** to open the shelf and again to launch a title. The room's TV shows static while no game is running. On an Apple M6 with macOS 27.2.1, the library opened **Alex Kidd in the Enchanted Castle** and ran through to its first stage. The standing-still check rendered at 1920 × 1080 with a 16.66 ms median frame time and no `[RED]` lines.

## Open

- Extended gameplay, other titles, and multiplayer.
- The unsigned iOS archive passed verification. iPhone and iPad testing remain open.
