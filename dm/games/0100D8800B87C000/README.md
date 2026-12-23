# Cities: Skylines - Nintendo Switch Edition (`0100D8800B87C000`)

Switch update `1.0.3.37670` (`v196608`) over the base game (`v0`) uses Unity `2017.4.2f2` IL2CPP, FMOD, Nintendo SDK `4.5.0`, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares no system resource (`sys_resource 0x0`), so Unity requests a `3.14 GB` heap that fits the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **Near-zero depth (`depth_mode zero`)**: Unity sets upper-left window origin and near = 0 depth mode (`nvnDeviceSetDepthMode`); setting `depth_mode zero` matches offline pipeline prebuild to runtime `main0_z` vertex entries.
- **Native 60 fps**: the game switches `present interval` from `2` to `1` during startup and runs at `60 fps` natively without any frame-rate patch.

## Shaders

Shaders live in UnityFS bundles and serialized assets under `Data/` (`9,213` stages) and `main` (`4` GLSLC outputs).

On 2026-12-23 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `b8e43bbd5791`, `shader_split.py` found all `9,217` unique shaders (`4,661` vertex, `4,543` pixel, `12` compute, `1` geometry; `1` single-stage cover pair) in `8 s` with zero `[RED]` lines. `dmsh_build.py` compiled all `9,217` Mac shader libraries in `1:38` with zero failures and `7,780` bounded uniform shaders (`cb_extent.tsv`). [pso_manifest.tsv.gz](pso_manifest.tsv.gz) seeds `115` render pipeline lines (`113` bases); with `depth_mode zero`, offline prebuild and Mac verification hit all `115` lines from the archive with zero uncached runtime base compiles.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. On first launch, press **B** to close the Paradox Privacy & Cookies Policy notice, then press **A** on **NEW GAME**, move down to **START** with the D-pad, and press **A** to load the map. Dismiss the Welcome and Build a Road popups with **B**; pan the camera with the left stick and tilt/rotate with the right stick.

## Mac validation

- Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB) running macOS `27.3` with shader chain `b8e43bbd5791`, `1920 × 1080` swapchain (`1440 × 810` 3D depth target in city view), and `DM_WINDOW=1 DM_SHOW_FPS=1 DM_AUDIO=1`.
- Booted cleanly through the Privacy & Cookies Policy screen, main menu, New Game map selector (Foggy Hills / Cannburg), city loading, Welcome Mayor and Build a Road dialogs, and live 3D city gameplay with camera panning and running simulation clock.
- Saves (`gameSettings`, `userGameState`) wrote cleanly and reloaded on a follow-up verification boot.
- Zero `[RED]` lines and zero `UNIMPL` calls on the clean verification boot; zero audio underruns after initial cold boot (`0` underruns / `0.0 ms` zero-padded across `56,000` steady-state stereo callbacks in boot 1 and all `4,000` callbacks in warm boot 2).
- Memory stayed flat at `~1,867–1,908 MB` resident (`~849–891 MB` GPU allocated) in menus and `~2,871–2,903 MB` resident (`~1,116–1,128 MB` GPU allocated) across `3,300+` frames of 3D city view.

## Frame rate

Mac development host on Apple M6 (`Mac18,5`, 16 GB), macOS `27.3`, `1920 × 1080` swapchain (300-frame host timing windows):

| Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Menus & New Game setup (frames 1,200–9,000) | 59.0–60.0 | 16.66–16.67 / 16.76–16.86 ms | 0.38–3.23 / 0.46–3.71 ms |
| 3D city view & camera panning (frames 11,100–16,200) | 59.1–60.0 | 16.66–16.67 / 16.73–16.77 ms | 5.58–6.47 / 7.70–8.40 ms |

## Open

Extended city building (large populations, heavy traffic), base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
