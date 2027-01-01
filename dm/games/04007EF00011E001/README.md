# The Legend of Zelda: Breath of the Wild – Nintendo Switch 2 Edition (`04007EF00011E001`)

Version 1.9.0 (`v0`), SDK 20.5.22 (an `sdk` built for the Switch 2, `Ounce`). Nintendo EPD's engine (sead / agl / gsys / ksys, NintendoWare G3d / Ui2d / Vfx / Atk, Havok) on NVN2. Modules `main`, `subsdk0` (the movie library) and `sdk` (`subsdk0` and `sdk` are the same builds [Tears of the Kingdom – Nintendo Switch 2 Edition](../0400F2C0115B6001/README.md) runs), plus one NRO (`.nro/libPorterDll.Nin_Ounce_NVN2.snro`) that `main` loads at boot. The game is the Switch 2 Edition of [Breath of the Wild](../01007EF00011E000/README.md); it has its own profile because its modules, memory layout, upgrade add-on and NVN2 shaders differ.

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk0 sdk` | Every module `main` imports from; `subsdk0` is the movie library. |
| The NRO | `.nrr/AllDll.Nin_Ounce_NVN2.nrr` registers one NRO (7,286,784 bytes, SHA-256 `b31cf200…e0a0`). In the upgrade pack it is stored Yaz0-compressed as `.nro/libPorterDll.Nin_Ounce_NVN2.snro` inside add-on `aoc/3.img`. `nro_collect.py` searches extra DLC roots and decompresses `.snro` files, so the NRO is collected and rewritten without a capture boot. |
| `romfs_marker .nrr/AllDll.Nin_Ounce_NVN2.nrr` | Present in program 1's `.nrr`-only stub RomFS as well as in a merged Game Card RomFS. |
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | The NPDM declares 0 MB of system resource (`SetHeapSize`), and `nninitStartup` requests an 8.71 GB heap from the Switch 2's 9 GB application pool. |
| `pad_layout full` | The iPhone's 3D gamepad layout (right stick for the camera), as on Switch 1. |
| Switch 2 upgrade split (`stage_upgrade_split`) | The supplied NUP (`04007EF00011E000`) flattens Switch 1's 41,062 base files (including `System/Version.txt`) into program 1's `RomFS.img` while keeping the 9.9 GB Switch 2 Edition upgrade pack in `aoc/3.img` (`01007EF00011F003`). `main` checks `GetEntryType("content:/System/Version.txt") == ResultPathNotFound` (`main+0x71d8`) before mounting program 0 as `conorig:` and add-on 3 as `aocup:`. `build_ipa_from_nsp.py` stages `RomFS.img` as `romfs_programs/0.img` (APFS clone) and builds a `.nrr`-only `RomFS.upgrade_stub.img`, matching the native 2-program upgrade layout without touching `RomFS.img`. |

No game-specific executable cuts, no `patches.py`, and no `tex_flush_upload` / `tex_dirty_upload` (default host `tex_init_fill` handles the CPU-written sky table; 0 texture re-uploads in the test run).

## Frame rate

The game sets present interval 1 itself (`WindowInitialize` 3840×2160 swap chain, 3 textures, cropped to 2560×1440), presenting natively at 60 Hz with no frame-step patch. Measured frame rates are under [Testing](#testing).

## Files and shaders

- The supplied NUP (`26.37 GB`) holds program 1 (`04007EF00011E001`, 1.9.0) plus three add-ons: Expansion Pass DLC 1 (`01007EF00011F001`, 7,094 files), DLC 2 licence (`01007EF00011F002`, `System/AocVersion.txt`) and the Switch 2 Edition upgrade pack (`01007EF00011F003`, `aoc/3.img`, 4,813 files / 9.9 GB). The upgrade pack overrides all 866 `Effect/*.sesetlist`, both `Layout/*.sblarc` and all 144 non-language `Pack/*.pack` archives with `Nin_Ounce_NVN2` copies, and adds `Model/TexH.sbyml`, ~1,960 `.TexH.sbfres` HD texture packs, `.nro/libPorterDll.Nin_Ounce_NVN2.snro`, `System/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.ssarc` and 50 `Aoc/0010/` DLC upgrade files.
- With the `.nrr`-only stub RomFS, the shader split scans only program 1's `main` and the add-on images (skipping Switch 1's unused NVN1 shaders in `romfs_programs/0.img`) and finds 22,078 shaders (152 compute, 12,804 pixel, 9,122 vertex; sources: `effect` 10,660, `pack` 8,901, `event` 2,142, `terrain` 264, `system` 74, `main` 37; 12,509 variation pairs). All 22,078 compile for the Mac on chain `7f8f217af77c` with 0 failures and 0 regressions.
- `System/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.ssarc` supplies the 74 `roulibr` movie upscaling compute shaders (`system 74`).
- [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) holds 1,351 prewarm rows from 1.9.0 inbox captures; all 1,351 matched the split shader map (`shader keys not in the shader map 0`, 1,338 render + 13 compute pipelines prewarmed in 2.97 s).

## Mac run

Build with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`. The script stages `romfs_programs/0.img` and `RomFS.upgrade_stub.img` when given a flattened single-program upgrade NUP, collects and rewrites `.nro/libPorterDll.Nin_Ounce_NVN2.snro` from `aoc/3.img`, compiles all 22,078 Mac shaders, and prints the launch command.

## Testing

- 2026-12-11, Apple M6 (`Mac18,5`, 16 GB), macOS 27.2.1, Xcode 27.2, Mac development host (`dmhost`, headless via `DM_CTL`, chain `7f8f217af77c`). Clean fresh-save boot through the opening sequence ("Open your eyes...") and Link waking up in the Shrine of Resurrection into live playable control, plus forward movement verification (`LUp~1.0`).
- **Frame rate:** locked **60.0 fps** across both the opening and steady-state Shrine of Resurrection gameplay (five consecutive 300-frame gameplay windows at frames 8,700–9,900: **60.0 fps**, frame time p50 **16.66–16.68 ms**, p95 **18.31–18.49 ms**, p99 **18.60–18.73 ms**; GPU p50 **9.67–9.69 ms**, p95 **10.47 ms** at 2560×1440 into the 3840×2160 swap chain). Earlier Shrine cutscene windows (frames 3,300–6,600) also held **60.0–60.1 fps** (GPU p50 **6.56–7.38 ms**). Two brief asset-streaming transition windows (frames 7,500 and 8,400) averaged 52.3 and 57.5 fps due to one-off texture upload/submission spikes (209 ms and 228 ms max).
- **Memory & stability:** flat at ~5,950–5,982 MiB resident (~2,166–2,179 MiB GPU allocated) across frames 7,500–8,400. **0 `[RED]` lines** across 9,900+ frames. Visual inspection of screenshots confirmed crisp lighting, volumetric mist, Sheikah Slate glow, constellations, HD textures and HUD prompts.
- **2026-12-24, Hero's Path (resolved).** Apple M5, macOS 26.6.2, headless Mac host, chain `db333cfca3b9`. On copies of the same Owlan Bridge save, `a8980282b` skipped the trail at the two closest zooms (8,044 and 780 indices). With quad strips enabled the trail appeared at all four zooms, grew during playback and showed no spurious connection after fast travel to the Shrine of Resurrection. The host in a freshly packed Mac `.app` also drew the trail at both close zooms.
- **Not yet tested:** iOS `.ipa` bundle packing, pre-rendered WebM movies, audio playback, saving/reloading, Expansion Pass DLC areas, and iPhone/iPad (the 9.75 GB `mem_reserve` will need the Increased Memory Limit entitlement on iOS).

## Found on this game

- [Same-pass feedback read from the tile](../../../docs/reference/rendering.md#same-pass-feedback-read-from-the-tile) and [A guard band cull in every vertex shader (0x80d)](../../../docs/reference/shaders.md#a-guard-band-cull-in-every-vertex-shader-0x80d) — 2,614 vertex shaders carried an unreachable `if (false)` exit from `0x80d` (`AGuardCull`), blocking 838 `screen_varyings` and 36 `far_plane` shaders; pruning constant-condition branches in `Optimizer.FoldConstantBranches` restores tile reads (alternated A/B outdoor camera pan on Apple M4 Pro, macOS 27.3.1, frames 2,401–4,500, baseline `31ea80c62078` vs candidate: snapshots 29.6–30.2 → 1.4/frame, tile reads 0 → 331/frame, attachment traffic 1,521–1,550 / 1,238–1,268 → 927–938 / 858–868 MB/frame, GPU p95 16.53–16.84 → 13.17–13.18 ms, frame time p95 19.90–20.29 → 16.83–16.84 ms, fps 58.6 → 60.0, long-frame hitches 62–67 → 1–4; PR #4427 also reported snapshots 43 → 2/frame and hitches 45 → 3 on M5).
- [NVN quad strips](../../../docs/reference/rendering.md#nvn-quad-strips) — Hero's Path (`map_visit_mark`) uses line strips at map zoom levels 0 and 1 and indexed quad strips at 2 and 3. Open the map with Minus, press X and zoom in to check the trail.
- [Yaz0-compressed NROs and NROs in add-on content](../../../docs/reference/packing.md#yaz0-compressed-nros-and-nros-in-add-on-content): `.nro/libPorterDll.Nin_Ounce_NVN2.snro` lives in `aoc/3.img` and is Yaz0-compressed.
- [Flattened Switch 2 Edition upgrade pack NUPs](../../../docs/reference/packing.md#flattened-switch-2-edition-upgrade-pack-nups): the supplied NUP merges program 0's `System/Version.txt` into program 1 while leaving the upgrade pack in `aoc/3.img`, causing `main+0x71d8` to skip mounting `conorig:` and `aocup:` and crash on `Model/TexH.byml` at `main+0x141117c`.
