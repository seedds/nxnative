# ASTLIBRA Revision GAIDEN (`010052A01E9C0000`)

Base title ID `010052A01E9C0000`, update 1.0.6 (`v262144`), Nintendo SDK 16.2.0, DxLib (`DxGraphicsNSW`), and NVN (with GLSLC in `subsdk0`). The application loads `main`, `subsdk0` (GLSLC), and `sdk` through the standard rewriter with no game-specific code patches; `sdk` and `subsdk0` are the exact same builds shipped by [ASTLIBRA Revision](../0100F8D01A06E000/README.md). [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1, Metal 32023.928) in the Mac development host (1920×1080, lower-left GL window origin, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the WhisperGames intro movie (`WG_logoTrim.mp4`), the moonlit Scale of Destiny opening, difficulty selection, opening story text, the Rispadar town pan, and into live playable gameplay as the Baker's Daughter (town movement, parallax backgrounds, HUD, green slime combat with hit particles and floating damage numbers) with stereo audio (48 kHz, 240 samples/frame, SDK 16 `AudioRenderSystem` update lock at `+0x1f0`; `DM_AUDIO_DUMP` confirmed 57.15 s stereo PCM, peak 20,597, RMS 1,364.9, 64.5% non-zero, 0 underruns across all 12,000 callbacks in the clean run).
- **Frame rate (clean 62 s windowed run without screenshot overhead, 3,600 frames):**
  - Intro movie, title screen, and difficulty select (frames 301–1200): **57.5–59.8 fps** (234 ms transition load on entering New Game); `frame time` p50 16.67 ms, p95 16.73–16.82 ms; NVN submit+present p50 0.11–0.28 ms; GPU p50 0.38–0.63 ms.
  - Opening story, Rispadar town cutscene, and live gameplay (frames 1201–3600, 2,400 frames): **60.0 fps**; live gameplay window (frames 2101–3600, 1,500 frames): **60.0 fps**, `frame time` p50 16.67 ms, p95 16.71–16.72 ms (max 16.77–22.21 ms); NVN submit+present p50 0.52–0.59 ms; GPU p50 0.57–0.67 ms (attachment load 8 MB / store 8 MB per frame, 0 load-all store-all passes); CPU 18–20% (4–9% on performance cores, CPU energy 0.03–0.05 W / 0.6–0.8 mJ per frame, wakeups 385–510/s).
- **Memory:** `[mem] heap 3.14 GB (heap region 3.25 GB)`; resident 3,126–3,194 MB (1,370–1,457 MB GPU allocated), stable with zero memory growth.

Open / not yet tested: progression past the opening Rispadar town encounter into dungeons, standalone base version `v0`, final Mac `.app` and iOS IPA builds, and iOS device testing.

## Profile and controls

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`), so virtual address memory is disabled; startup allocates a 3.14 GB heap within the 3.25 GB heap region.
- The renderer uses lower-left GL window origin and the default NVN GL depth range (`-1..1`), so `depth_mode` stays at its default (`gl`).
- The game runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- Languages in the package: `en-US`, `ja`, `fr`, `es`, `ko`, `zh-Hant`, `zh-Hans`.

## Files and shaders

- Merged 1.0.6 RomFS: 10,172 files (~1.18 GB): `DIMG` images (`.dig`), `FNTF` fonts (`.dft`), `.dat` tables (`DAT/LOCALIZE_.DAT`), `.ogg`/`.wav`/`.opus` audio, and `.mp4`/`.ogv` movies.
- Shader split: 3,508 unique shaders (185 vertex, 3,323 pixel; 185 single-stage cover pairs) extracted structurally from DxLib `NS_Decode` LZ-compressed GLSL blobs in `main` and compiled offline through `subsdk0` (`DM_GLSLC_SERVE`, 3,508/3,508 compiled with 0 failures). All 3,508 translate and compile for the Mac with 0 failures.
- The committed `pso_manifest.tsv.gz` holds 15 render pipelines across 11 shaders from 1.0.6 Mac runs; prewarming compiled all 15 in 43.6 ms background time with 0 missing shaders and 0 new `pso_user.tsv` entries across boot, intro, menus, opening cutscene, and live Rispadar town gameplay.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.
