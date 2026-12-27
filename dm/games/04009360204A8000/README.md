# Wo Long Fallen Dynasty Complete Edition (`04009360204A8000`)

A Switch 2 game: base `1.0.1` (`v0`; title screen displays `Version 1.305`), SDK `21.4.2` built for the Switch 2 (`Ounce`), NVN2. Koei Tecmo / Team Ninja's Katana Engine / KTGL with `NintendoSDK_movie` MP4 cutscenes and `NPLN`. Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`; `subsdk1` (an unused second `NintendoSDK_movie` module imported by nothing) is not loaded. It boots and plays on the Mac development host at **59.5 fps** (`Prioritize FPS`, the game's default) through initial setup, the 3D title screen, opening MP4 movies and in-engine cinematics, character creation, save/reload (`Continue`), and playable 3D Village of Calamity gameplay (movement, right-stick camera, pause/equipment menu, and sword attacks) with no game-specific patches. Final Mac `.app` / iOS `.ipa` builds and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool (`Ounce`); the NPDM declares 0 MB system resource (no virtual address memory), and the game sets an 8.94 GB heap |
| `modules main subsdk0 sdk` | `game.tsv` | `subsdk0` is `NintendoSDK_movie` (19 symbols imported by `main`); `subsdk1` is unused (0 symbols imported) and not loaded |
| `pad_layout full` | `game.tsv` | right stick controls the camera; both triggers and bumpers are used in combat |
| `romfs_marker fdata_package/root.rdb`, `zip_store .fdata:.file:.rdb:.rdx:.bin:.mp4:.metallib` | `game.tsv` | KTGL RDB under `fdata_package/`, loose `/shader/*.file` (`IDRK`) and `.cso`, and 328 `/video/*.mp4` videos |
| `shader_groups /shader/=shader /fdata_package/=rdb` | `game.tsv` | shaders split from `/fdata_package/` (`284,691`), `/shader/` (`20,694`), and `main` (`161`) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

[`shader_seen.tsv`](shader_seen.tsv) lists the 483 drawn/dispatched shaders (including the 2 cover pixel shaders) exercised across boot, initial setup, the 3D title screen, opening MP4 movies, character creation, save reload, and Village of Calamity playable 3D gameplay for partial Mac builds (`--seen-shaders`).

## Files and shaders

- Packed from one 38.52 GB [NUP container](../../../docs/development.md#the-packing-script-in-detail) holding the base game `v0` (`1.0.1`, 15,615 RomFS files / 15,984 image entries, 38.49 GB, NACP with 11 languages `en-US`, `ja`, `fr`, `de`, `es`, `it`, `ru`, `ko`, `zh-Hant`, `zh-Hans`, `pt-BR`, and icon).
- `shader_split.py` extracts **305,546** distinct NVN2 shaders (`263,133` pixel, `31,458` vertex, `5,747` compute, `4,421` domain, `774` hull, `13` geometry; `9.7 GB` in `ps_rdb.bin`) in 3m31s with 710 MB peak memory footprint and 0 swaps (`284,691` from `rdb`, `20,694` from `shader`, `161` from `main`).
- KTGL calls `nvnProgramSetShaders` up front for 19,610 shaders at boot (100% present in `shader_map.tsv`), while 481 unique shaders are actually bound in draws/dispatches across the verified route. All 483 partial-build shaders (`481` seen + `2` cover pixel shaders `0249b21159132c1c` and `04e9c1c9eda194c5`) translate and compile cleanly on chain `1ad2f99c0b86` (macOS 27.3 / Xcode 27.3 Metal `32023.928`, 0 translation failures, 0 Metal compile failures, 0 undecoded bindings).
- Saves commit cleanly during setup and upon entering Village of Calamity (`save commit #1` through `#10`), and reload via `Continue` directly into the Village of Calamity loading screen (`[A] Proceed`) and playable 3D village.

## Frame rate

The game defaults to **Prioritize FPS** (native 60 fps, NVN present interval `1`) and runs at 60 fps without any frame-rate patch.

Measured on Apple M6 (16 GB unified memory, macOS 27.3, chain `1ad2f99c0b86`, headless Mac development host, `3840x2160` swapchain, partial 483-shader library):

- **3D title screen / main menu:** **59.4–59.5 fps**, frame time `16.65–16.73 ms` p50 / `17.68–18.65 ms` p95, `NVN submit+present` `0.62–0.70 ms` p50, GPU `2.87–6.16 ms` p50, CPU `0.81–0.92 W` (`13.6–15.6 mJ/frame`).
- **Opening MP4 movies & in-engine cinematic:** **58.5–59.5 fps**, frame time `16.73–16.85 ms` p50, `NVN submit+present` `0.78–0.92 ms` p50, GPU `3.07–6.08 ms` p50.
- **Character creation (3D):** **59.5 fps**, frame time `16.60–16.86 ms` p50 / `17.23–17.79 ms` p95, `NVN submit+present` `0.85–1.30 ms` p50, GPU `6.02–6.64 ms` p50.
- **Village of Calamity (playable 3D gameplay, standing & post-walk/attack):** **59.5 fps** (`59.1–59.6 fps` across settled 300-frame windows), frame time `16.69–16.90 ms` p50 / `17.95–18.37 ms` p95 (`19.55–20.67 ms` max steady), `NVN submit+present` `2.75–3.91 ms` p50, GPU `9.30–9.88 ms` p50 (`10.22–12.12 ms` p95), CPU `3.76–4.96 W` (`63.3–83.4 mJ/frame`), resident `6.67–7.41 GB`, GPU allocated `3.76–4.16 GB` (flat).

During 3D rendering the host logs two benign `[RED]` notices once per run: `texture type mismatch: shader 19cb3a2c811b3734_b (stage 1) declares slot 9 as Metal type 7, texture ... is type 6 (NVN target 9)` and `vertex attribute format 0x25 feeds an integer input` (CPU conversion fallback); rendering shows no visible corruption.

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac --seen-shaders` unpacks the NUP, rewrites `main`, `subsdk0`, and `sdk`, splits shaders, builds the partial Mac shader library, and builds the Mac host. On a fresh save: confirm the autosave notice (`A`), Language Settings (`A`), Brightness (`A`), Game Mode (`A` on `Prioritize FPS`) to reach the 3D title screen; press `A` → `A` (`NEW GAME`); during each opening movie press `A` then `Plus` to skip; in Character Creation press `A` (`Base`) → `Right` (select `Figure: Type 1`) → `B` → `Up` (`Finalize`) → `A` → `Up` (`Yes`) → `A` to enter Village of Calamity. On subsequent boots, `A` (autosave notice) → `A` (title) → `A` (`CONTINUE`) → `A` (`Proceed`) loads straight into playable 3D Village of Calamity (`L` to move, `R` for camera, `Y`/`X` to attack).

## Open

- **Extended gameplay and shaders:** only boot, initial setup, the 3D title screen, opening MP4 movies, character creation, save/reload, and opening Village of Calamity movement/camera/attack were exercised (`483` shaders compiled out of `305,546` in `shader_map.tsv`); combat encounters, boss fights, later battlefields, DLC chapters, and a full shader library build remain untested.
- **Final app bundles and iOS:** final Mac `.app` / iOS `.ipa` builds were skipped per request; iPhone/iPad runs have not been validated (Mac resident memory reaches `7.41 GB` in Village of Calamity).

## Found on this game

- [Large shader splits exhausting memory in `shader_split.py`](../../../docs/reference/shaders.md#large-shader-splits-exhausting-memory-in-shader_splitpy): Wo Long's 6.13 GB `0x38f972af.fdata` holds 64,284 `IDRK` entries (18.30 GB inflated, 305,546 unique shaders / 9.7 GB `ps_rdb.bin`), which exhausted a 16 GB Mac with >18 GB swap thrashing; disk-backed worker spooling plus parallel `IDRK`/`PDRK` slicing and per-entry deduplication cut peak memory footprint to 710 MB with 0 swaps in 3m31s.
