# GOD EATER™ 3 (`01001C700873E000`)

Switch update `2.5.1` (`v720896`) over the base game (`v0`, plus licence-only DLC `01001C700873F001`, index `1` / `TOV Yuri` outfit) uses Marvelous / Shift's engine with CRIWARE audio/movies, Nintendo SDK `6.4.2`, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## What it needs

- **Conventional heap (`sys_resource 0x0`)**: the NPDM declares `0 MB` of system resource, so the game uses a conventional `3.05 GB` heap inside the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- **Default GL depth mode**: the game never calls `nvnDeviceSetDepthMode`, using NVN's default `gl` (`near = -w`) depth convention.
- **Shift / Marvelous `.pkh` / `.pk` shader archives**: `4,735` shaders live as `BNSH` blocks in `main`, while 3D character, stage and effect `.csp` shaders live inside zlib-compressed `KPKy` entries in `archive00.pk` and `archive_patch10.pk` (`503` containers / `3,018` `BNSH` blocks / `812` additional unique shaders).
- **Native 60 fps (`ini_defaults.tsv`)**: [ini_defaults.tsv](ini_defaults.tsv) updates the top-level `FPS` setting in `resource/common/boot_config.ini` from `30` to `60` (matching the file's `[WINDOWS]` section).

## Shaders

On 2026-12-20 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `ad1cf7c635bd`, `shader_split.py` extracted all `5,547` unique shaders (`4,735` from `main` + `812` from `archive00.pk` and `archive_patch10.pk`) in `26 s` with zero `[RED]` lines. `dmsh_build.py` compiled all `5,547` stages for Mac with zero failures and `4,671+` bounded uniform read extents (`cb_extent.tsv`). All `104` shaders and `100` pipelines (`96` render, `4` compute) in the inbox [pso_manifest.tsv.gz](pso_manifest.tsv.gz) matched the `2.5.1` shader map (`0` missing).

## Frame rate

`resource/common/boot_config.ini` carries the engine's cross-platform target frame rate (`FPS 30` at the top level for Switch, `FPS 60` under `[WINDOWS]`). At startup, `main+0xe932f0` parses `FPS` into `BootConfig->fps` (`[[main+0x47ac430]]`), `main+0xe94fec` initializes the master frame clock (`[main+0x492db30]`) with `target_fps = BootConfig->fps` and `frame_us = 1,000,000 / BootConfig->fps`, `main+0xe95d28` sets NVN present interval to `60 / BootConfig->fps` (`2` at 30 fps, `1` at 60 fps), and `main+0x82e0c4` scales frame-based counters by `BootConfig->fps / 30`. [INI defaults](ini_defaults.tsv) stages `[] FPS` from `30` to `60` during packing, so the game itself requests present interval `1` with no host override and no code patches.

Mac development host on Apple M4 Pro (48 GB, `Mac16,7`), macOS 27.3 (`26C62`), rendering at `1920 × 1080` (300-frame host timing windows):

| Mode & scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Stock 30 fps — intro & title (frames 301–600) | 30.0 | 33.33 / 33.43 ms | 4.12 / 7.21 ms |
| Stock 30 fps — 3D cutscene & Port Pennywort (frames 14,101–15,300) | 29.9–30.0 | 33.32–33.34 / 33.63–34.12 ms | 4.36–6.61 / 8.68–11.47 ms |
| Default 60 fps (`ini_defaults.tsv`) — intro & title (frames 301–900) | 60.0 | 16.66–16.67 / 16.77–16.82 ms | 6.00–6.25 / 7.69–9.39 ms |
| Default 60 fps (`ini_defaults.tsv`) — Port Pennywort 3D cell (frames 8,701–9,900) | 60.0 | 16.66–16.67 / 16.82–16.86 ms | 8.71–9.10 / 13.25–13.49 ms |

## Mac validation

- On 2026-12-20 on an Apple M4 Pro (48 GB, `Mac16,7`) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `ad1cf7c635bd`, the Mac development host (`1920 × 1080` swapchain) booted `2.5.1` (`v720896`) cleanly through the `1920 × 1080` opening anime movie (`NintendoSDK_movie`), privacy policy, 3D title screen, real-time opening cutscene, character creation (`swkbd` default name), save creation and reload, DLC unlock (`TOV Yuri` via `addcont0:`), and the playable 3D Port Pennywort cell.
- **Permanent 60 fps profile**: verified locked `60.0 fps` (`16.66–16.67 ms` p50 frame time, `8.71–9.10 ms` p50 GPU time, flat `2,629 MiB` resident footprint across `9,900+` frames, `0` audio underruns across `34,000+` callbacks, `0` `[RED]` lines, `0` `UNIMPL` calls, clean `SIGTERM` exit).
- **Stock 30 fps baseline**: verified locked `29.9–30.0 fps` across `15,300+` frames (`2,746–2,760 MiB` flat footprint, `0` audio underruns across `104,000` callbacks).

## Found on this game

- [Shift / Marvelous `.pkh` / `.pk` shader archives (`PKH\0` + `KPKy`)](../../../docs/reference/shaders.md#shift--marvelous-pkh--pk-shader-archives-pkh0--kpky) hold the game's 3D `.csp` `BNSH` shaders inside zlib-compressed `KPKy` entries.
- [All-ones sentinel texture and sampler IDs in full-capacity pools](../../../docs/reference/nvn-objects.md#all-ones-sentinel-texture-and-sampler-ids-in-full-capacity-pools) resolve unregistered `0xFFFFF` / `0xFFF` sentinel handles as empty slots without `[RED]` when a game allocates maximum-size descriptor pools (`1,048,576` / `4,096`).

## Running on the Mac

Pass `--platform mac` to [scripts/build_ipa_from_nsp.py](../../../scripts/build_ipa_from_nsp.py) and launch with the printed command. Press **Minus** during the opening anime movie to skip to the title screen, then **A** to start a new game or load a save. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Open

Combat missions, multiplayer/local wireless, base-only (`v0`) play, and iOS remain untested. Final Mac `.app` and iOS `.ipa` packages were skipped.
