# GOD EATER™ 3 (`01001C700873E000`)

Shift / Pia engine, Nintendo SDK 6_4_2, NVN. Update v327680 (SwitchBounty), display version 2.1.0.
Brought up Dec 2026 on the M5 Max (Cartouche Builder; the iPad guest runs the shipped IPA).

## Bring-up record

Tested build: v327680 (SwitchBounty update), display 2.1.0. Devices: Mac (Apple M5 Max, macOS 27) full
playtest — title, menus, load, cutscenes with dialogue and gameplay all render; iPad Pro 13-inch (M5) guest
installs from the Cartouche library. Shipped IPA: 13.4 GB (14,403,452,971 bytes), 5181 shaders.

## Shader archaeology (Dec 19)

The ~88 shader keys the game bound at run time that the shader map lacked are per-material patches of the
Pia **KPKy** BNSH banks inside the `.pk` packs (archive00: 1188 KPKy entries / 2352 records; archive01: 1112;
archive_patch06: 296). The game rewrites a GUID into the control section at +0x7d0..+0x7e7 per material;
`shader_key_skip 0x7d0+0x18` in game.tsv makes the patched keys hash to their bank copies', and
`kpky_shaders` in dm/gfx/tools/shader_split.py reads the banks (a `.pk` = a sequence of zlib streams).

Known gap: five variants also patch +0x718 (a flag inside the skip form's forbidden +0x700..+0x75f zone);
they resolve against bank copies carrying the same flag. If a future scene misses shaders, check that first.
