# Animal Crossing: New Horizons – Nintendo Switch 2 Edition (`04006F8002326000`)

The Switch 2 program, 3.0.3 (v2228224), SDK 20.5.4 built for the Switch 2 (`Ounce`), NVN2. Nintendo EPD's own engine (code name Park, `main` is `Ounce64\Product\code\Park.nss`). Modules `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The Switch 1 game is [01006F8002326000](../01006F8002326000/README.md); this program shares its RomFS layout but not its build IDs.

**Plays on the Mac**: about 15 minutes at the game's native 30 fps, with no issues (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-10). In the tested session: 2560×1440 drawable, no crash and no red line. Boot needs the host's GameChat local camera take-overs (PR #3923): without them the game crashes about 1.5 s in.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | `subsdk0` is the movie library |
| `mem_reserve 0x270000000`, `app_pool 0x240000000` | `game.tsv` | the Switch 2's 9 GB pool; `main` sets a heap of at most the pool less 64 MB |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource |
| upgrade add-on, index 900 | the build's DLC | the Switch 2 Edition mode (see [Add-ons](#add-ons)) |

## Add-ons

At boot (`main+0x887588`) the game lists the add-ons it owns and mounts two of them:

| Index | Title ID | Mounted as | What |
|---|---|---|---|
| 900 | `01006F8002327384` | `aocup` | the Nintendo Switch 2 Edition upgrade, free, with no files |
| 1000 | `01006F80023273E8` | `DLC01` | Happy Home Paradise |

The add-on IDs are the Switch 1 application's (NACP add-on base `01006F8002327000`), so a NUP holds them beside the `04…` base and `pack_nup.py` maps them to 900 and 1000. The upgrade's package needs a `romfs/` directory even though it is empty: without one the scan stops with `DLC 01006F8002327384 has no romfs/`. Indices 300 (Pocket Camp ticket) and 301 (Nintendo Switch Online items) each hold one marker file.

## GameChat

The game calls `nn::chat::AttachToLocalCameraImageProcessingModeChangedEvent` at boot (`main+0x16ab0d8`) and `GetLocalCameraImageProcessingMode`. With no take-over, the SDK's version reads a null service object (`sdk+0x631f48`). `hle_misc.c` binds the event without signalling it and returns the default mode, as for the other GameChat camera calls.

## Shaders

16,652 shaders from the RomFS, all built for the Mac with 0 failures.
