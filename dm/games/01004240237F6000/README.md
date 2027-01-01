# Biped 2 (`01004240237F6000`)

The [profile](game.tsv) registers Switch update `2.0.1` (`v393216`) over the base NSP (`v0`). It runs Unity `6000.1.14f1` IL2CPP with Wwise, FMOD, `NintendoSDK_movie`, 5 registered NRO modules (including EOS), Nintendo SDK `20.5.15`, and NVN.

## What it needs

- **Module layout (`main subsdk0 sdk`) and 5 NROs**: `subsdk0` is `NintendoSDK_movie` (decodes the 1080p H.264 opening cutscene). The RomFS includes 5 `.nro` / `.nrr` modules (`43.1 MB`), collected and rewritten automatically alongside the NSO modules.
- **Memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1000000`)**: `main.npdm` declares `16 MiB` of system resource (virtual address memory) and `main` never sets a fixed heap. The shared SDK rewriter applies the `AddressRegionManager` node-area cut (`1 GB → 62 MB`) at `sdk+0x145cbc` / `sdk+0x145d28`. On the compact unentitled iOS alias layout (`DM_ALIAS_SIZE=0x118000000`, `4.375 GiB`), menus, 3D Campaign select, and **Biped Training** gameplay stay within `+2.25 GiB` (`1.51 GiB` mapped live memory; during the opening cutscene on the Mac's 64 GiB alias region, sequential VA churn walked up to `+4.75 GiB` while live mapped memory stayed around `1.5 GiB`). Unity's `"ALLOC_BUCKET"` reservation matcher leaves the reservation intact because the name is not passed in `x1`, which is harmless here.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` (`DM_PSO_PREBUILD_DEPTH=zero` for offline pipeline bases).
- **60 fps target (`fps_target 60`)**: the Switch build runs at `30 fps` (`QualitySettings.vSyncCount = 2`, present interval `2`). The shared Unity internal-call matcher (`unity_fps.py`) locates `Application.targetFrameRate` (`main+0xa89a120`) and `QualitySettings.vSyncCount` (`[[main+0xab9c108]+0x20] + [[main+0xab9c108]+0x64] * 0x100 + 0x88`, level 0 `2 → 1`) for locked `60.0 fps` (`DM_FPS_TARGET=0` restores native `30 fps`).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- `shader_split.py` extracted `100,344` unique shader stages (`50,101` vertex, `50,106` pixel, `1` geometry, `136` compute; `100,320` from Unity assets under `Data/`, `13` from `nro/`, and `11` GLSLC outputs in `main`) and `50,092` variation pairs (`+ 18` cover). All `100,344` translated and compiled cleanly for the Mac development host with shader chain `266fe5e2ddd4` (`0` failures, `0` undecoded bindings, `0` lost without failing; `98,689` rows in `cb_extent.tsv`, `32` unbounded shaders in `c1_full.tsv`).
- Offline pipeline prebuild archived `50,079` of `50,092` variation pair bases (`13` left to draws, `0` failed) and compiled all `429` prewarm entries in [pso_manifest.tsv.gz](pso_manifest.tsv.gz) (`417` render / `342` bases, `12` compute) in `2.7 s` with `0` failures. `0` new pipeline rows were recorded in `pso_user.tsv` across both Mac test runs.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- **Fresh-save boot at stock 30 fps (`15,900` frames)**: booted cleanly through the first-run EULA acceptance, title screen, main menu, **New Game** 1080p H.264 opening cutscene (`NintendoSDK_movie`, skipped with hold `A`), mode select (`SOLO`), 3D **Campaign · Level 1/17 · Biped Training** stage select, and **Biped Training** 3D tutorial dialogue. Verified `3` atomic transactional save commits (`Biped:` writing `AutoSave`, `1,576` bytes), `0` `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, `0` new `pso_user.tsv` entries, and clean `SIGTERM` exit (`rc=0`, `0.012 s`).
- **Save reload + 60 fps + compact alias layout (`14,400` frames, `DM_FPS_TARGET=60 DM_ALIAS_SIZE=0x118000000`)**: reloaded `AutoSave` cleanly (bypassing EULA to show **Continue**), entered **SOLO → Biped Training**, dismissed opening dialogue, and verified live left-leg control (`LUp~0.8`) advancing the tutorial to the right-leg step (`Control your right leg with R`). Verified `0` `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, `0` new `pso_user.tsv` entries, and clean `SIGTERM` exit (`rc=0`, `0.011 s`).
- **Audio**: stereo 48 kHz `audio #0` had `8` startup underruns (`36.0 ms` zero-padded) during initial fresh-boot callbacks `0–2,000` and `0` underruns across the remaining `98,000+` callbacks at 30 fps; in the 60 fps reload run, `0` underruns (`0.0 ms` zero-padded) across all `48,000` callbacks.
- **Memory**: flat across menus (`2,311–2,388 MB` resident, `158–195 MB` GPU allocated) and flat across `5,400` frames of 60 fps **Biped Training** 3D gameplay (`2,658 MB` resident / `416 MB` GPU at frame `8,100`, `2,643 MB` / `416 MB` at frame `11,100`, `2,667 MB` / `417 MB` at frame `13,500`).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save, confirm both EULA prompts (`A`, `A`), press `A` on the title screen, `A` on **New Game** (hold `A` to skip the opening movie), use the left stick (`LDown`, `LDown`, `A`) to pick **SOLO**, and press `A` on **Biped Training**.

## Frame rate

Biped 2 runs natively at `30 fps` (`QualitySettings.vSyncCount = 2`). With `fps_target 60`, the host sets `vSyncCount = 1` via Unity's internal-call matcher for a locked `60.0 fps` ([Unity's frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)). Measured windowed on an Apple M6 Mac (`1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Mode & Scene | Frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Stock 30 fps — Title / menus | 600; 2,700 | 30.0 | 33.33 / 33.35–33.36 | 0.74–0.86 / 0.75–0.90 |
| Stock 30 fps — Opening movie (1080p H.264) | 5,100–5,700 | 30.0 | 33.33 / 33.38–33.39 | 0.68 / 0.69 |
| Stock 30 fps — 3D Campaign select | 13,200 | 30.0 | 33.33 / 33.44 | 4.13 / 6.78 |
| Stock 30 fps — Biped Training (3D gameplay) | 13,800; 14,400–15,900 | 30.0 | 33.33 / 33.43–33.45 | 3.49–3.72 / 5.76–7.90 |
| 60 fps target (`compact alias`) — Title / menus | 600; 1,200; 6,300–6,600 | 60.0 | 16.67 / 16.74–16.75 | 0.33–0.80 / 1.58–1.96 |
| 60 fps target (`compact alias`) — 3D Campaign select | 7,500–7,800 | 60.0 | 16.66–16.67 / 16.81–16.83 | 4.06–4.62 / 7.67–8.33 |
| 60 fps target (`compact alias`) — Biped Training (3D gameplay) | 8,400–11,700; 12,600–14,400 | 60.0 | 16.66–16.78 / 16.80–17.79 | 3.39–4.67 / 5.67–8.77 |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Opening movie under the compact `4.375 GiB` unentitled iOS alias layout, co-op / online co-op modes, Store, later stages, standalone base (`v0`), and iOS runtime remain unverified.
