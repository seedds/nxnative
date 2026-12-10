# Pokémon Legends: Z-A – Nintendo Switch 2 Edition (`0400F43008C44001`)

The Switch 2 program, 2.0.2 (v393216), SDK 19.3.11 built for the Switch 2 (`Ounce`), NVN2. Game Freak's Trinity engine. Modules `main` and `sdk`. The Switch 1 game is [0100F43008C44000](../0100F43008C44000/README.md); this program reads the same `arc/data.trpfs` but has its own build IDs, so none of that profile's code patches apply.

**Plays on the Mac** (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-10): a few minutes in Lumiose City after the train arrival, with the world and characters drawn correctly, holding the game's 60 fps. Correct 3D needs the NVN2 feedback reader for several buffers (see [Rendering](#rendering)).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main sdk` | [`game.tsv`](game.tsv) | `subsdk0` and `subsdk1` are C libraries `main` does not need from the host |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000` | `game.tsv` | `main` sets no heap and maps its memory itself in the alias region |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | `game.tsv` | the Switch 2's 9 GB pool; the NPDM declares 16 MB of system resource |
| `depth_mode zero` | `game.tsv` | the game sets near = 0 at boot |

## Add-ons

| Index | Title ID | What |
|---|---|---|
| 1 | `0100F43008C45001` | the Switch 2 Edition upgrade, one `dummy` file |
| 2 | `0100F43008C45002` | Mega Dimension, one `dummy` file |

Both are reported through the add-on content service at boot (`aoc: reporting 2 add-on contents {1,2}`), and the game opens index 2's image.

## Memory

In its first 15 s the game's regions reach alias +12.06 GB, past the 4.375 GB alias region only by StandardAllocator regions, which the host makes fit. Longer play is not measured.

## Rendering

Trinity skins characters and world geometry on the GPU with transform feedback: vertex-only programs run under rasterizer discard and write positions, normals and tangents to feedback buffers the next draws read. In this build 28 such shaders write 2, 3 or 4 buffers (`2021b3d03e66db7e`: strides 12/12/4/4). With only the single-buffer NVN2 table understood, none of them got a capture entry and the world drew as a few huge flat untextured polygons while 2D layouts were right (shaders.md, "NVN2 feedback tables with several buffers").

## Shaders

28,649 shaders from `arc/data.trpfs` and `main`, all built for the Mac with 0 failures. The pipeline archive for `applegpu_g16s` is about 2.4 GB.

## Known

- One `memory pool …: the zero-copy buffer was refused, created at retry 1` line per run: the retry succeeds, as on the Switch 1 program.
