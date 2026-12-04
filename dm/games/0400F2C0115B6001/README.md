# The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition (`0400F2C0115B6001`)

Version 1.4.3, SDK 20.5.22 (an `sdk` built for the Switch 2). Nintendo EPD's engine (sead / agl / gsys, NintendoWare Ui2d / Vfx2, Havok) on NVN2. Modules `main`, `subsdk0` (the movie library) and `sdk`, plus one NRO that `main` loads at boot. The NUP supplies 1.4.3 as its base package and add-on `aoc/1.img`. The add-on's 15,654 files are byte-identical (SHA-256) to the base RomFS copies, and the base RomFS ships both the `Nin_NX_NVN` and `Nin_Ounce_NVN2` archives. The game is the same as the [Switch 1 version](../0100F2C0115B6000/README.md), whose rendering and memory notes apply. This program has its own profile because its modules, memory layout and NVN2 shaders differ.

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk0 sdk` | Every module `main` imports from. `subsdk0` is the movie library. |
| The captured NRO | `AllDll.Nin_Ounce_NVN2.nrr` registers an NRO (7,274,496 bytes, SHA-256 `db9b23be…a49c`) that no file holds: the game decodes it at run time. The NSP script captures it in the Mac host and rewrites it. It is required: with `nro_optional` the game aborts at boot (`ro::LoadModule: no rewritten NRO`, then `nn::diag abort: Result 0x216`). |
| `mem_reserve 0x338000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | `nninitStartup` asks for a 7.88 GB heap (`0x1f8a00000`). The guessed 5 GB block's 128 MB heap region could not hold it, so the heap check grew the block around the 4.38 GB alias region. In its first 15 s in `nnMain` the game's address regions reach alias +1.09 GB. |
| `app_pool 0x240000000`, `sys_resource 0x4800000` | The Switch 2's 9 GB application pool, and the NPDM's 72 MB system resource. |
| `tex_flush_upload on`, `tex_dirty_upload on` | As on [Switch 1](../0100F2C0115B6000/README.md#what-it-needs): the game streams textures written by the CPU and fills ASTC terrain arrays without a flush. Copied from that profile and not tested without them here. |
| `pad_layout full` | The iPhone's 3D gamepad layout (right stick for the camera), as on Switch 1. |

## Frame rate

The game sets present interval 1 itself, so it presents at 60 Hz with no frame-step patch. The Switch 1 version's [frame step](../0100F2C0115B6000/README.md#frame-rate) is not used. Whether its `MATCH_FRAME_STEP` locator would match this `main` was not checked. Measured frame rates are under [Testing](#testing).

## Files and shaders

- The shader split finds 56,834 shaders. The build translated 56,644 and lost none without a failure. The 190 that fail:
  - 185 contain Ampere opcode `0x310`, an FP64 conversion (`F2F.F64.F32` by its size fields), which the translator does not implement. All 37 shaders the game failed to load in play contain it, among them `Npc_Zelda_Torch`, `Demo910_Torch`, `DgnObj_IvyBurn`, `EftLoc_MiasmaAppearance` and six `material.Product.140` vertex shaders: torch and fire effects are missing. The same shaders also use opcodes `0x229`, `0x22b`, `0x228`, `0x629`, `0x62b`, `0xa28` and `0xa2b`, none registered; reading them as double-precision ALU operations is not yet confirmed against an sm_86 table.
  - 5 are roulibr compute shaders without `0x310`. The log gives "more deferred register writes pending at once than shadow registers" for 4 of them. None of the movie's 13 shaders is among them.
- The pre-rendered cutscenes are VP9 1920×1080 movies. Their 13 upscaling shaders are in `Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs`, which the split reads since [roulibr networks without the NDVE wrapper](../../../docs/reference/shaders.md#roulibr-networks-without-the-ndve-wrapper).
- Most RomFS files are zstd with dictionaries (`Pack/ZsDic.pack.zs`), as on Switch 1.

## Mac run

Build with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`. The script captures the NRO on the first build (a boot of a few seconds), then rewrites it with the other modules. The script prints the launch command at the end. The game autosaves often: choose Continue rather than replaying the prologue.

## Testing

- 2026-12-03, Apple M3 Max, macOS 27.2.1, provisional profile with the keys above. Played through the prologue. The opening pre-rendered cutscene plays (before the split fix it was black). In the cutscene run the game presented at 60 Hz (300-frame samples at p99 16.67 to 50 ms) with peak memory 5,960 MiB. Fire and torch effects were missing (the FP64 shaders above). That run printed 40 `[RED]` lines: 39 for shaders that failed to translate, and one `program has no vertex shader`.
- The iPhone and iPad are untested. The 12.9 GB reservation (`mem_reserve`) needs an entitlement that raises iOS's address-space limit, as [Kirby and the Forgotten Land's Switch 2 Edition](../04004D300C5AE001/README.md) describes.

## Open

- FP64 Ampere instructions (`0x310` and the double ALU opcodes above): the missing fire, torch and miasma effects.
- The 5 roulibr compute shaders that fail, and whether any movie or resolution uses them.
- Sword-hit and enemy sounds may be missing. The log shows no `[RED]`, no unimplemented call and no underrun. Not compared with the Switch 1 version.
- Whether the scene before the opening cutscene is too dark because of the missing effect shaders. Not checked.

## Found on this game

- [The NRO capture booted before the heap check](../../../docs/reference/memory.md#the-nro-capture-booted-before-the-heap-check): the NSP script now runs a provisional profile's heap check before the NRO capture boot.
- [roulibr networks without the NDVE wrapper](../../../docs/reference/shaders.md#roulibr-networks-without-the-ndve-wrapper): the movie shaders in the Rouleau archive.
