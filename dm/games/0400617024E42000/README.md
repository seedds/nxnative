# DYNASTY WARRIORS: ORIGINS (`0400617024E42000`)

A Switch 2 game: base `1.0.6` (`v0`), SDK `20.5.14` built for the Switch 2 (`Ounce`), NVN2. Koei Tecmo's Katana Engine / KTGL with DLSS and WebM movies (`NintendoSDK_movie`). Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`; `subsdk1` (CUDA) and `subsdk2` (DLSS) are not loaded. It boots and plays on the Mac development host through initial setup, the title screen, opening VP9 movies, opening real-time 3D village cutscene, and opening playable 3D village gameplay (movement, right-stick camera, and sword attacks) with no game-specific patches. Final Mac `.app` / iOS `.ipa` builds and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool (`Ounce`); the NPDM declares 0 MB system resource (no virtual address memory), and the game sets an 8.94 GB heap |
| `modules main subsdk0 sdk` | `game.tsv` | `subsdk0` is `NintendoSDK_movie`; `subsdk1` (CUDA) and `subsdk2` (DLSS) are unused and not loaded |
| `pad_layout full` | `game.tsv` | right stick controls the camera |
| `romfs_marker File/ASSET/FDataPackage/Dev/root.rdb`, `zip_store .fdata:.file:.rdb:.rdx:.bin:.webm:.metallib` | `game.tsv` | KTGL RDB under `File/ASSET/FDataPackage/Dev/`, `LinkData/*.BIN` archives, and 358 `File/MOVIE/*.webm` videos |
| `shader_groups /File/ASSET/FDataPackage/Dev/=rdb /LinkData/=linkdata` | `game.tsv` | shaders split from `File/ASSET/FDataPackage/Dev/` (`52,341`), `main` (`164`), and `LinkData/` (`10`) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

The profile needs no game-specific cut for this build (the rewriter automatically matches the shared KTGL parallel-inflate batching stub at `main+0xa5cba0`). [`shader_seen.tsv`](shader_seen.tsv) lists the 322 drawn/dispatched shaders exercised across boot, initial setup, the title screen, opening movies, opening 3D cutscene, and opening playable 3D village gameplay for partial Mac builds (`--seen-shaders`).

## Files and shaders

- Packed from one 21.52 GB [NUP container](../../../docs/development.md#the-packing-script-in-detail) holding the base game `v0` (`1.0.6`, 1,356 RomFS files / 1,384 image entries, 21.45 GB, NACP with 7 languages `en-US`, `ja`, `fr`, `de`, `es`, `it`, `ko`, and icon).
- `shader_split.py` extracts **52,515** distinct NVN2 shaders (`45,415` pixel, `5,093` vertex, `1,907` compute, `70` domain, `25` hull, `5` geometry) in ~26 s (`52,341` from `rdb`, `164` from `main`, `10` from `linkdata`).
- KTGL pre-registers `10,938` shaders via `nvnProgramSetShaders` at boot (100% present in `shader_map.tsv`), while `322` unique shaders are actually bound in draws/dispatches through boot, title, setup, opening movies, opening 3D cutscene, and opening playable 3D gameplay. All `324` partial-build shaders (`322` seen + `2` cover pixel shaders) translate and compile cleanly on chain `db333cfca3b9` (macOS 27.3 / Xcode 27.3 Metal `32023.928`, 0 translation failures, 0 Metal compile failures, 0 undecoded bindings).
- Initial system save data (`UserData`, 10 KB) commits cleanly at boot (`save commit #1`).

## Performance

The in-game **Graphics → Frame Rate** setting defaults to **Variable** (native unlocked 60 fps mode, no frame-rate patch needed); prerendered 1080p VP9 movies pace at 30 fps.

Measured on Apple M6 (16 GB unified memory, macOS 27.3, chain `db333cfca3b9`, headless Mac development host, partial 324-shader library, MetalFX temporal scaler standing in for `1920x1080` NVN2 DLSS method 0):

- **Title screen / menus:** **59.5 fps**, frame time `16.74–16.84 ms` p50 / `18.24–18.45 ms` p95, `NVN submit+present` `0.32–0.36 ms` p50, GPU `1.98–2.08 ms` p50, CPU `0.78–0.82 W`, resident `3.03 GB`, GPU allocated `902 MB`.
- **Opening 1080p VP9 movies:** **29.9–30.0 fps**, frame time `33.26–33.33 ms` p50 / `34.30–34.43 ms` p95, GPU `3.44–3.69 ms` p50.
- **Opening real-time 3D village cutscene:** **59.4–59.5 fps**, frame time `16.54–17.02 ms` p50 / `18.27–18.40 ms` p95 / `18.42–18.90 ms` p99, `NVN submit+present` `2.13–2.22 ms` p50, GPU `12.78–13.04 ms` p50, CPU `2.70–2.76 W` (`45.5–46.4 mJ/frame`), resident `6.95–6.99 GB` (flat over 3,000 frames), GPU allocated `3.46–3.47 GB`.
- **Opening playable 3D village gameplay (steady state, 6 windows f4501–f6300):** **59.4–59.5 fps** (`58.9–59.4 fps` while walking, panning camera, and attacking), frame time `16.93–17.01 ms` p50 / `17.95–18.11 ms` p95 / `18.18–18.82 ms` p99, `NVN submit+present` `3.23–3.28 ms` p50, GPU `13.36–13.60 ms` p50 (`14.56–14.83 ms` p95), CPU `4.07–4.23 W` (`68.5–71.2 mJ/frame`), resident `7.12 GB`, GPU allocated `3.58 GB`.

During 3D rendering the host logs one `vertex attribute format 0x15 (8 / 16-bit integer) feeds an integer input of the opposite signedness` CPU conversion fallback; rendering shows no visible corruption.

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac --seen-shaders` unpacks the NUP, rewrites `main`, `subsdk0`, and `sdk`, splits shaders, builds the partial Mac shader library, and builds the Mac host. From a fresh save: press `A` on the title screen, `A` (New Game) → `A` (Perform initial setup: Yes) → `A` (Brightness: Next) → `A` (Advanced Settings: No) → `A` (Difficulty: Wayfarer) → `Left`, `A` ("The game will now begin": Yes). To skip each opening movie or cutscene, press `Plus` twice to open the skip prompt, then `Left`, `A` (Yes) to reach playable 3D gameplay (`L` to move, `R` for camera, `Y`/`X` to attack).

## Open

- **Extended gameplay and shaders:** only boot, initial setup, title screen, opening movies, opening 3D village cutscene, and opening playable 3D village movement/attacks were exercised (`322` drawn shaders compiled out of `52,515` in `shader_map.tsv`); large-scale battles, later chapters, save-reload after chapter progress, and a full shader library build remain untested.
- **Final app bundles and iOS:** final Mac `.app` / iOS `.ipa` builds were skipped per request; iPhone/iPad runs have not been validated (Mac resident memory reaches `7.12 GB` in the opening village).
