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

Measured during matched unperturbed windowed runs (`fps_run.log` baseline on chain `0c0b849997aa` vs `fps_opt.log` on chain `b7391fce6695`, no screenshot writes, Apple M6 `Mac18,5` 16 GB, macOS `27.3.1`, Xcode `27.3` build `27C47`):

| Scene (300-frame windows) | Settled FPS | Frame time p50 / p95 / p99 | GPU p50 / p95 | Attachment load / store (load-all store-all passes) | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Baseline — Arena flyover (frames `301–900`) | 60.0 | 16.67 / 16.93–16.96 / 17.35–17.61 ms | 5.93–6.37 / 7.44–9.23 ms | 171 / 297 MB (15 passes) | 145–153%, 8.83–9.16 W |
| Optimized — Arena flyover (frames `301–900`) | 60.0 | 16.67 / 16.92–17.07 / 17.27–17.75 ms | 6.08–6.67 / 9.21–10.04 ms | 120 / 283 MB (11 passes) | 49–58%, 0.90–1.10 W |
| Baseline — Grip tutorial & `L + R` → Practice (frames `1,201–2,400`) | 60.0 | 16.66–16.67 / 16.88–16.93 / 17.06–17.24 ms | 6.39–6.66 / 9.36–10.14 ms | 259 / 413–415 MB (18 passes) | 153–155%, 8.99–9.16 W |
| Optimized — Grip tutorial & `L + R` → Practice (frames `1,201–2,400`) | 60.0 | 16.66–16.67 / 16.93–16.98 / 17.16–17.32 ms | 6.62–6.63 / 10.00–10.22 ms | 208 / 399–401 MB (14 passes) | 58–59%, 1.08–1.15 W |

### Found on this game

- [Tight empty `TryReceive[Light]MessageQueue` spin loops](../../../docs/reference/threads.md#tight-empty-tryreceivelightmessagequeue-spin-loops) (resolved): `game::ControllerModule` (priority `59`, core `2`, `sead::DelegateThread` in non-blocking mode, `main+0x523a00` → `main+0x2bcc70`) busy-polled `nn::os::TryReceiveLightMessageQueue` (`sdk+0x1468e0`) with no SVCs at `997–998 ms/s`; `dm_mq_poll` reduced the thread to `16–17 ms/s` (−98.3%), total process CPU `153–155% → 58–59%` (−62%), CPU energy `8.99–9.16 → 1.08–1.15 W` (−87.6%), and replay CPU cycles `5.55–5.87M → 5.14–5.46M` (−7.0% to −8.2%).
- [Compute dispatches between the draws of a pass run ahead of it](../../../docs/reference/rendering.md#compute-dispatches-between-the-draws-of-a-pass-run-ahead-of-it) (resolved): allowing `OP_RENDER_COND` (`SetRenderEnable` / `SetRenderEnableConditional`) in `cs_hoist_try` hoists 2 particle compute dispatches (`c59ebd0de70e17a4_b`) per frame ahead of the `2560×1440` `RG11B10Float/Depth32Float` pass (`0 → 600` hoisted / 300 frames), merging `22 + 6` draws into one `28`-draw pass (−28.8 MB load, −14.4 MB store per frame).
- [Unread and fullscreen-triangle attachment load elision](../../../docs/reference/rendering.md#unread-and-fullscreen-triangle-attachment-load-elision) (resolved): extending `pos_expr` in `dmsh_reflect.py` to accept branch-invariant early returns proved `agl_common.sharcb#BAHS@0x380e8` (`efa24c56bd5e6045_b`), eliding `23.4 MB/frame` of dead attachment loads across the `2560×1440`, `1280×720`, and `640×360` depth-copy passes.

### Notes and remaining validation

- **Joy-Con 2 mouse controls:** the game calls `SetSupportedNpadStyleSet(0x1000)` (Joy-Con 2 Dual only) and reads `nn::hid::*Jcms*` optical mouse sensors for dual-wheelchair movement. Pressing `L + R` on a standard keyboard/controller advances past the grip screen to the Practice surface-placement prompt; full dual-mouse rolling gameplay requires physical Joy-Con 2 controllers (`DM_SW2=1`, untested here).
- **Inline Joy-Con 2 glyphs:** tutorial prompts referencing Joy-Con 2 icons render as fallback circles (`OO`) in the stand-in `nintendo_ext.ttf`.
- Gameplay past the Practice surface-placement prompt with physical Joy-Con 2 controllers, matches/minigames, online modes, final Mac `.app` and iOS `.ipa` builds, and iPhone/iPad runtime remain untested.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) on the NUP folder with `--platform mac`, then launch the `dmhost` command it prints (add `DM_SW2=1` when pairing physical Joy-Con 2 controllers).
