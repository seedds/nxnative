# The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition (`0400F2C0115B6001`)

Version 1.4.3, SDK 20.5.22 (an `sdk` built for the Switch 2). Nintendo EPD's engine (sead / agl / gsys, NintendoWare Ui2d / Vfx2, Havok) on NVN2. Modules `main`, `subsdk0` (the movie library) and `sdk`, plus one NRO that `main` loads at boot. The NUP supplies 1.4.3 as its base package and add-on `aoc/1.img`. The add-on's 15,654 files are byte-identical (SHA-256) to the base RomFS copies, and the base RomFS ships both the `Nin_NX_NVN` and `Nin_Ounce_NVN2` archives. The game is the same as the [Switch 1 version](../0100F2C0115B6000/README.md), whose rendering and memory notes apply. This program has its own profile because its modules, memory layout and NVN2 shaders differ.

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk0 sdk` | Every module `main` imports from. `subsdk0` is the movie library. |
| The NRO | `AllDll.Nin_Ounce_NVN2.nrr` registers an NRO (7,274,496 bytes, SHA-256 `db9b23be…a49c`) that `main` loads at boot. It is `.nro/libPorterDll.Nin_Ounce_NVN2.nro.zs`, compressed with the `zs.zsdic` dictionary of `Pack/ZsDic.pack.zs`: the NSP script collects it (`nro_collect.py` reads that dictionary) and rewrites it. Before that it captured it with a boot. It is required: with `nro_optional` the game aborts at boot (`ro::LoadModule: no rewritten NRO`, then `nn::diag abort: Result 0x216`). |
| `mem_reserve 0x338000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | `nninitStartup` asks for a 7.88 GB heap (`0x1f8a00000`). The guessed 5 GB block's 128 MB heap region could not hold it, so the heap check grew the block around the 4.38 GB alias region. In its first 15 s in `nnMain` the game's address regions reach alias +1.09 GB. |
| `app_pool 0x240000000`, `sys_resource 0x4800000` | The Switch 2's 9 GB application pool, and the NPDM's 72 MB system resource. |
| `tex_flush_upload on`, `tex_dirty_upload on` | As on [Switch 1](../0100F2C0115B6000/README.md#what-it-needs): the game streams textures written by the CPU and fills ASTC terrain arrays without a flush. Copied from that profile and not tested without them here. |
| `pad_layout full` | The iPhone's 3D gamepad layout (right stick for the camera), as on Switch 1. |

## Frame rate

The game sets present interval 1 itself, so it presents at 60 Hz with no frame-step patch. The Switch 1 version's [frame step](../0100F2C0115B6000/README.md#frame-rate) is not used. Whether its `MATCH_FRAME_STEP` locator would match this `main` was not checked. Measured frame rates are under [Testing](#testing). On an Apple M2 Pro the movie's 15 dispatches, as translated shaders, take about 60 ms of GPU a frame and the cutscene plays at about 16 pictures a second. Its movie network is `nn::ndve`'s second model, which the host runs ([The NDVE movie network by the host](../../../docs/reference/shaders.md#the-ndve-movie-network-by-the-host)): 23.7 ms of GPU a frame, the movie's 30 pictures a second.

## Files and shaders

- The shader split finds 56,834 shaders. With chain `3d18ff34249f` the build translated 56,644 and lost none without a failure. 190 failed:
  - Resolved: 185 effect shaders used double precision, which the translator lacked: F2F to and from F64 (`0x310`), and DADD, DMUL and DFMA in operand forms 1, 3 and 5 (`0x229`/`0x629`, `0x228`/`0xa28`, `0x22b`/`0x62b`/`0xa2b`). They read c1 constants as double pairs, and every instruction is RN, unguarded and without modifiers. All 37 shaders the game failed to load in play are among them, including `Npc_Zelda_Torch`, `Demo910_Torch`, `DgnObj_IvyBurn`, `EftLoc_MiasmaAppearance` and six `material.Product.140` vertex shaders, which were the missing torch, fire and miasma effects. Since [Ampere 64-bit float ALU](../../../docs/reference/shaders.md#ampere-64-bit-float-alu-f2f-0x110-dadd-dmul-dfma-dsetp-frnd-f2i--i2f) (#3696), they translate, lowered to FP32 as on Switch 1, and the effects render (2026-12-04, below).
  - Resolved: 5 roulibr compute shaders from `roulibr_nvn.dat`. 4 of them (`738a7ae40b71def4`, `ab432a6f2ceb2edb`, `32a8e9fb72b6396c`, `37263a996082ba77`) failed with "more deferred register writes pending at once than shadow registers" ([More deferred writes at once than shadow registers](../../../docs/reference/shaders.md#more-deferred-writes-at-once-than-shadow-registers)), and the fifth, `f5aa4f8bf92f407b`, on `I2F.F32.U64.RP` from a constant buffer pair (`c[1][0]`), because `AI2f64` took only a register pair (the 64-bit integer `I2F` source forms of [Ampere 64-bit float ALU](../../../docs/reference/shaders.md#ampere-64-bit-float-alu-f2f-0x110-dadd-dmul-dfma-dsetp-frnd-f2i--i2f)). All 74 of the archive's compute shaders translate since. None of the movie's 13 shaders is among them, and no game log has asked for them.
- The pre-rendered cutscenes are VP9 1920×1080 movies. Their 13 upscaling shaders are in `Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs`, which the split reads since [roulibr networks without the NDVE wrapper](../../../docs/reference/shaders.md#roulibr-networks-without-the-ndve-wrapper).
- Most RomFS files are zstd with dictionaries (`Pack/ZsDic.pack.zs`), as on Switch 1.

## Mac run

Build with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`. The script collects the NRO from the RomFS and rewrites it with the other modules (before `nro_collect.py` read `Pack/ZsDic.pack.zs`, it captured the NRO with a boot). The script prints the launch command at the end. The game autosaves often: choose Continue rather than replaying the prologue.

## Testing

- 2026-12-03, Apple M3 Max, macOS 27.2.1, provisional profile with the keys above. Played through the prologue. The opening pre-rendered cutscene plays (before the split fix it was black). In the cutscene run the game presented at 60 Hz (300-frame samples at p99 16.67 to 50 ms) with peak memory 5,960 MiB. Fire and torch effects were missing (the FP64 shaders above). That run printed 40 `[RED]` lines: 39 for shaders that failed to translate, and one `program has no vertex shader`.
- 2026-12-04, same Mac, built on main `0dfd81e44` with #3696 (chain `b30997c1d3d3`). Torches, fire and miasma render. A clean run from a new file played the prologue to the opening cutscene. The game kept 60 Hz throughout, at 300-frame samples: frame time p50 16.66 ms (at most 16.71), p95 17.42 ms (at most 26.47), interval p99 17.86 ms (20.31 at the 90th percentile, one sample at 51.95). Peak memory was 5,898 MiB in play and 6,379 MiB in the cutscene. The cutscene runs at 30 Hz, its movie's rate: the decoder kept real time (20.00 s of pictures in 20.00 s). The run printed no `[RED]` lines in about 36,000 frames. The sword-hit and enemy sounds, which seemed missing in the first run, play. Its input was recorded with `DM_REC` for the regress route.
- 2026-12-06, Apple M2 Pro (10 cores), macOS 27.2.1, the same route by script from a scratch save: the title, the first save and the whole of the prologue's cutscene, no `[RED]` line. A build of main `efdac60a0a3c`: 60 fps before the movie; in the movie GPU p50 59.7-60.8 ms a frame (19 windows of 300 frames) and each 20.00 s of pictures in 36.3-38.1 s, about 16 pictures a second. Main `7f791a84152a` with the movie network by the host: in the movie GPU p50 23.6-23.7 ms a frame in 15 of 22 windows (29.7-32.3 in three), frame time p50 33.3 ms, 0-4 frames dropped in each window but the last, and the ten blocks in 20.02 20.00 20.00 20.50 20.02 22.40 21.42 20.00 20.00 20.00 s: the movie's rate, its most detailed scenes a little long. Under `DM_NDVE_ENGINE=check` the game's dispatches and the host's run side by side, and a block takes 44-47 s.
- The iPhone and iPad are untested. The 12.9 GB reservation (`mem_reserve`) needs an entitlement that raises iOS's address-space limit, as [Kirby and the Forgotten Land's Switch 2 Edition](../04004D300C5AE001/README.md) describes.

## Open

- Whether any movie or resolution uses the 5 roulibr compute shaders that failed to translate until the two entries above; none of the movie's 13 shaders is among them, and no game log has asked for them.
- Whether the scene before the opening cutscene was too dark only because of the missing effect shaders. Not rechecked since they render.

## Ultrahand and Recall

A 1.4.3 Mac run on `ed7b0df` (prior to `f2722025e`'s Metal render-pass fix for `ScreenPicker`) crashed in `ExecutePlayerUltraHand` at `main+0x502dfc` reading address `0x4b` with object reference `0x3`. That crash log alone does not establish who wrote `0x3`, but disassembling Switch 2 Edition 1.4.3 `main` (`6fc84352…`) confirms all seven guest use-after-free bugs from [#2155](https://github.com/seedds/nxnative/issues/2155) and [#4232](https://github.com/seedds/nxnative/issues/4232) are present verbatim in this binary.

This profile opts into the shared seven-site `ScreenPicker` lifetime rule (`totk_screen_pick_finalization` in `dm/tools/engine_patches.py`, shared with the [Switch 1 edition](../0100F2C0115B6000/README.md#rendering)) without importing the Switch 1 frame-step rules. All seven sites match 1.4.3 (`SceneRenderer+0xc50` for `ScreenPickerMgr`) and rewrite cleanly. Patched Switch 2 gameplay and iOS remain untested; repeated Ultrahand and Recall selections across area transitions are still needed to confirm in play.

## Found on this game

- [A game started from the Mac GUI ends at its first Bluetooth request](../../../docs/reference/services.md#a-game-started-from-the-mac-gui-ends-at-its-first-bluetooth-request): with Switch 2 controllers on, started from the GUI on an M4 Max ([issue #3799](https://github.com/seedds/nxnative/issues/3799)).
- [Dictionary-compressed `.nro.zs` modules are missed by `nro_collect.py`](../../../docs/reference/packing.md#dictionary-compressed-nrozs-modules-are-missed-by-nro_collectpy): `.nro/libPorterDll.Nin_Ounce_NVN2.nro.zs` is compressed with `zs.zsdic` from `Pack/ZsDic.pack.zs`. `nro_collect.py` collects it in about two seconds, and the bytes are those of the NRO a capture boot writes (SHA-256 `db9b23be…a49c`), so this game no longer needs that boot.
- [The NRO capture booted before the heap check](../../../docs/reference/memory.md#the-nro-capture-booted-before-the-heap-check): the NSP script now runs a provisional profile's heap check before the NRO capture boot.
- [roulibr networks without the NDVE wrapper](../../../docs/reference/shaders.md#roulibr-networks-without-the-ndve-wrapper): the movie shaders in the Rouleau archive.
- [Ampere 64-bit float ALU](../../../docs/reference/shaders.md#ampere-64-bit-float-alu-f2f-0x110-dadd-dmul-dfma-dsetp-frnd-f2i--i2f) (#3696): the FP64 effect shaders.
- [More deferred writes at once than shadow registers](../../../docs/reference/shaders.md#more-deferred-writes-at-once-than-shadow-registers), and the 64-bit integer `I2F` source forms of [Ampere 64-bit float ALU](../../../docs/reference/shaders.md#ampere-64-bit-float-alu-f2f-0x110-dadd-dmul-dfma-dsetp-frnd-f2i--i2f): the 5 compute shaders of the movie upscaler's archive that failed to translate; all 74 translate.
- [Translated HMMA network shaders scatter wrong values](../../../docs/reference/shaders.md#translated-hmma-network-shaders-scatter-wrong-values): the second layer of the prologue's cutscene's upscaler, run offline on a captured frame, is wrong in 12 of 12 runs as translated and in 0 of 154 with both barriers ordering device memory.
- [The NDVE movie network by the host](../../../docs/reference/shaders.md#the-ndve-movie-network-by-the-host): the prologue's cutscene's movie network, the library's second model. On an M2 Pro 60 ms of GPU a frame as translated dispatches, 23.7 ms by the host ([Frame rate](#frame-rate)).
