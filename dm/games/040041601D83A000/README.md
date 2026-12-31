# Drag x Drive (`040041601D83A000`)

The [profile](game.tsv) registers Switch 2 update `v196608` (`Drag x Drive [040041601D83A000][v196608].nup`, no control metadata so `v196608` is used as the display version; RomFS carries `GameData/GameDataList.Product.121.revision.txt`). The game uses Nintendo EPD's engine (`sead` / `agl` / `gsys`, Phive, Havok, Pia, `NintendoSDK_movie`, `SMAA_For_NDSR`), Nintendo SDK `20.5.6` (`Ounce`), and NVN2, with modules `main` and `sdk`. The shared rewriter and host run `main` and `sdk` with no game-specific patches.

## Address space and shaders

The NPDM declares `0 MB` of system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and `nninitStartup` calls `SetHeapSize 0x23c000000` (`9,152 MiB`, the Switch 2's `9 GiB` application pool minus `64 MiB`), matching `app_pool 0x240000000`, `mem_reserve 0x270000000`, `mem_alias 0x10000000`, and `mem_stack 0x10000000`. The game uses the default GL depth mode (`near=-w`), requiring no `depth_mode` override.

RomFS holds `772` files (`1.36 GB`). `shader_split.py` extracts **6,038** shader stages (`4,521` pixel, `1,133` vertex, `230` compute, `118` mesh, `36` task; `1,413` variation pairs) from `Lib/` (`4,435`), `Model/` (`803`), `Effect/` (`541`), `Shader/` (`138`), `UI/` (`81`), and `main` (`40`). All **6,038 of 6,038** stages translated and compiled for Mac on chain `0c0b849997aa` (Apple metal `32023.928`, Xcode `27.3` build `27C47`) with **0 failures** (`5,656` pairs prebuilt: `5,466` bases built, `190` left to draws, `0` failed in `51.5 s`). All `456` entries in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (`400` render, `4` compute, `52` mesh) prewarmed in `3.1 s` with **0 failures**, and `0` new `pso_user.tsv` entries were recorded across the Mac runs.

## Mac verification

On 2026-12-31, windowed development runs (`DM_WINDOW=1 DM_AUDIO=1 DM_FOCUS_KEEP=1 DM_METAL_HUD=1`) on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3.1`, Xcode `27.3` build `27C47`, chain `0c0b849997aa`) booted cleanly from a fresh save through the title screen, 3D arena flyover, opening Joy-Con 2 grip tutorial, `L + R` confirmation, and Practice surface-placement prompt:

- Native `3840 × 2160` swapchain (`present interval 1`, `gs: graphics frame length mode 2` = 60 fps) with sharp 3D arena lighting, shadows, effects, and UI.
- Zero `[RED]` lines, zero `UNIMPL` lines, and zero missing shaders across `2,400+` frames.
- Audio ran 8-channel guest `AudioRenderer` mixed to stereo at `48 kHz` across `8,000` device callbacks with **0 underruns** (`0.0 ms` zero-padded).
- Resident memory stabilized at `3,744–3,853 MiB` (`1,442–1,544 MiB` GPU allocated) over `2,400` frames with no growth.

### Frame rate

The game runs natively at `60 fps` (`present interval 1`), requiring no frame-rate patch.

Measured during the unperturbed windowed run (`fps_run.log`, no screenshot writes, Apple M6 `Mac18,5` 16 GB, macOS `27.3.1`, Xcode `27.3` build `27C47`, chain `0c0b849997aa`):

| Scene (300-frame windows) | Settled FPS | Frame time p50 / p95 / p99 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Arena flyover (frames `301–900`) | 60.0 | 16.67 / 16.93–16.96 / 17.35–17.61 ms | 0.73–1.27 / 1.34–1.80 ms | 5.93–6.37 / 7.44–9.23 ms | 145–153%, 8.83–9.16 W |
| Grip tutorial & `L + R` → Practice (frames `1,201–2,400`) | 60.0 | 16.66–16.67 / 16.88–16.93 / 17.06–17.24 ms | 1.32–1.40 / 1.81–1.89 ms | 6.39–6.66 / 9.36–10.14 ms | 153–155%, 8.99–9.16 W |

### Notes and remaining validation

- **Joy-Con 2 mouse controls:** the game calls `SetSupportedNpadStyleSet(0x1000)` (Joy-Con 2 Dual only) and reads `nn::hid::*Jcms*` optical mouse sensors for dual-wheelchair movement. Pressing `L + R` on a standard keyboard/controller advances past the grip screen to the Practice surface-placement prompt; full dual-mouse rolling gameplay requires physical Joy-Con 2 controllers (`DM_SW2=1`, untested here).
- **Controller polling thread CPU use:** `game::ControllerModule` (priority `59`, core `2`) runs `sead::DelegateThread` in non-blocking `TryReceiveLightMessageQueue` mode (`main+0x523a00` → `main+0x2bcc70`), busy-polling an internal counter without sleeping (`~992 ms/s` on one performance core, accounting for most of the `145–155%` process CPU and `~9 W` CPU energy).
- **Inline Joy-Con 2 glyphs:** tutorial prompts referencing Joy-Con 2 icons render as fallback circles (`OO`) in the stand-in `nintendo_ext.ttf`.
- Gameplay past the Practice surface-placement prompt with physical Joy-Con 2 controllers, matches/minigames, online modes, final Mac `.app` and iOS `.ipa` builds, and iPhone/iPad runtime remain untested.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) on the NUP folder with `--platform mac`, then launch the `dmhost` command it prints (add `DM_SW2=1` when pairing physical Joy-Con 2 controllers).
