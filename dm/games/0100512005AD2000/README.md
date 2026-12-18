# Atelier Lydie & Suelle: The Alchemists and the Mysterious Paintings (`0100512005AD2000`)

Japanese launch cartridge, 1.0.0 (`v0`), SDK 1.6.0, NVN. The [profile](game.tsv) names the application and registers the launch and update modules. The Mac shader build produced 1,034 of 1,034 shaders.

## Startup with existing system data

The startup scene waits for a timer that starts when the loading dialog opens. The worker can set the save state to 3 (loading) at `main+0x2a9f4` and then to 0xff (finished) at `main+0x2aacc` between frames. The scene can miss the loading state even though it read and applied the 1,152-byte `SYSTEM_DATA` successfully.

The scene's save poll returns 3 once when it applies system data. The [startup stub](patches.py) checks that return value and takes the game's existing open-dialog branch only when the dialog exists and is still closed. Other results continue through the original dispatch. Both sites are checked on main build `9d3f2f4040a8cf6d713cecdc0f7d9463`. No other build uses these addresses.

## Update 1.0.7

The update tested in Korean (`v458752`, SDK 10.6.0) can also finish loading within a frame.
On main build `bd1b26d1d892803fdc4c8bc4f1604c62`, the worker set state 3 at
`main+0x31284` and 0xff at `main+0x3135c` in the same frame. The poll at
`main+0xc5ac0` returned 3 while the dialog was still closed. The scene stayed in
state 2 with its timer at zero. The stub checks the result at `main+0x1217fc`
and uses the dialog path at `main+0x121cb8`. A trace confirmed that the dialog
opened once and the scene passed the timer check at `main+0x121844`.

## On the Mac

Use Japanese and package `v0`. Press A to advance, Plus to skip the opening, A to start a new game, then move with the left stick in the first outdoor scene. On an M4 Pro both a fresh save directory and a copy of existing system data reached this scene and responded to movement. With existing data, two of four unpatched runs stayed black through 54 seconds of captures. All four patched runs advanced. On the current branch, both starts reached the title again.

For 1.0.7, use `--package v458752 --language ko` with the base and update together.
The packer derives shader tables for the update (1,036 of 1,036 Mac shaders).
Three launches with copies of existing system data and one with an empty save
directory reached the title. Load Game restored the first slot and the character
moved inside the atelier. Later slots have not been tested.

## Open

The host reports two lookups of `nvnDeviceWaitForError` and an unapplied voice biquad filter. Later chapters and iOS hardware remain untested.
