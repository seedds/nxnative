# Hyperdimension Neptunia Unlimited (`01005A901EE3E000`)

The [profile](game.tsv) registers Switch update `1.03` (`v196608`, Japanese release, language `ja` only) over the base NSP (`v0`). It runs Unity `6000.3.13f1` IL2CPP with CRIWARE, FMOD, `NintendoSDK_movie`, Nintendo SDK `21.4.4`, and NVN.

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie`.
- **Virtual address memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1000000`)**: `main.npdm` declares `16 MiB` of system resource and Unity allocates through SDK address regions. Under the compact iOS-sized `4.38 GB` alias region (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`), allocations reached `+2.75 GB` (`2.01 GB` mapped out of the `3.21 GB` application pool) in the opening Chapter 0 aerial battle, leaving `1.63 GB` of alias headroom. The rewriter automatically matches SDK 21's `AddressRegionManager` 62 MB node-area cut. During `main` rewrite, the optional `ALLOC_BUCKET` matcher leaves Unity's bucket allocator untouched because Unity 6000.3 does not load the name directly into `x1`; the opening fits comfortably without that cut.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` (`DM_PSO_PREBUILD_DEPTH=zero` for offline pipeline bases).
- **60 fps target (`fps_target 60`)**: native Switch pacing runs the title screen and menus at `60 fps` (`present interval 1`) and switches to `30 fps` (`Application.targetFrameRate = 30`, `vSyncCount = 2`) for New Game cutscenes and 3D gameplay. The host's Unity internal-call matcher (`unity_fps.py`) automatically locates `Application.targetFrameRate` and `QualitySettings.vSyncCount` / NVN vblank wait and switches them (`30 → 60`, `2 → 1`) for locked `60 fps` 3D gameplay.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- `shader_split.py` found `36,602` stages (`16,625` vertex, `16,629` pixel, `3,345` compute, `3` geometry; `36,591` from Unity assets/bundles under `Data/` and `11` GLSLC outputs in `main`). All `36,602` translated and compiled cleanly for the Mac development host with shader chain `266fe5e2ddd4` (`0` failures, `0` undecoded bindings, `0` lost without failing).
- `pso_manifest.tsv.gz` holds `1,596` prewarm pipeline entries from `1.03` inbox captures; offline prebuild compiled `16,609` shader-pair bases (`13` left to draws) and all `1,596` prewarm entries (`881` render / `773` bases, `715` compute) with `0` failures. Only `1` new pipeline row was recorded in `pso_user.tsv` across both Mac runs.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` window drawable, `1920 × 1080` NVN swapchain) with `DM_LANG=ja DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`:

- **Run 1 (native pacing, fresh save, 20,400+ frames)**: booted cleanly through the first-launch v1.01–1.03 update notices, opening movie, title screen (`New Game`, `Heartful Photo Mode`, `Config`), Chapter 0 Gamindustri map narration, real-time 3D space opening cutscene (White Heart and planetary effects), and into the live 3D aerial tutorial battle (Purple Heart vs. UFO boss). Verified ascend (`B`) and descend (`A`) flight controls (both 1-second tutorial checks completed), `3` atomic transactional save commits (`REBOOT:` writing `GAMEAUTO000`, `INFOLIST`, `SYSAUTO000`), `96,000` audio callbacks (`0` underruns, `0.0 ms` zero-padded), `0` host/game `[RED]` lines, `0` `UNIMPL` calls, and clean `SIGTERM` graceful exit (`rc=0`, `0.003 s`).
- **Run 2 (`DM_FPS_TARGET=60`, save reload, 20,400+ frames)**: reloaded `REBOOT:` save data (skipping first-run update notices), opened **Continue** showing the Chapter 0 autosave slot (`Lv 1`, `AUTO`), confirmed load straight into the Chapter 0 aerial tutorial battle, dismissed the aerial battle help dialog (`B`), and verified live 60 fps flight controls. `0` `[RED]` lines, `0` `UNIMPL` calls, `70,000` audio callbacks (`0` underruns during active windowed play; `4` underruns / `10.0 ms` zero-padded during one host window-covered display-link transition at frame `19,416`), clean `SIGTERM` graceful exit (`rc=0`, `0.008 s`).
- Resident memory stayed flat during 60 fps 3D aerial battle: `2,659 MB` resident (`286 MB` GPU allocated) at frame `15,000`, `2,661 MB` (`293 MB` GPU) at frame `18,000`, `2,670 MB` (`297 MB` GPU) at frame `19,800`, and `2,669 MB` (`297 MB` GPU) at frame `20,400`.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On a fresh save, dismiss the three update notices (`A`), skip the opening movie (`A`), select **New Game** (`A`) to enter Chapter 0, and use `L` / `B` / `A` in the aerial tutorial battle. On reload, skip the intro movie (`A`), select **Continue** (`A`), pick the autosave slot (`A`), and press `Left`, `A` to confirm loading.

## Frame rate

The game runs at `60 fps` natively on the title screen and menus (`present interval 1`) and at `30 fps` natively during cutscenes and 3D gameplay (`Application.targetFrameRate = 30`, `vSyncCount = 2`), or locked `60 fps` throughout with `fps_target 60`. Measured windowed on an Apple M6 Mac (`1280 × 720` drawable, `1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Mode / Scene | Frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Native — Title screen | 10,800–11,100 (600 frames) | 60.0 | 16.66–16.67 / 16.93–16.97 | 0.75–0.76 / 0.76–0.79 |
| Native 30 fps — 3D opening cutscene | 16,200–17,100 (1,200 frames) | 30.0 | 33.27–33.33 / 35.75–35.91 | 5.54–6.28 / 6.44–7.62 |
| Native 30 fps — Chapter 0 aerial battle | 18,600–20,400 (1,800 frames) | 30.0 | 33.31–33.35 / 33.97–35.53 | 3.60–3.72 / 3.98–4.66 |
| `fps_target 60` — Title / load menu | 9,000–10,800 (1,800 frames) | 59.6–60.0 | 16.66–16.67 / 16.79–17.02 | 0.76–0.87 / 0.84–0.92 |
| `fps_target 60` — Chapter 0 aerial battle | 15,300–20,400 (settled windows) | 59.6–60.0 | 16.64–16.67 / 16.82–17.16 | 2.78–4.81 / 4.85–6.50 |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Later chapters, melee/skill combat, Live2D story events, Heartful Photo Mode, longer 60 fps speed/physics checks beyond the opening battle, standalone base (`v0`), and iOS runtime remain unverified.
