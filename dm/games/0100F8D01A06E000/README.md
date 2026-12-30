# ASTLIBRA Revision (`0100F8D01A06E000`)

Base title ID `0100F8D01A06E000`, update 1.1.0 (`v393216`), Nintendo SDK 16.2.0, DxLib (`DxGraphicsNSW`), and NVN (with GLSLC in `subsdk0`). The application loads `main`, `subsdk0` (GLSLC), and `sdk` through the standard rewriter with no game-specific code patches. [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1, Metal 32023.928) in the Mac development host (1920×1080, lower-left GL window origin, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the WhisperGames intro movie (`WG_logoTrim.mp4`), the moonlit opening scene, the Demo prompt, and into the live battle Demo (stormy parallax field, HUD, player movement and scrolling, slime enemies) with stereo audio (48 kHz, 240 samples/frame, SDK 16 `AudioRenderSystem` update lock at `+0x1f0`; `DM_AUDIO_DUMP` confirmed 37.08 s stereo PCM, peak 22,091, RMS 2,161.7, 75.2% non-zero, 0 underruns after initial startup callbacks 2,000–10,000).
- **Frame rate (clean 55 s windowed run without screenshot overhead, 3,000 frames):**
  - Intro movie, moonlit opening, and Demo prompt (frames 301–1800): **59.2–60.0 fps**; `frame time` p50 16.64–16.67 ms, p95 16.73–16.97 ms; NVN submit+present p50 0.10–0.12 ms; GPU p50 0.23–0.35 ms.
  - Live battle Demo gameplay (frames 2401–3000, 600 frames): **60.0 fps**; `frame time` p50 16.67 ms, p95 16.75–16.78 ms; NVN submit+present p50 0.23 ms (0.67–0.77 M cycles/frame); GPU p50 0.37–0.45 ms (attachment load 16 MB/frame, 0 load-all store-all passes); CPU 8% (main thread 18–19 ms/s, CPU energy 0.13–0.16 W / 2.2–2.7 mJ per frame, wakeups 580–646/s).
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
- The committed `pso_manifest.tsv.gz` holds 24 render pipelines across 16 shaders: 23 from 1.0.7 / 1.1.0 inbox captures (which prewarmed 23/23 with 0 missing shaders and covered boot, intro, menus, and the battle Demo with 0 new `pso_user.tsv` entries on Mac) plus 1 Chapter 8 Future World pipeline from 1.1.0 (eliminating a 12.0–12.7 ms cold draw wait on iPad Pro M5).

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.

## Found on this game

- [DxLib LZ-compressed GLSL shaders compiled offline via `DM_GLSLC_SERVE`](../../../docs/reference/shaders.md#dxlib-lz-compressed-glsl-shaders-compiled-offline-via-dm_glslc_serve).
- [Native HLE waits release the guest core](../../../docs/reference/threads.md#native-hle-waits-release-the-guest-core) (blocking NVN waits in `nvnSyncWait` / `acq_wait_run` / `nvnWindowAcquireTexture` / `nvnQueueFinish`).
- [Batched descriptor-pool teardown with occupancy bitmaps](../../../docs/reference/nvn-objects.md#batched-descriptor-pool-teardown-with-occupancy-bitmaps).
- [Unread and fullscreen-triangle attachment load elision](../../../docs/reference/rendering.md#unread-and-fullscreen-triangle-attachment-load-elision) (raised `pass_unused_load_mask` scan budget to 2,048 ops / 256 draws so 63–74 draw 2D passes elide their unused 8.1 MB depth load).
