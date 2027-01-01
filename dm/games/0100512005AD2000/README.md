# Atelier Lydie & Suelle: The Alchemists and the Mysterious Paintings (`0100512005AD2000`)

Gust's engine on Koei Tecmo's KTGL, NVN. The [profile](game.tsv) defaults to
1.0.7 (`v458752`, SDK 10.6.0), tested in Korean. The Japanese launch cartridge
is 1.0.0 (`v0`, SDK 1.6.0). Use the full pad for the right-stick camera and
D-pad menus.

## Startup with existing system data

The save worker can read and apply the 1,152-byte `SYSTEM_DATA` between
frames. On 1.0.7 it set the status to 3 at `main+0x31284` and to 0xff at
`main+0x3135c` in the same frame. The scene missed the loading status and
never opened the banner. Its one-second timer stayed at zero and state 2
kept presenting black frames even though the load had succeeded.

The [shared engine patch](../../tools/engine_patches.py) locates the same
[boot scene as DX](../01001A5014220000/README.md#boot-system-load-banner-deadlock-resolved).
It replaces just the branch that waits for the banner timer after the load
finishes. The game still checks the load result, enters state 3 and closes
the dialog if present. A visible banner can now close before one second.

| Version | Timer branch in main | Dialog constructor | Close (vtable +0x40) |
|---|---|---|---|
| 1.0.0 | `0x115fb0` | `0x1a370` | `0x1a6b4` |
| 1.0.7 | `0x121840` | `0x1fd70` | `0x20340` |

Both constructors clear the open flag at +8. When it is zero, Close skips
the animation calls, sets the closed flag at +9 and returns. Both callers
also check the dialog pointer before dispatch. The offsets above document
the disassembly. The locator uses no build IDs or fixed addresses.

## On the Mac

Pack the base and update together with `--package v458752 --language ko`.
Press A through the logos and Plus to skip the opening. With existing
system data, choose Load Game, select the first slot, confirm and use the
left stick to move in the atelier. With an empty save directory, choose New
Game to reach the opening scene.

## Open

Later chapters and iOS hardware remain untested. The Japanese 1.0.0 build
previously logged two lookups of `nvnDeviceWaitForError` on startup.
