# Mario Kart 8 Deluxe – Switch 2 program (`0400152000022000`)

4.0.1, SDK 21 built for the Switch 2 (`Ounce`), NVN2. Nintendo's sead / agl / gsys engine, as in the Switch 1 game ([0100152000022000](../0100152000022000/README.md)), which this program shares its RomFS layout with but none of its code: `main`, `subsdk1` and `sdk` have their own build IDs. `subsdk0` is the SDK's movie library, which the host does not load (it plays the menus' H.264 previews itself).

**Boots on the Mac** (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-10): the title screen's demo race, then the menus, whose movie previews play; 60 fps by the host's per-300-frame counts, no red line. It needs two host changes (below).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk1 sdk` | [`game.tsv`](game.tsv) | `subsdk0` (the movie library) is not loaded |
| `mem_reserve 0x270000000`, `app_pool 0x240000000` | `game.tsv` | the Switch 2's 9 GB pool; `main` sets a heap of at most the pool less 64 MB |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource |
| the Mii model stand-in for `0400000000000802` | host | the demo race at boot |
| both NDSR packs of the NDVE file | shader split | the menus' movie previews |

## Miis

The program mounts its Mii model data as system data `0400000000000802`. Without it the title screen's demo race set up Mii part textures with no format and mapped a null memory pool (`main+0xcd9b5c`, crash at address 0x4). The host serves its blank Mii model stand-in for that ID (`hle_fs.c`; services.md, "The Switch 2's Mii model archive under the Switch's ID"), so the Mii heads are empty, as on the Switch 1 profile. A console's own archive in `<DM_SYSTEM_DIR>/sysdata/0400000000000802/` is used instead when present.

## Movie previews

The menus' previews (512×608 H.264) decode through VideoToolbox. Their YUV-to-RGB conversion is compute shader `108bc79f84256674`, in the second of the two NDSR packs in `UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat`. With only the first pack split, that dispatch was skipped and the previews stayed black (`shader_split.py` `ndve_shaders`; shaders.md, "An NDVE file with two NDSR packs").

## Shaders

76,191 shaders from the RomFS, all built for the Mac with no failures, plus the 2 of the second NDSR pack. The pipeline archive for `applegpu_g16s` is 2.2 GB (about 9 minutes on an M4 Pro).

## Open

- Only the boot, the demo race and the menus have been checked; races, online play and the frame rate in a race have not.
