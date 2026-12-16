# Atelier Lydie & Suelle: The Alchemists and the Mysterious Paintings (`0100512005AD2000`)

Japanese launch cartridge, 1.0.0 (`v0`), SDK 1.6.0, NVN. The [profile](game.tsv) names the application and registers the launch modules. The Mac shader build produced 1,034 of 1,034 shaders.

## Startup with existing system data

The startup scene waits for a timer that starts when the loading dialog opens. The worker can set the save state to 3 (loading) at `main+0x2a9f4` and then to 0xff (finished) at `main+0x2aacc` between frames. The scene can miss the loading state even though it read and applied the 1,152-byte `SYSTEM_DATA` successfully.

The scene's save poll returns 3 once when it applies system data. The [startup stub](patches.py) checks that return value and takes the game's existing open-dialog branch only when the dialog exists and is still closed. Other results continue through the original dispatch. Both sites are checked on main build `9d3f2f4040a8cf6d713cecdc0f7d9463`. No other build uses these addresses.

## On the Mac

Use Japanese and package `v0`. Press A to advance, Plus to skip the opening, A to start a new game, then move with the left stick in the first outdoor scene. On an M4 Pro both a fresh save directory and a copy of existing system data reached this scene and responded to movement. With existing data, two of four unpatched runs stayed black through 54 seconds of captures. All four patched runs advanced. Later save slots have not been tested.

## Open

The host reports two lookups of `nvnDeviceWaitForError` and an unapplied voice biquad filter. Later chapters and iOS hardware remain untested.
