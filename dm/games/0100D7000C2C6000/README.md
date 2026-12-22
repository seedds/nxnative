# Katamari Damacy REROLL (`0100D7000C2C6000`)

Switch update `1.2` (`v131072`) over the base game (`v0`) uses Unity `2018.1.2f1` IL2CPP, CRIWARE (`.usm` movies, `.acf` audio), FMOD, Nintendo SDK `5.4.0`, and NVN (`53.209`). The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares no system resource (`sys_resource 0x0`), so Unity requests a `3.14 GB` heap that fits the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **Near-zero depth (`depth_mode zero`)**: Unity sets upper-left window origin and near = 0 depth mode (`nvnDeviceSetDepthMode`); setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries.
- **60 fps target (`fps_target 60`)**: on the Switch the game runs at `30 fps` (`QualitySettings.vSyncCount = 2`, present interval `2`). The shared Unity matcher (`dm/tools/unity_fps.py`) locates `QualitySettings` at `[main+0x31c8fb8]` and `vSyncCount` at `[+0x30] + [+0x4c] * 0x88 + 0x68`, holding `vSyncCount = 1` for `60 fps` while keeping `present_interval game`. `DM_FPS_TARGET=0` restores stock `30 fps` pacing.

## Shaders

Shaders live in UnityFS bundles and serialized assets under `Data/` (`7,221` stages) and `main` (`4` GLSLC outputs).

On 2026-12-22 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `c6192e36cf11`, `shader_split.py` found all `7,225` unique shaders (`3,673` vertex, `3,539` pixel, `13` compute; `1` single-stage cover pair) in `9 s` with zero `[RED]` lines. `dmsh_build.py` compiled all `7,225` Mac shader libraries in `2:04` with zero failures and `7,121` bounded uniform shaders (`cb_extent.tsv`). [pso_manifest.tsv.gz](pso_manifest.tsv.gz) seeds `128` pipeline lines (`122` compiled bases), and all runtime draws during Mac verification hit the archive with zero uncached base compiles.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **+** during the opening movie to skip to the title screen, then **+** again; on a fresh save, scroll to the bottom of the EULA and Privacy Policy with the left stick, tap left to select **Agree**, and confirm with **A**. Advance through the King of All Cosmos's opening dialogue with **A** to enter the tutorial arena, where pushing both sticks forward rolls the katamari.

## Mac validation

- Tested on 2026-12-22 on an Apple M6 (`Mac18,5`, 16 GB) running macOS `27.3` with shader chain `c6192e36cf11`, rendering at `1920 × 1080` with `DM_WINDOW=1 DM_SHOW_FPS=1 DM_AUDIO=1`.
- Booted cleanly through the logos, the `1920 × 1080` CRI USM opening movie (`event_op.usm`), 3D title screen, EULA / Privacy Policy acceptance (`systemData` save written and reloaded cleanly), the King of All Cosmos's tutorial dialogue, and playable katamari rolling in the tutorial arena.
- Zero `[RED]` lines, zero `UNIMPL` calls, and zero audio underruns after startup across all runs (`0` underruns / `0.0 ms` zero-padded over `34,000` stereo callbacks and 6-channel movie audio callbacks). Memory stayed flat across a 3-minute (`5,100`-frame) soak at `~2,022 MB` resident and `595 MB` GPU allocated (`~1,852–1,958 MB` resident during tutorial gameplay).
- Matched A/B rolling tests (`LUp+RUp` held for `1.0 s` twice from the tutorial start) covered the exact same distance at `DM_FPS_TARGET=0` (`30 fps`) and `DM_FPS_TARGET=60` (`60 fps`), confirming `1.0×` real-time game speed at `60 fps`.

## Frame rate

Mac development host on Apple M6 (`Mac18,5`, 16 GB), macOS `27.3`, rendering at `1920 × 1080` (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Stock (`DM_FPS_TARGET=0`) — opening movie & title (frames 601–5,100) | 29.6–30.0 | 33.33 / 33.46–33.64 ms | 0.35–3.15 / 1.36–4.85 ms |
| Stock (`DM_FPS_TARGET=0`) — tutorial gameplay (frames 1,201–1,800) | 30.0 | 33.33 / 33.40–33.42 ms | 2.48–2.80 / 3.92–4.24 ms |
| Default 60 fps (`fps_target 60`) — tutorial dialogue & gameplay (frames 2,401–3,600) | 59.2–60.0 | 16.67 / 16.75–16.91 ms | 3.70–4.05 / 4.86–5.58 ms |

## Open

Main story stages beyond the tutorial arena, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
