# Mario Kart 8 Deluxe (Switch 2, `0400152000022000`)

Version 4.0.1 (`v0` in the NUP, `v1507328` in the filename), SDK 21.4.7 (Ounce), NVN2 (`device API 231.39`). Nintendo's `sead` / `agl` / `gsys` engine with NintendoWare, Pia networking and `nn::ndve` movie upscaling. Modules `main`, `subsdk1` (`NintendoSDK_movie`) and `sdk`; `subsdk0` (`NintendoSDK_movie`) is not loaded because the host supplies everything `main` imports from it. The NUP also carries the Booster Course Pass licence add-on `0100152000023001` (4 KB, index 1), unlocking all DLC characters and cups. The Switch 1 build uses the [original Switch profile](../0100152000022000/README.md).

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk1 sdk` | Load order for `main`, `subsdk1` (`NintendoSDK_movie`) and `sdk`; `subsdk0` is unnecessary. |
| `mem_reserve 0x270000000`, `app_pool 0x240000000`, `sys_resource 0x0` | Switch 2's 9 GB application pool with 0 MB system resource (no virtual address memory); `main` requests an 8.82 GB heap in the 9.00 GB heap region. |
| `shader_groups` (`/MapObj/`, `/Course/`, `/Kart/`, `/UI/`, …) | Splits the 76,193 RomFS and `main` shaders by directory. |

The game selects present interval 1 itself (`3840x2160` swap chain, 3 textures, upper-left window origin) and uses the default depth mode.

## Files and shaders

- RomFS holds 7,804 files (11.56 GB): Yaz0-compressed SARC (`.szs`), `.bfsha`, `.bfres`, `.bntx`, `.ptcl`, two `BAHS` `.sharcb` archives and `UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat`.
- `shader_split.py` extracts **76,193 shaders** (35,088 vertex, 41,042 pixel, 62 compute, 1 geometry; 40,178 variation pairs). All 76,193 shaders translated and compiled on macOS with 0 failures and 0 undecoded bindings.
- The offline pipeline prebuild compiled all 43,502 pairs (0 failed) and all 68 rows of `pso_manifest.tsv.gz` (0 failed).
- `UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat` carries two NDSR packs (`+0x08` length `0x3e000`, 7 compute shaders; `+0x0c` length `0x109000`, 2 compute shaders including `108bc79f84256674`) followed by `0xef750` bytes of `roulibr` networks (26 compute shaders). Before `ndve_shaders` read both NDSR packs, the 1P menu movie preview box drew black and logged `[RED] shader 108bc79f84256674 is not in the shader map`.

## Miis

- At boot `main+0xcdbe40` mounts system data `0400000000000802` (the Switch 2's NX-format MiiModel archive, as opposed to `0400000000000849` used by Switch Sports Resort) as `MiiResource:`. Before the host stand-in accepted `0400000000000802`, the mount failed and `nn::mii::CharModel::Initialize` crashed in `nvnMemoryPoolMap` on a null pool (`main+0xcd9b58`).
- With the stand-in, Select a Mii lists the six default Miis with bodies and favourite colours; heads draw nothing unless the player supplies their console's `0400000000000802` archive under `DM_SYSTEM_DIR` ([A console's own Mii database and system data](../../../docs/reference/services.md#a-consoles-own-mii-database-and-system-data)).

## Testing and performance

Tested on an Apple M4 Pro (macOS 27.2.1, Xcode 27.2) with the Mac development build (`DM_WINDOW=1 DM_AUDIO=1`, native `3840x2160` game output in a `2560x1440` drawable, 2026-12-11):

- **Boot, menus, save and movie previews:** booted cleanly from a fresh save to the title screen (`Ver. 4.0.1`), completed Select a Mii, saved and reloaded past Select a Mii on a second boot, navigated Main Menu, 1P menu (verified live NDVE-upscaled movie preview playback after the `ndve_shaders` fix), character select (all Booster Course Pass DLC characters unlocked), kart select and cup select.
- **Race gameplay (50cc Grand Prix, Mushroom Cup — Mario Kart Stadium):** rendered cleanly at native `3840x2160` with Smart Steering driving down the track, 0 audio underruns across 96,000 callbacks, and a flat memory footprint (`3,710–3,740 MiB` in menus, `4,423–4,507 MiB` and `1.77–1.82 GB` GPU allocated in race).
- **Frame rate:**
  - Title / menus (without movie): **60.0 fps** (`frame time p50 16.67 ms / p95 16.79 ms`, `GPU p50 6.43–7.70 ms`).
  - 1P menu with live NDVE movie preview (16 compute dispatches/frame): **60.0 fps** (`frame time p50 16.67 ms / p95 16.85–16.91 ms`, `on-screen 300/300` at hold, `GPU p50 9.81–10.12 ms`).
  - Mario Kart Stadium race: **59.8–60.0 fps** (`frame time p50 16.67 ms / p95 16.74–16.80 ms`, `on-screen p99 16.67 ms`, `GPU p50 6.52–6.88 ms / p95 6.97–10.04 ms`).
- **Remaining validation:** final Mac app bundle, iOS IPA build, multi-course / Booster Course races, multiplayer, and console MiiModel files were not tested (final Mac app and iOS IPA builds were skipped).

## Found on this game

- [The Switch 2's Mii model archive](../../../docs/reference/services.md#the-switch-2s-mii-model-archive): `main+0xcdbe40` mounts system data `0400000000000802` as `MiiResource:`.
- [`nn::ndve`'s movie enhancement file](../../../docs/reference/shaders.md#nnndves-movie-enhancement-file): `UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat` holds two consecutive NDSR packs (`+0x08` and `+0x0c`) ahead of the `roulibr` networks (`+0x10`).

## Open

- Mii heads draw nothing unless the player supplies their console's MiiModel archive (`0400000000000802`) under `DM_SYSTEM_DIR` ([A console's own Mii database and system data](../../../docs/reference/services.md#a-consoles-own-mii-database-and-system-data)); not run with one.
