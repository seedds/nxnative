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
| `fps_target 60` | `game.tsv` | selects Katana Engine's native 60 fps `MaxFPSType` enum via [Katana Engine's native `MaxFPSType` enum (`FPS_MODE_U8`)](../../../docs/reference/frame-rate.md#katana-engines-native-maxfpstype-enum-fps_mode_u8) (`DM_FPS_TARGET=30` restores 30 fps) |

[`shader_seen.tsv`](shader_seen.tsv) lists the 349 drawn/dispatched shaders exercised across boot, first-run setup, the 3D title screen, opening forest cutscene, and opening playable forest path for partial Mac builds (`--seen-shaders`).

## Files and shaders

- Packed from one 27.2 GB [NUP container](../../../docs/development.md#the-packing-script-in-detail) holding the base game, update `v524288` (`1.04.00`, 10,787 RomFS files, 27.09 GB), and 4 licence-only DLCs (`04005550254B9014`, `04005550254B901E`, `04005550254B9028`, `04005550254B906E`).
- `shader_split.py` extracts **155,441** distinct NVN2 shaders (`122,431` pixel, `19,535` vertex, `6,416` compute, `6,163` domain, `880` hull, `16` geometry) in ~41 s (`118,412` from `fdata_package/`, `36,852` from `shader/`, `177` from `main`).
- KTGL calls `nvnProgramSetShaders` up front for 23,150 shaders at boot (100% present in `shader_map.tsv`), while only 349 unique shaders are actually bound in draws/dispatches through boot, title, opening cutscene, and opening forest gameplay. All 351 partial-build shaders (`349` seen + `2` cover pixel shaders) translate and compile cleanly on chain `7b3f95b52651` (macOS 27.3 / Xcode 27.3 Metal `32023.928`, 0 translation failures, 0 Metal compile failures, 0 undecoded bindings).
- Saves commit under `SYSTEMSAVEDATA00` and reload cleanly past first-run setup directly to the 3D title screen.

## Frame rate

The Switch 2 build leaves NVN present interval at `1` (60 Hz) but locks Katana Engine's `MaxFPSType` byte enum (`0 = 30`, `1 = 60`, `2 = 120 fps`) to `0` at startup. With `fps_target 60`, `fps_target.py` locates `MaxFPSType` structurally (`FPS_MODE_U8`, zero build IDs or code patches) and the host sets it to `1`, letting `graphics::option::PreBeginRegisterLight`, `CApplication::SetupTimeStep`, and `CFrameSyncTaskNode::Execute` run the game natively at 60 fps with `dt = 1/60` and 1.0× real-time pacing.

Measured on Apple M6 (16 GB unified memory, macOS 27.3, chain `7b3f95b52651`, headless Mac development host, partial 349-shader library, MetalFX temporal scaler standing in for `1920x1080` NVN2 DLSS method 0):

- **3D title screen / main menu (60 fps default):** **59.5 fps**, frame time `16.64–16.86 ms` p50 / `17.63–17.77 ms` p95, `NVN submit+present` `2.10–2.13 ms` p50, GPU `9.83–10.00 ms` p50, CPU `2.51–2.54 W` (`42.1–42.7 mJ/frame`).
- **Opening forest cutscene & playable 3D forest path (60 fps default):** **59.4–59.5 fps** steady-state (`58.2–59.5 fps` while walking/panning), frame time `16.77–16.87 ms` p50 / `17.88–18.32 ms` p95 / `18.38–18.54 ms` p99 steady, `NVN submit+present` `2.44–2.90 ms` p50, GPU `11.38–12.24 ms` p50 (`12.88–14.70 ms` p95), CPU `3.63–4.31 W` (`64.3–72.5 mJ/frame`), resident `6.72–6.73 GB`, GPU allocated `2.76–2.77 GB` (flat; 0 non-shader `[RED]` lines).
- **30 fps fallback (`DM_FPS_TARGET=30` / stock):** reverts cleanly to **29.9 fps** (`33.30–33.67 ms` p50 frame time, `9.94–12.01 ms` p50 GPU, `2.17–2.85 ms` p50 submit+present).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac --seen-shaders` unpacks the NUP, rewrites `main`, `subsdk0`, and `sdk`, splits shaders, builds the partial Mac shader library, and builds the Mac host. On a fresh save, confirm the autosave notice (`A`), brightness screen (`A`, then `A` on the confirmation dialog) to reach the 3D title screen, press `A` for the main menu, `A` (New Game) → `A` (Normal) → `A` (Okay) to enter the opening forest cutscene, and hold `Plus` to skip into playable 3D movement (`L` to walk, `R` for camera).

## Open

- **Extended gameplay and shaders:** only boot, first-run setup, the 3D title screen, opening forest cutscene, and opening forest path were exercised (349 drawn shaders compiled out of 155,441 in `shader_map.tsv`); later areas, Camera Obscura combat, and a full shader library build remain untested.
- **Final app bundles and iOS:** final Mac `.app` / iOS `.ipa` builds were skipped per request; iPhone/iPad runs have not been validated (Mac resident memory reaches `6.89 GB` in the opening forest).

## Found on this game

- [NVN2 DLSS builder getters (`nvnDlssNetworkBuilderGetMethod` and `nvnDlssNetworkBuilderGetFlags`)](../../../docs/reference/nvn-objects.md#nvn2-dlss-builder-getters-nvndlssnetworkbuildergetmethod-and-nvndlssnetworkbuildergetflags): `[RED] NVN unimplemented function called` at boot before DLSS network initialization.
- [Katana Engine's native `MaxFPSType` enum (`FPS_MODE_U8`)](../../../docs/reference/frame-rate.md#katana-engines-native-maxfpstype-enum-fps_mode_u8): structural `fps_target.py` finder unlocking native 60 fps (`29.9 → 59.5 fps`, `DM_FPS_TARGET=30` restores 30 fps).
