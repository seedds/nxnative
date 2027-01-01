# RAIDEN FIGHTERS REMIX COLLECTION (`0100C0B022B4E000`)

Base title ID `0100C0B022B4E000`, update 1.2.0 (`v196608`), Nintendo SDK 21.4.4, DxLib (`DxGraphicsNSW`), and NVN (with GLSLC in `subsdk0` and `NintendoSDK_movie` in `subsdk1`). The application loads `main`, `subsdk0`, `subsdk1`, and `sdk` through the standard rewriter with no game-specific code patches. [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, macOS 27.3.1, Xcode 27.3, Metal 32023.928) in the Mac development host (1920×1080, lower-left GL window origin, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the MOSS logo, Game Select (Raiden Fighters / Raiden Fighters 2 / Raiden Fighters Jet, Japanese and US versions), Main Menu, Arcade Mode setup, the Seibu Kaihatsu arcade startup and attract intro, P1 Pause Menu, Ship Select (`AEGIS`, `BEAST ARROW`), Mission 1 briefing, hangar opening, and live Mission 1 shooter gameplay (scrolling jungle, mist clouds, player jet movement, enemy formations, HUD, and side bezels).
- **Audio:** 48 kHz, 240 samples/frame (`AudioRenderSystem` SDK 20 layout at `+0x2d0`, SDK 21 command headers); `DM_AUDIO_DUMP` confirmed 29.76 s stereo PCM (peak 11,086, RMS 1,002.6, 47.1% non-zero), with 0 underruns across 10,000 callbacks in the 58 s gameplay run.
- **Frame rate (clean windowed 58 s run into Mission 1 gameplay, screenshot-free frames 1501–2100 and 2701–3300):**
  - Arcade attract / menus (frames 1501–2100): **60.0 fps**; `frame time` p50 16.67 ms, p95 16.75–16.76 ms (max 16.81–16.96 ms); NVN submit+present p50 0.30–0.46 ms; GPU p50 0.32–0.46 ms.
  - Live Mission 1 gameplay (frames 2701–3300, 600 frames): **60.0 fps**; `frame time` p50 16.67 ms, p95 16.74–16.78 ms (max 16.85–17.00 ms); NVN submit+present p50 0.30 ms (1.00–1.06 M cycles/frame); GPU p50 0.27–0.29 ms (p95 0.41 ms); CPU 19% (main thread 87–89 ms/s, CPU energy 0.18–0.19 W / 3.0–3.1 mJ per frame, wakeups 498–584/s).
- **Memory:** `[mem] heap 3.14 GB (heap region 3.25 GB)`; resident 1.45–1.57 GB during initial logos and stable at 3.37–3.52 GB (1.35–1.49 GB GPU allocated) in menus and Mission 1 gameplay, with zero memory growth.

Open / not yet tested: Raiden Fighters 2 and Raiden Fighters Jet in-game stages, extended gameplay past Mission 1, Boss Rush / World Ranking / Leaderboards modes, standalone base version `v0`, final Mac `.app` and iOS IPA builds, and iOS device testing.

## Profile and controls

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`), so virtual address memory is disabled; startup allocates a 3.14 GB heap within the 3.25 GB heap region.
- The renderer uses lower-left GL window origin and the default NVN GL depth range (`-1..1`), so `depth_mode` stays at its default (`gl`).
- The game runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- Languages in the package: `en-US`, `ja`.
- Controls to reach Mission 1 from launch: press A through the MOSS logo, title, Game Select, Main Menu (`GAME PLAY`), `ARCADE MODE`, and `1P START`; once the arcade ROM boots, press `Minus` to start 1P (into Ship Select), move with Left/Right and confirm (or let the timer expire) into Mission 1. `Plus` opens the P1 Pause Menu during arcade play.

## Files and shaders

- Merged 1.2.0 RomFS: 3,118 files (~2.43 GB): PNG menu artwork (`menu/`), WAV/OGG music and PCM banks (`BGM/`, `JJ6/`, `JJ7/`, `JJ8/`), MP4 ending movies (`menu/12_MOV/`), and arcade ROM data (`ROMS/`).
- Shader split: 5,948 unique shaders (1,247 vertex, 4,701 pixel; 1,247 single-stage cover pairs) extracted structurally from DxLib LZ-compressed GLSL sources embedded in `main` and compiled offline through `subsdk0` (`DM_GLSLC_SERVE`). All 5,948 translate and compile for the Mac with 0 failures (shader chain `0c0b849997aa`).
- The committed `pso_manifest.tsv.gz` holds 14 render pipelines across 9 shaders (from 1.1.0 inbox captures), which prewarmed 14/14 in 0.2 s with 0 failures and covered boot, menus, Ship Select, and Mission 1 gameplay with 0 new `pso_user.tsv` entries on Mac.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.
