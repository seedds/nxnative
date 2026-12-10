# Pokémon Scarlet – Switch 2 program (`0400A3D008C5C000`)

4.0.0, SDK 19.3.9 built for the Switch 2 (`Ounce`), NVN2. Game Freak's Trinity engine, as in the Switch 1 game ([0100A3D008C5C000](../0100A3D008C5C000/README.md)) and Pokémon Legends: Z-A, whose RomFS layout it shares; `main` and `sdk` have their own build IDs, so none of the Switch 1 profile's patches apply. `subsdk0` and `subsdk1` (C libraries) and `subsdk2` (the SDK's movie library) are not loaded.

**Plays on the Mac** (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-10): from the language and character setup into play, about 5 minutes running around, holding 60 fps, with the New Uniform Set add-on (`0100A3D008C5D001`, index 1: one `keyfile.dat`). It needs the host and translator changes below.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main sdk` | [`game.tsv`](game.tsv) | the other modules are libraries the host supplies |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1000000` | `game.tsv` | virtual address memory and no heap: the game maps its memory itself; in its first 15 s its StandardAllocator regions reach alias +32 GB, which the host makes fit |
| `depth_mode zero` | `game.tsv` | the game sets near = 0 at boot |
| `bt` and `btm:u` with no radio | host (`hle_bt_sv.c`) | boot |
| NVN2 feedback tables with several buffers, read by location | shader build (`dmsh_ampere.py`) | characters and the world |
| `SURED` with another memory order | translator | one pixel shader |

## Bluetooth

`nn::bluetooth::InitializeBle` (Pokémon GO Plus + support) is linked into `main` without symbol names, so the host's take-overs by name do not reach it: the game connects to `bt` and `btm:u` itself at boot, and aborted when they were refused or answered with zeros. The host serves both as Bluetooth with nothing in range (services.md, "Bluetooth LE services with no radio"): every event the game acquires is real and never fires, scans find nothing and connects fail. A Pokémon GO Plus + cannot be paired.

## Skinning

Trinity skins characters and the world on the GPU with transform feedback. 64 vertex shaders here write 2 to 4 feedback buffers, in tables that name a location and a run of its components (control byte `+0x55` 1) where Z-A's name each component. Without both readers the setup screen's character and the world drew as flat slabs (shaders.md, "NVN2 feedback tables with several buffers" and "NVN2 feedback tables by location").

## Shaders

113,037 shaders from the RomFS, all built for the Mac. `3f474981ab7d7c14` (pixel, `special/imgui.trsha`) takes a `SURED` with memory order `0b1010` in bits 77..80, which the translator refused until it accepted that order beside `0b0111`; without it the setup screen flickered. The pipeline archive for `applegpu_g16s` is 6.1 GB (about 20 minutes on an M4 Pro).

## Open

- `[RED] NVN unimplemented function called: nvnCommandBufferSetConservativeRasterDilate` once at the setup screen, as on the Switch 1 game (rendering.md, "Conservative rasterization remains unimplemented"); no visible effect found.
- Only the setup and about 5 minutes of play have been checked.
