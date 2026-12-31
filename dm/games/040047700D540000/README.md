# Clubhouse Games: 51 Worldwide Classics (Switch 2) (`040047700D540000`)

The [game profile](game.tsv) registers the Switch 2 version 2.0.1 (`v0`, in the base package) on Nintendo SDK 20.5.3 (Ounce), NintendoWare Bezel Engine 1.44.0 and NVN2. The host loads `main`, `subsdk0`, `subsdk1` and `sdk`; one NRR registers the 89 NROs in `nro/Ounce_Release`. The [original Switch version](../010047700D540000/README.md) has its own profile.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0`, `mem_reserve 0x270000000`, `app_pool 0x240000000` | The NPDM declares no system resource, and the SDK is built for the Switch 2: its 9 GB pool. The game sets an 8.94 GB heap. |
| `depth_mode zero` | The game sets near depth to zero. |
| `op_mode handheld` | Taken from the original version, whose menu and introduction accept touch in handheld mode. The Mac runs below were in console mode. |
| `romfs_marker Archive/menu2.ounce.bea` | This menu archive identifies the game's RomFS. |

No game-specific patch is needed.

## Shaders

The splitter found 170,966 shaders (85,511 vertex, 85,432 pixel, 23 compute). All of them build for the Mac with two general chain fixes, which are not part of this profile:

- vertex shader `cf96a2d1c19d4809` never finished compiling in Metal's front end (about 860 sparse storage accesses);
- 80 pixel shaders, among them the engine's spot, box, point and directional lights, hold NVN2's fragment shader interlock inline.

## Mac playtest

On an M4 Pro with macOS 27.3.1, in console mode, with both fixes: the menus, the golf game and a dice game. First-run setup (**Single System**, **1 Player**, a figurine, then the first guide on the globe) writes `TblSaveData`; until it is finished, **Local Play**, **Online** and **GameShare** cannot be selected. The game held 60 fps (frame time p50 16.67 ms, p95 up to 17.6 ms over 300-frame windows) with no `[RED]` line.

- **Resolved in the host, outside this profile.** One run ended in `CRASH sig=11 addr=0 pc=sdk+0x634618` in `nn::chat::ClearScreenSharingDisallowList`, which the host did not hook, with golf (`gam003.nro`) loaded. With the hook, leaving golf returns to the menu and the run exits cleanly.
- **Not checked.** GameShare (the host has no session to offer), local and online play, handheld mode and touch, the other games, iPhone and iPad.
