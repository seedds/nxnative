# ARMS (`01009B500007C000`)

Base title ID `01009B500007C000`, update 5.5.1 (`v1245184`), Nintendo SDK 4.4.3, Nintendo EPD's sead / agl / gsys engine (with NintendoWare G3d / Ui2d / Vfx / Atk and Pia networking), and NVN 53.313. The application loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` through the standard rewriter with no game-specific code patches. [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1) in the Mac development host (`DM_WINDOW=1 DM_AUDIO=1`, 1920×1080, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the Joy-Con grip notice, splash screen, and title screen (`Ver. 5.5.1`), into Fighter Select (Spring Man), and into the Spring Stadium 3D tutorial arena (Spring Man vs. Master Mummy) with responsive input and stereo audio (48 kHz, 240 samples/frame, SDK 4 `DeviceSink` command `0xf` auto-detected, 0 underruns across 2,000 device callbacks).
- **Frame rate (Spring Stadium, 901 frames, frames 2400–3300, excluding 3 `DM_NVN_SHOT` PNG writes):** 59.91 fps mean on-screen (`presented_ms` mean 16.69 ms, p50 16.67 ms, p95 16.67 ms, p99 25.00 ms); `frame_ms` p50 16.67 ms, p95 16.72 ms; GPU time mean 2.75 ms, p50 3.12 ms, p95 3.28 ms, max 4.63 ms (~458 draws and 29 render passes per frame); NVN submit CPU time p50 0.68 ms.
- **Memory:** `[mem] heap 3.14 GB (heap region 3.25 GB)`; resident footprint stays flat at ~3,022–3,025 MiB (700 MB GPU allocated) in Spring Stadium.

Open / not yet tested: full matches beyond the opening tutorial arena, Grand Prix / Party Match / split-screen, motion controls, ending movie playback, final Mac `.app` packaging, and iOS runtime.

## Profile and controls

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`), so virtual address memory is disabled; startup allocates a 3.14 GB heap within the 3.25 GB heap region.
- The game runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- Languages in the package: `en-US`, `ja`, `fr`, `de`, `es-419`, `es`, `it`, `nl`, `fr-CA`, `ru`, `ko`, `zh-Hant`, `zh-Hans`.
- On first launch, press `L+R` on the title screen, `A` to confirm a fighter, and `L+R` on the Spring Stadium prompt to enter the tutorial arena.

## Files and shaders

- Merged 5.5.1 RomFS: 3,449 files (~2.93 GB), mostly Yaz0-compressed SARC archives (`.szs`), `.bfstm` / `.bars` audio, `.byml` / `.bprm` parameters, and `Movie/Ending.mp4`.
- Shader split: 8,881 shaders (3,339 vertex, 5,538 pixel, 4 compute; 5,285 variation pairs) across `shader` (3,389), `effect` (2,811), `system` (2,625), `main` (37), and `layout` (19). All 8,881 translate and compile for the Mac with 0 failures.
- The committed `pso_manifest.tsv.gz` (3,850 lines from 5.4.1 inbox captures; 3,586 match 5.5.1) covered every pipeline used through boot, Fighter Select, and Spring Stadium (0 new entries in `pso_user.tsv`).

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.
