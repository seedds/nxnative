# Dome Keeper (`0100316025376000`)

Switch update `v65536` displays version 1.0.1 (`v5.0.8.24(1.0.1.17)` in game). This build uses Seaven's Godot 4.3.1 port (`Godot4Seaven`), Nintendo SDK 21.4.7, and NVN. The [profile](game.tsv) loads `main` and `sdk`. The NPDM declares no system resource and the profile uses the standard Switch application pool.

## What it needs

- The build splits 359 NVN shader stages: 116 from `main` (3 BNSH, 113 PHYRE) and 243 from `/boot.hvp` (`.zfx` effects inside an LZO1X-compressed HVP archive, handled by the [HVP effect reader](../../../docs/reference/shaders.md#nvn-effects-in-lzo1x-compressed-hvp-archives)).
- The game registers `Godot_Seaven_NX.nrr` and loads 5 PlayFab NRO modules from `nx/` at boot via `nn::ro` (`libPlayFabMultiplayer.nro`, `PlayFabCore.Switch.nro`, `Party.nro`, `PlayFabServices.Switch.nro`, `libHttpClient.Switch.nro`), which the rewriter collects and patches automatically.
- The window is initialized in lower-left mode before the device switches to upper-left, handled by the [origin captured at window creation](../../../docs/reference/rendering.md#window-origin-belongs-to-the-presented-frame).
- The profile ships the 43-line inbox prewarm list (`pso_manifest.tsv.gz`), which covered all 24 pipelines used across the Mac boot and loadout lobby runs.

## Frame rate

Godot sets an internal target of 250 fps (`setting target fps to 250`) and steps gameplay by elapsed time, while capping Switch 1 output via `nvnWindowSetPresentInterval(2)` (30 fps). Comparing identical wall-clock `DM_KEYS` flight across the open loadout lobby at native `present_interval game` (30 fps) and `present_interval display` + `fps_target 60` placed the keeper on the same background pixel, confirming 1.0× game speed at 60 fps.

## Mac testing

Tested on January 2, 2027 on an Apple M6 Mac mini (16 GB, macOS 27.3.1 build `26C91`, Xcode 27.3 build `27C47`, Metal `32023.928`, shader chain `1c28f9cc4899`). All 359 Mac shader libraries compiled cleanly.

- **Boot, audio, and saves:** Booted cleanly from a fresh save through the splash screen (`bippinbits` / `Raw Fury` / `Seaven Studio` / `Pastagames`) to the upright 1920×1080 title screen and into the interactive Singleplayer loadout lobby (`stages/loadout/multiplayerloadout`). Save commits succeeded, stereo AudioRenderer output ran with 0 underruns (48 kHz, 240-frame callbacks, verified non-silent PCM: 64.3% nonzero samples, peak 8135, RMS 1445.7), and all runs had zero `[RED]` host lines.
- **Gameplay and FPS:** In a visible 60 fps Mac window (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`), flying out of the starting pod, drilling through rock and ore tiles, and descending through the Game Mode and Keeper sections of the loadout lobby held **60.00 fps** over a 5.00 s uninterrupted window (frames 900–1200, frame time p50 16.67 ms / p95 16.69 ms / max 17.71 ms, GPU p50 3.94 ms) and **59.60–59.80 fps** across 10 s windows containing `DM_NVN_SHOT` readbacks (GPU p50 3.94–4.47 ms). Native `present_interval game` held **30.0 fps** (p50 33.33 ms / p95 33.36 ms). Footprint stabilized at ~1.74–1.92 GiB (436–471 MiB GPU allocated) with no growth across 2,400 frames.
- **Expected guest logs:** Godot logs non-fatal warnings for unsupported custom mouse cursors, missing translation remaps, `texture_get_data` on empty images, PlayFab offline state, and `mbedtls_ctr_drbg_seed`.

## Running on the Mac

Pass the game's NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. On the title screen press A (`J` on Mac) on **New Game**, then **Singleplayer**, and use the left stick (`WASD`) to fly out of the starting pod and down through the loadout cave to launch a run.

## Open

Final Mac app and iOS IPA builds were skipped. Planet surface waves, base-only `v0`, DLC packs, multiplayer, and iOS runtime remain untested.
