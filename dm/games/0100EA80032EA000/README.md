# New Super Mario Bros. U Deluxe (`0100EA80032EA000`)

Update 1.0.2 (`v131072`), SDK 4.4.0. **32-bit ARM (AArch32)** title (`main.npdm` 64-bit flag clear) translated ahead-of-time to native AArch64 (`dm/tools/arm32_xlate.c` + `dm/host/arm32_entry.S` + `dm/host/hle_arm32.c`). Nintendo EPD engine (`RedPro-S.nss`, `sead` + `agl` + NintendoWare `G3d` / `Ui2d` / `Vfx` / `Font` / `Atk`) rendering with **NVN** (API 53.313, 1920x1080 swapchain, upper-left origin, present interval 1 = 60 fps native). Audio runs through NintendoWare `nn::atk` over the host `audren:u` service (`dm/host/hle_audren_sv.c`, REV4, 48 kHz, 96 voices). Modules: `main`, `sdk`.

On the Mac (Apple M4 Pro, headless Mac host `dmhost` with Metal shaders and shared fonts): boots cleanly in American English (with `DM_LANG` unset) to the 1080p animated title screen, plays through the attract demo and the full Peach's Castle / Koopalings opening cutscene to the Acorn Plains 3D World Map, enters Stage 1-1 (`Acorn Plains Way`), accepts stick and button controls, runs live side-scrolling gameplay with HUD, enemies, and clean return to the World Map after losing a life, commits saves atomically, and produces active `audren:u` audio (0 underruns across 32,000 callbacks), zero crashes, zero unmapped shaders, and zero ARM32 fallback instructions. Measured **60.0 fps** native (58.7–59.8 fps across scenes: title screen 59.8 fps, frame time p50 16.67 ms / p95 16.96 ms, GPU p50 5.15 ms; Acorn Plains World Map 59.5 fps, steady 300-frame window 60.0 fps with p50 16.67 ms / p95 16.71 ms / max 16.90 ms, GPU p50 4.21–4.75 ms; Stage 1-1 live gameplay 58.7 fps with p50 16.67 ms / p95 16.94 ms, GPU p50 4.72 ms / p95 7.00 ms, NVN submit+present p50 0.72 ms; 2,126–2,156 MiB resident, 994–1,010 MB GPU allocated).

Remaining validation: extended multi-world gameplay (New Super Luigi U, Toadette/Nabbit, Challenge/Boost Rush modes, multiplayer), and final Mac `.app` / iOS `.ipa` packaging (skipped for this milestone).

## What it needs

| Setting | Where | Why |
|---|---|---|
| `arch 32` | [`game.tsv`](game.tsv) | 32-bit ARM (AArch32) binaries translated AOT via `dm/tools/arm32_xlate.c` into `.bin`, `.tr.bin`, `.tr.idx` and `.fixups.tsv` |
| `modules main sdk` | [`game.tsv`](game.tsv) | load order as on Horizon (no `subsdk*` modules) |
| `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | 32-bit address space fitting inside the 3.218 GiB `ARM32_HEAP_SIZE = 0xCE000000` heap |
| 4,799 NVN shaders | `shader_split.py` / `dmsh_build.py` | 4,759 RomFS shaders (`.szs` / `.sarc`, `Shader/apkg.Nin_NX_NVN.release.szs`, `Shader/RedProS_Proc.Nin_NX_NVN.release.szs`, `System/PrimitiveRenderer/primitive_drawer_nvn_shader.bin`) + 40 `main` shaders (`4,799 / 4,799` translated and compiled cleanly to Metal; `4,381 / 4,381` shader pairs + `377 / 377` prewarm lines prebuilt) |

## Found on this game

- **ELF32 dynamic symbol table parsing (`dm/tools/nso_syms.py`):** `dynsyms()` and `defined()` assumed 64-bit `Elf64_Dyn`/`Elf64_Sym` tables and raised `KeyError: 6` on 32-bit `main` during `build_sources`; added ELF32 fallback (`<iI` dynamic entries, `<IIIBBH` 16-byte symbols).
- **ARM32 bridge per-parameter `size_t` / `uint64_t` typing (`dm/tools/gen_arm32_bridges.py`):** `arm32_mangled_variants()` previously downgraded every `uint64_t` parameter in a function to 32-bit `'i'` when generating `'j'` (`size_t`) variants, breaking `nn::fs::MountSystemData` (`i:PiPi` instead of `i:PlPi`) and `nn::fs::QueryMountSystemDataCacheSize` (`i:Zi` instead of `i:Zl`). Because `SystemDataId` was read from `r1` instead of `r2:r3`, the host MiiModel stand-in (`0100000000000802`) failed to mount and `nn::mii` later called `nvnMemoryPoolMap(NULL)` on attract-demo entry. Fixed by parsing the mangled parameter list so only parameters whose mangled type is `m` / `Pm` narrow to `'i'` / `'Z'`.
- **ARM32 AAPCS32 8-byte composite `sret` return (`dm/host/hle_arm32.c`, `dm/tools/gen_arm32_bridges.py`):** On ARM32, 8-byte composite structs (`nn::settings::LanguageCode`, `nn::TimeSpan`, `nn::time::PosixTime`, `CalendarTime`, `time_point`) are returned in memory through a hidden pointer in `r0` rather than `r0:r1` (verified in `sdk` disassembly). Returning `"l:"` left `GetDesiredLanguage()`'s output buffer blank so menus defaulted to Japanese instead of American English. Added return descriptor `'R'` in `arm32_marshal()` and marked the 8-byte struct-return hooks in `SRET_U64_FUNCS`.
- **ARM32 NEON `VREV64/32/16` and `VTRN/VUZP/VZIP` field swap (`dm/tools/arm32_xlate.c`):** `a19_18` (`size`) and `b17_16` (`op1`) were swapped in the 2-register miscellaneous decoder, causing `vrev64.32 q9, q9` (`0xf3f82062` at `main+0x89cba8`, hit on World Map entry) to abort in `arm32_fallback_insn` and misdecoding non-32-bit `VTRN`/`VUZP`/`VZIP`.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.0.2 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in Acorn Plains 1. Longer play remains untested.
