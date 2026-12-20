# FATAL FRAME II: Crimson Butterfly REMAKE (`04005550254B8000`)

A Switch 2 game: update `1.04.00` (`v524288`), SDK `20.5.14` built for the Switch 2 (`Ounce`), NVN2. Koei Tecmo's Katana Engine / KTGL with DLSS and WebM movies (`NintendoSDK_movie`). Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`; `subsdk1` (CUDA) and `subsdk2` (DLSS) are not loaded. It boots and plays on the Mac development host through first-run setup, the 3D title screen, main menu, opening forest cutscene, and opening 3D forest path with no game-specific patches. Final Mac `.app` / iOS `.ipa` builds and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool (`Ounce`); the NPDM declares 0 MB system resource (no virtual address memory), and the game sets an 8.85 GB heap |
| `modules main subsdk0 sdk` | `game.tsv` | `subsdk0` is `NintendoSDK_movie`; `subsdk1` (CUDA) and `subsdk2` (DLSS) are unused and not loaded |
| `pad_layout full` | `game.tsv` | right stick controls the camera |
| `romfs_marker fdata_package/root.rdb`, `zip_store .fdata:.file:.rdb:.rdx:.bin:.webm:.metallib` | `game.tsv` | KTGL RDB under `fdata_package/`, loose `/shader/*.file` (`IDRK`) and `.cso`, and 221 `/video/*.webm` files |
| `shader_groups /shader/=shader /fdata_package/=rdb` | `game.tsv` | shaders split from `/fdata_package/` (`118,412`), `/shader/` (`36,852`), and `main` (`177`) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

[`shader_seen.tsv`](shader_seen.tsv) lists the 349 drawn/dispatched shaders exercised across boot, first-run setup, the 3D title screen, opening forest cutscene, and opening playable forest path for partial Mac builds (`--seen-shaders`).

## Files and shaders

- Packed from one 27.2 GB [NUP container](../../../docs/development.md#the-packing-script-in-detail) holding the base game, update `v524288` (`1.04.00`, 10,787 RomFS files, 27.09 GB), and 4 licence-only DLCs (`04005550254B9014`, `04005550254B901E`, `04005550254B9028`, `04005550254B906E`).
- `shader_split.py` extracts **155,441** distinct NVN2 shaders (`122,431` pixel, `19,535` vertex, `6,416` compute, `6,163` domain, `880` hull, `16` geometry) in ~41 s (`118,412` from `fdata_package/`, `36,852` from `shader/`, `177` from `main`).
- KTGL calls `nvnProgramSetShaders` up front for 23,150 shaders at boot (100% present in `shader_map.tsv`), while only 349 unique shaders are actually bound in draws/dispatches through boot, title, opening cutscene, and opening forest gameplay. All 351 partial-build shaders (`349` seen + `2` cover pixel shaders) translate and compile cleanly on chain `7b3f95b52651` (macOS 27.3 / Xcode 27.3 Metal `32023.928`, 0 translation failures, 0 Metal compile failures, 0 undecoded bindings).
- Saves commit under `SYSTEMSAVEDATA00` and reload cleanly past first-run setup directly to the 3D title screen.

## Performance

Measured on Apple M6 (16 GB unified memory, macOS 27.3, chain `7b3f95b52651`, headless Mac development host, partial 349-shader library, MetalFX temporal scaler standing in for `1920x1080` NVN2 DLSS method 0):

- **3D title screen / main menu** (frames 900–3000): locked **29.9 fps** (native 30 fps), frame time `33.42–33.71 ms` p50 / `34.44–34.77 ms` p95, `NVN submit+present` `2.17–2.31 ms` p50, GPU `9.94–10.41 ms` p50, resident `5.40–5.45 GB`, GPU allocated `1.68–1.71 GB`.
- **Opening forest cutscene & playable 3D forest path** (frames 4500–8100): locked **29.9 fps** (native 30 fps), frame time `33.34–33.67 ms` p50 / `34.34–34.61 ms` p95 / `34.94–36.72 ms` p99, `NVN submit+present` `2.63–2.85 ms` p50 (`3.04–3.19 ms` p95), GPU `11.00–12.01 ms` p50 (`12.34–14.30 ms` p95), CPU `2.20–2.69 W` (`73.5–90.0 mJ/frame`), resident `6.83–6.89 GB`, GPU allocated `2.83 GB` (flat over 3,000+ frames).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac --seen-shaders` unpacks the NUP, rewrites `main`, `subsdk0`, and `sdk`, splits shaders, builds the partial Mac shader library, and builds the Mac host. On a fresh save, confirm the autosave notice (`A`), brightness screen (`A`, then `A` on the confirmation dialog) to reach the 3D title screen, press `A` for the main menu, `A` (New Game) → `A` (Normal) → `A` (Okay) to enter the opening forest cutscene, and hold `Plus` to skip into playable 3D movement (`L` to walk, `R` for camera).

## Open

- **Extended gameplay and shaders:** only boot, first-run setup, the 3D title screen, opening forest cutscene, and opening forest path were exercised (349 drawn shaders compiled out of 155,441 in `shader_map.tsv`); later areas, Camera Obscura combat, and a full shader library build remain untested.
- **Final app bundles and iOS:** final Mac `.app` / iOS `.ipa` builds were skipped per request; iPhone/iPad runs have not been validated (Mac resident memory reaches `6.89 GB` in the opening forest).

## Found on this game

- [NVN2 DLSS builder getters (`nvnDlssNetworkBuilderGetMethod` and `nvnDlssNetworkBuilderGetFlags`)](../../../docs/reference/nvn-objects.md#nvn2-dlss-builder-getters-nvndlssnetworkbuildergetmethod-and-nvndlssnetworkbuildergetflags): `[RED] NVN unimplemented function called` at boot before DLSS network initialization.
