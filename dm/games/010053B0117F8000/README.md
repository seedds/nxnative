# Biped (`010053B0117F8000`)

The [profile](game.tsv) registers Switch update `1.1.0` (`v131072`) over the base NSP (`v0`). It runs Unity `2017.4.37f1` IL2CPP with Wwise, FMOD, `NintendoSDK_movie`, Nintendo SDK `9.4.1`, and NVN.

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie` (decodes the 1080p H.264 opening cinematic).
- **Memory (`mem_reserve 0x100000000`, `sys_resource 0x0`)**: `main.npdm` declares `0 MB` of system resource (`IsVirtualAddressMemoryEnabled` is false). The `3.14 GiB` boot heap fits inside the `3.25 GiB` heap region of the standard `4 GiB` layout.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` (`DM_PSO_PREBUILD_DEPTH=zero` for offline pipeline bases).
- **Native 60 fps pacing**: the game runs at `60 fps` (`present interval 1`) across menus, the opening movie, and 3D gameplay, so no `fps_target` override is needed.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- `shader_split.py` found `62,278` stages (`33,111` vertex, `29,141` pixel, `26` compute; `62,274` from Unity assets under `Data/` and `4` GLSLC outputs in `main`). All `62,278` translated and compiled cleanly for the Mac development host with shader chain `266fe5e2ddd4` (`0` failures, `0` undecoded bindings, `0` lost without failing).
- `pso_manifest.tsv.gz` holds `333` prewarm pipeline entries from `1.1.0` inbox captures; offline prebuild compiled all `333` entries (`332` render / `311` bases, `1` compute) in `1.6 s` with `0` failures. Only `6` new pipeline rows were recorded in `pso_user.tsv` during the Mac playtest.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- **Fresh-save boot and opening 3D gameplay (`25,200+` frames)**: booted cleanly through the title screen, first-run EULA acceptance, main menu, New Game 1080p H.264 opening movie (`25 fps` decode, `24.00 s` of pictures in `23.84 s`), mode select (`COOP` / `SOLO`), stage select (`Biped Training`), opening dialogue, live 3D right-leg tutorial input (collecting a coin and advancing the tutorial step), and pause/resume menu. Verified `5` atomic transactional save commits (`Biped:` writing `AutoSave`, `513` bytes), `0` `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, and clean `SIGTERM` graceful exit (`rc=0`, `0.063 s`).
- **Audio**: `audio #0` (`84,000` callbacks) and `audio #2` (`48,000` callbacks) had `0` underruns (`0.0 ms` zero-padded); `audio #1` had `586` underruns (`1,464.7 ms` zero-padded) during initial boot startup (`callbacks 0–2,000`) and `0` underruns across the remaining `82,000` callbacks.
- **Memory**: resident memory stayed flat in menus (`1,696–1,707 MB` across frames `900–9,900`; `1,769–1,783 MB` across frames `10,800–19,800`) and flat in 3D **Biped Training** (`2,448 MB` resident / `881 MB` GPU allocated at frame `20,400`, `2,306 MB` / `775 MB` at frame `22,800`, `2,483 MB` / `864 MB` at frame `23,100`, with no further memory reports through frame `25,200`).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save, press `A` on the title screen, `A` to accept the EULA, `A` to start, `A` on **New Game** (opening movie plays; hold `B` to back out or let it finish), choose **SOLO** (`Right`, `A`), and select **Biped Training** (`A`).

## Frame rate

Biped runs natively at a locked `60 fps` (`present interval 1`). Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Scene | Frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Title screen | 1,800–3,600 (settled windows) | 60.0 | 16.66–16.67 / 16.76–16.77 | 0.75 / 0.83–0.85 |
| Opening movie (1080p H.264) | 11,400–12,000 (900 frames) | 59.8–60.0 | 16.68–16.69 / 16.96–16.99 | 0.47–0.50 / 0.74–0.76 |
| Biped Training (3D gameplay) | 21,300–22,500; 23,700–24,600 (2,700 frames) | 60.0 | 16.66–16.67 / 16.83–16.90 | 5.94–6.19 / 7.27–7.38 |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Co-op mode, Store, later stages, standalone base (`v0`), save reload across restarts, and iOS runtime remain unverified.
