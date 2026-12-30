# ASTLIBRA Revision (`0100F8D01A06E000`)

Base title ID `0100F8D01A06E000`, update 1.1.0 (`v393216`), Nintendo SDK 16.2.0, DxLib (`DxGraphicsNSW`), and NVN (with GLSLC in `subsdk0`). The application loads `main`, `subsdk0` (GLSLC), and `sdk` through the standard rewriter with no game-specific code patches. [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1, Metal 32023.928) in the Mac development host (1920×1080, lower-left GL window origin, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the WhisperGames intro movie (`WG_logoTrim.mp4`), the moonlit opening scene, the Demo prompt, and into the live battle Demo (stormy parallax field, HUD, player movement and scrolling, slime enemies) with stereo audio (48 kHz, 240 samples/frame, SDK 16 `AudioRenderSystem` update lock at `+0x1f0`; `DM_AUDIO_DUMP` confirmed 37.08 s stereo PCM, peak 22,091, RMS 2,161.7, 75.2% non-zero, 0 underruns after initial startup callbacks 2,000–10,000).
- **Frame rate (clean 55 s windowed run without screenshot overhead, 3,000 frames):**
  - Intro movie, moonlit opening, and Demo prompt (frames 301–1800): **59.2–60.0 fps**; `frame time` p50 16.64–16.67 ms, p95 16.73–16.97 ms; NVN submit+present p50 0.10–0.12 ms; GPU p50 0.23–0.35 ms.
  - Live battle Demo gameplay (frames 2401–3000, 600 frames): **60.0 fps**; `frame time` p50 16.67 ms, p95 16.90–16.91 ms, p99 16.95–16.96 ms, max 16.99 ms; NVN submit+present p50 0.23–0.24 ms (max 0.93 ms); GPU p50 0.54 ms (p95 0.82–0.83 ms, max 1.07 ms); CPU 14% (0.47–0.48 W).
- **Memory:** `[mem] heap 3.14 GB (heap region 3.25 GB)`; resident 3,278–3,355 MB in intro/menus (1,491–1,577 MB GPU allocated) and 3,404–3,503 MB in the Demo battle (1,568–1,693 MB GPU allocated), stable with zero memory growth.

Open / not yet tested: full story progression past the battle Demo, standalone base version `v0`, final Mac `.app` and iOS IPA builds, and iOS device testing.

## Profile and controls

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`), so virtual address memory is disabled; startup allocates a 3.14 GB heap within the 3.25 GB heap region.
- The renderer uses lower-left GL window origin and the default NVN GL depth range (`-1..1`), so `depth_mode` stays at its default (`gl`).
- The game runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- Languages in the package: `en-US`, `ja`, `fr`, `es`, `ko`, `zh-Hant`, `zh-Hans`.

## Files and shaders

- Merged 1.1.0 RomFS: 10,894 files (~1.51 GB): `DIMG` images (`.dig`), `FNTF` fonts (`.dft`), `.dat` tables (`DAT/LOCALIZE_.DAT`), `.ogg`/`.wav`/`.opus`/`.mp3` audio, and `.mp4`/`.ogv` movies.
- Shader split: 3,508 unique shaders (185 vertex, 3,323 pixel; 185 single-stage cover pairs) extracted structurally from four DxLib `NS_Decode` LZ-compressed GLSL blobs in `main` and compiled offline through `subsdk0` (`DM_GLSLC_SERVE`, 3,508/3,508 compiled with 0 failures in ~16 s). All 3,508 translate and compile for the Mac with 0 failures.
- The committed `pso_manifest.tsv.gz` (23 render pipelines across 15 shaders from 1.0.7 / 1.1.0 inbox captures) prewarmed completely (23/23 pipelines, 0 missing shaders) and covered every pipeline drawn through boot, intro, menus, and the battle Demo (0 new entries in `pso_user.tsv`).

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.

## Found on this game

- [DxLib LZ-compressed GLSL shaders compiled offline via `DM_GLSLC_SERVE`](../../../docs/reference/shaders.md#dxlib-lz-compressed-glsl-shaders-compiled-offline-via-dm_glslc_serve).
