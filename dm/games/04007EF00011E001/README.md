# The Legend of Zelda: Breath of the Wild – Nintendo Switch 2 Edition (`04007EF00011E001`)

Version 1.9.0, SDK 20.5.22 (an `sdk` built for the Switch 2). Nintendo EPD's engine (sead / agl / gsys / ksys, NintendoWare, Havok) on NVN2. Modules `main`, `subsdk0` (the movie library) and `sdk`, plus one NRO that `main` loads at boot. This is the Switch 2 program (index 1) of application `01007EF00011E000`, whose Switch 1 program (index 0) is [Breath of the Wild](../01007EF00011E000/README.md). On the console the Switch 2 program's own RomFS holds two files. Its code mounts the Switch 1 program's RomFS by program index as `conorig:` and the upgrade add-on `01007EF00011F003` as `aocup:`, which holds the Switch 2 models, textures and shaders and the NRO. This program has its own profile because its modules, memory layout and NVN2 shaders differ from the Switch 1 program's.

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk0 sdk` | Every module `main` imports from. `subsdk0` is the movie library. |
| The NRO | `.nrr/AllDll.Nin_Ounce_NVN2.nrr` in the program's own RomFS registers one NRO (7,286,784 bytes, SHA-256 `b31cf200…e0a0`). The upgrade add-on ships it as `.nro/libPorterDll.Nin_Ounce_NVN2.snro`, compressed with Yaz0. The NSP script collects it from the add-on and rewrites it ([An NRO shipped in an add-on](../../../docs/reference/packing.md#an-nro-shipped-in-an-add-on-is-not-collected-and-its-capture-boot-runs-without-the-add-on)). |
| `program_files .nrr/AllDll.Nin_Ounce_NVN2.nrr System/RegionLangMask.txt` | The program's own RomFS on the console. A NUP that merged the Switch 1 program into this program but not the upgrade add-on is split back into the console's layout ([Files](#files)). |
| `romfs_marker .nrr/AllDll.Nin_Ounce_NVN2.nrr` | A file of the program's own RomFS, in both the split and the console's layout. |
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000` | The provisional profile's guess, kept: `main` sets a heap of at most the pool less 64 MB, a 9,216 MB heap region. The NPDM declares no system resource, so the game sets its heap without virtual address memory. The log's `the heap and stacks reach past 2^39` line comes from the Mac host's 128 GB alias region, the floor for every Switch 2 game (`dm.h` `dm_alias_size_for`), not from these keys. |
| `app_pool 0x240000000`, `sys_resource 0x0` | The Switch 2's 9 GB application pool, and the NPDM's system resource (none). |
| `pad_layout full` | The iPhone's 3D gamepad layout (right stick for the camera), as on Switch 1. |

## Files

At start `main` mounts its own RomFS as `content:` and asks for `content:/System/Version.txt` (`main+0x71d8`, `nn::fs::GetEntryType`). Only when the file is missing (`0x202`, path not found) does it mount the Switch 1 program's RomFS (`nn::fs::MountRom("conorig", 0, ...)`) and the upgrade add-on, and look up each file in the add-on first. On the console the file is in the Switch 1 program's RomFS, not in the Switch 2 program's.

The NUP at hand (25.07 GB) holds two packages: this program, whose RomFS is the Switch 1 program's 1.9.0 tree (41,062 files, every path and size the same as the Switch 1 base game with update 1.9.0) plus `.nrr/AllDll.Nin_Ounce_NVN2.nrr`, and the upgrade add-on (4,813 files, 9.9 GB). Its packer merged the Switch 1 program into this one but kept the add-on apart. Packed as it is, the game finds `System/Version.txt`, mounts neither, and stops on the first file of the add-on it needs: `CRASH sig=11 addr=0 pc=main+0x141117c`, a null resource handle for `Model/TexH.byml` (the add-on's `Model/TexH.sbyml`). Since `program_files`, the NSP script splits such a NUP ([A Switch 2 Edition merged with program 0 but not with its upgrade add-on](../../../docs/reference/packing.md#a-switch-2-edition-merged-with-program-0-but-not-with-its-upgrade-add-on-stops-on-its-first-switch-2-file)). The two files become the program's `RomFS.img`, and the merged RomFS becomes `romfs_programs/0.img`. The game then mounts `conorig:` and `aocup:` as on the console.

A later dump from the same console (26.37 GB) has the same layout. It is the 25.07 GB NUP, every file of both packages the same by SHA-256, plus the Switch 1 DLC `01007EF00011F001` (7,094 files) and `01007EF00011F002` (1 file) as packages of their own. The merged layout is how this packer dumps the title, with or without DLC, and the split handles it the same way.

Which two files the program owns is not in the NUP. They were found by comparing its RomFS with the Switch 1 base game and update 1.9.0: the one extra file is the NRR. The packer's earlier output of the same title held program 1 alone, with a two-file RomFS. `System/RegionLangMask.txt` is the first file the game reads from `content:`, and it is in the Switch 1 program and the add-on too, with the same size in both programs.

A NUP of the console's layout, with the Switch 1 program as a package of its own, needs no split and gets none. Neither does one whose packer merged the add-on too, as for [Tears of the Kingdom – Switch 2 Edition](../0400F2C0115B6001/README.md), whose code decides on `System/AddressTable` instead.

## Shaders

The game's shaders are the add-on's `Nin_Ounce_NVN2` ones. The Switch 1 program's shaders are for the Switch 1 GPU, and this program never loads them. Built from the merged RomFS before the split, the split found 41,633 shaders, all translated (chain `d593a9e54a01`), the Switch 1 program's included. From the console's layout it found 22,078 (12,804 pixel, 9,122 vertex, 152 compute; sources: effect 10,660, pack 8,901, event 2,142, terrain 264, system 74, main 37), as the split reads the program's own RomFS and the add-on.

## Mac run

Build with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac` (or `mac-app`). The script collects the NRO from the add-on, splits a merged NUP as above and prints the launch command at the end.

## Testing

- 2026-12-07, Apple M3 Max, macOS 27.2.1, provisional profile, the NUP rearranged by hand into the console's layout (the Switch 1 program as a package of its own, with the Switch 1 update's code) with the upgrade add-on and the Switch 1 DLC `01007EF00011F001` and `01007EF00011F002`. Played through the opening to the title card and on for about 16 minutes (60,000 frames). The DLC showed in the game's menu. The game mounted `conorig:`, `aocup:` and `aoc:` and reported add-on contents 1, 2 and 3. It ran at about 60 fps with no `[RED]` line and no visual error seen. Some stutter, likely pipelines compiled on first use.
- 2026-12-08, same Mac, the NUP as supplied (merged, add-on only), before the split: crashes at launch at `main+0x141117c` (above).
- 2026-12-08, same Mac, the NUP as supplied, built with this profile (main `cb2785a22` plus this change, chain `d593a9e54a01`). The build split the RomFS: a 4,388-byte `RomFS.img` with the two `program_files` and a 15.1 GB `romfs_programs/0.img`. The split found 22,078 shaders and all translated. The game mounted `conorig:` and `aocup:`, reported add-on content 3 only (the NUP has no other DLC), and played in the open world: a tree cut down and a look around. In the first 3,000 frames it ran at 55 to 60 fps in each 300-frame window, with no `[RED]` line. Some stutter came from pipelines compiled on first use, as the profile has no prewarm list yet.
- 2026-12-08, same Mac, the later dump with DLC (merged, upgrade add-on and Switch 1 DLC), built with this profile. The build split the RomFS as above; the shaders were reused, since the program and the add-on are unchanged. The game mounted `conorig:`, `aocup:` and `aoc:`, reported add-on contents 1, 2 and 3, and the DLC showed in the game's menu. It ran at 60 fps over the first 600 frames, with no `[RED]` line.
- The iPhone and iPad are untested.

## Open

- A prewarm list (`pso_manifest.tsv.gz`) for the stutter on first use.
- Whether `System/RegionLangMask.txt` in the program's own RomFS on the console has the same bytes as the Switch 1 program's (same size). The split takes the merged RomFS's copy.

## Found on this game

- [An NRO shipped in an add-on is not collected, and its capture boot runs without the add-on](../../../docs/reference/packing.md#an-nro-shipped-in-an-add-on-is-not-collected-and-its-capture-boot-runs-without-the-add-on): the NRO is `.nro/libPorterDll.Nin_Ounce_NVN2.snro` in the upgrade add-on, compressed with Yaz0.
- [A Switch 2 Edition merged with program 0 but not with its upgrade add-on stops on its first Switch 2 file](../../../docs/reference/packing.md#a-switch-2-edition-merged-with-program-0-but-not-with-its-upgrade-add-on-stops-on-its-first-switch-2-file): both NUPs at hand, with and without DLC.
