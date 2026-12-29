# Everybody 1-2-Switch! (`01006F900BF8E000`)

Base title ID `01006F900BF8E000`, update 1.0.1 (`v65536`), Nintendo SDK 11.4.2, NintendoWare Bezel Engine 1.55.0 (with NintendoWare G3d / Ui2d / Vfx / Atk / Fxt / Font, QREncoder, Wslay, and `NintendoSDK_movie`), and NVN. The application loads `main`, `subsdk0` (GLSLC), `subsdk1` (`NintendoSDK_movie`), `sdk`, and 24 runtime NRO modules registered by `Trike.nrr` through the standard rewriter with no game-specific code patches. [Build IDs and profile settings](game.tsv).

## Current status

Verified on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3.1) in the Mac development host (1920×1080, native 60 fps `interval 1`) with zero `[RED]` or `UNIMPL` lines and zero missing shaders:

- Boots cleanly through the safety notice, mode selection (**Joy-Con Mode** and **Smart Device Mode** intro), 2-player controller applet, name entry (`nn::swkbd` for both players), icon selection, Horace the Horse MC intro, Team Contest party setup (Short 20 min Party / options), and team selection (`L` / `R`), loading and unloading `boot.nro` (`nro8`), `sq501.nro` (`nro21`), and `sq502.nro` (`nro3`) with 1080p30 VP9/H.264 background movies and stereo audio (48 kHz, 240 samples/frame, SDK 11 `AudioRenderSystem` update lock at `+0x1d8`; `DM_AUDIO_DUMP` confirmed 44.5 s stereo PCM, peak 25,838, RMS 2,977.5, 76.1% non-zero).
- **Frame rate (90 s run, 5,400 frames):**
  - Boot, mode select, player setup, name entry, and icon select (frames 300–2400): **59.7–60.0 fps**; `frame time` p50 16.67 ms, p95 17.19–17.44 ms; NVN submit+present p50 0.50–0.74 ms; GPU p50 1.08–1.88 ms.
  - Horace MC intro, Team Contest setup, and team selection (frames 3000–5400): **59.2–59.8 fps**; `frame time` p50 16.67 ms, p95 17.59–18.34 ms; NVN submit+present p50 0.92–1.44 ms; GPU p50 3.64–6.86 ms (p95 3.90–7.70 ms, max 9.30 ms).
- **Memory:** `[mem] heap 3.14 GB (heap region 3.25 GB)`; resident footprint 1,261 MB at boot, 1,768–1,869 MB in setup menus (521–560 MB GPU allocated), and 2,420 MB (881 MB GPU allocated) in Team Contest (`sq502.nro`) with deferred-release queue 0.

Open / not yet tested: individual minigame NROs (`gm102.nro`–`gm139.nro`), motion/IR-camera minigames, Smart Device Mode networking, final Mac `.app` packaging, and iOS runtime.

## Profile and controls

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`), so virtual address memory is disabled; startup allocates a 3.14 GB heap within the 3.25 GB heap region (same Bezel Engine heap path as [Big Brain Academy: Brain vs. Brain](../0100620012D6E000/README.md#memory)).
- The game sets NVN depth mode near = 0 (`nvnDeviceSetDepthMode`), so `game.tsv` sets `depth_mode zero` for offline/prebuild pipeline archives (`main0_z` vertex entries).
- The game runs natively at 60 fps (`present_interval` left at default `game`; no frame-rate patch needed).
- Joy-Con Mode sets single Joy-Con assignment across `npad 0`–`7` (`SetSupportedNpadStyleSet(0x1a)`: Handheld, JoyLeft, JoyRight) and opens the controller support applet requiring at least 2 connected players (`2 to 2 players wanted`). On Mac, connect two controllers (or split a Joy-Con pair, or use `DM_KBD_PLAYER=own` with a controller); for scripted headless testing, `P2` in `DM_CTL` / `p2:` in `DM_KEYS` connects player 2 and `env DM_KBD=<name>` supplies distinct player names to `nn::swkbd`.
- Languages in the package: `en-US`, `en-GB`, `ja`, `fr`, `de`, `es-419`, `es`, `it`, `nl`, `fr-CA`, `ru`, `ko`, `zh-Hant`, `zh-Hans`.

## Files and shaders

- Merged 1.0.1 RomFS: 1,101 files (~3.28 GB): 846 Bezel Engine archives (`.bea`, zstd entries, including `System.nx.bea` and `Archive/*.bea`), 183 `.bfstm` audio streams, 13 `.mp4` and 9 `.webm` movies, 24 `.nro` modules + 25 `.nrr` registration files (`Trike.nrr`), and `boot.lua`.
- Shader split: 16,741 shaders (7,761 vertex, 8,955 pixel, 12 geometry, 13 compute; 29,331 variation pairs) across `Archive/` (14,727), `System.nx.bea` (1,938), and `main` (76). All 16,741 translate and compile for the Mac with 0 failures (and all 29,331 variation pairs prebuilt with 0 failures).
- The committed `pso_manifest.tsv.gz` (630 lines from 1.0.1 inbox captures) covered almost every pipeline used through boot, setup, and Team Contest (only 2 new entries in `pso_user.tsv`).

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py` with `--platform mac`, then run the command it prints.
