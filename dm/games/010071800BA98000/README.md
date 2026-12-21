# Darksiders II Deathinitive Edition (`010071800BA98000`)

Base release 1.0.0 (`v0`), SDK 8.2.0. Vigil Games / Gunfire Games' engine (`OblivionGame`, Havok, Wwise) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac with a 60 fps target: intro logo movies, title screen, Autosave prompt, New Game options, opening parchment movie (`c_01.mp4`), 3D Veil intro cutscene, active playable control of Death on Despair in the icy Veil (riding, camera, scythe combat, autosave), and the 3D Continue main menu. iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: no virtual address memory; `nninitStartup` sets a heap of 3.14 GB in the 3.25 GB heap region |
| `depth_mode zero` | `game.tsv` | the game sets `NVN_DEPTH_MODE_NEAR_IS_ZERO` at boot; offline pipeline bases use `main0_z` |
| `pad_layout full` | `game.tsv` | a 3D action-adventure game: left stick moves/rides, right stick turns the camera; `main` does not import `GetTouchScreenState` |
| `present_interval display`, `fps_target 60` | `game.tsv` | the swap chain initializes with NVN present interval 2 (30 fps), while the engine updates from elapsed time; display pacing runs cleanly at 60 fps at 1× speed |

No host changes or game-specific rewriter patches are needed. The shared SDK address-region cuts (`dm/tools/sdk_patches.py`) match automatically on `sdk` build `3ae34e68…`.

## Files and shaders

- RomFS: 32 files, 13.76 GB (`media/media.upak` 6.78 GB, `media/maps.upak` 2.09 GB, `media/anim_streams.upak` 494 MB, 7 Wwise `.pck` banks totaling 4.64 GB, 12 `.mp4` movies + 5 `.sub` files, and `/darksiders2.nsl` 118 MB). `romfs_marker` is `media/media.upak`.
- 2,724 shaders (1,526 vertex, 1,198 pixel, 0 compute; 1,852 variation pairs), all extracted from GLSLC outputs inside `/darksiders2.nsl`. All 2,724 compiled cleanly for macOS (0 failures, 0 undecoded bindings, 0 runtime driver-bank reads, 0 lost-without-failing).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 181 rows) plus the 1,852 variation pairs prebuilt cleanly with 0 failures and 0 runtime pipeline base compiles across boot, movies, menus, opening cutscene, and Veil gameplay; 0 missing shaders (`DM_NVN_SHDUMP` empty).

## Display, input and movies

- The swap chain initializes at 1600×900 (`format 0x25`, 3 active textures, upper-left origin, near=0 depth). Screenshots during testing were taken with `DM_NVN_SHOT_OUT=1280x720`.
- Intro logos and the opening lore movie (`c_01.mp4`) decode H.264 1920×1080 and 48 kHz stereo AAC through `NintendoSDK_movie` (`subsdk0`). Wwise opens 6-channel surround audio (`audio #0`, 0 underruns across 22,000 callbacks).
- Controller-only input (`FullKey`, `JoyDual`, `Handheld` + vibration); `main` does not import touch, motion (`GetSixAxisSensor*`), mouse, or keyboard APIs.

## Frame rate

- The Switch build requests NVN present interval `2` (30 fps) at `WindowInitialize` and leaves it at `2`.
- The engine is delta-time driven (`nn::os::GetSystemTick` / `GetSystemTickFrequency`). [Display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) runs the game at 60 fps; use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for native 30 fps.
- **Measured on Apple M6 (headless, 1.0.0, `v0`; concurrent background shader compile on the host during testing):**
  - Native 30 fps (`DM_PRESENT_INTERVAL=game`): **29.7–29.9 fps** on the 3D Veil main menu and opening cutscene (frame time p50 **33.33–33.44 ms**, p95 **33.53–35.85 ms**, GPU p50 **5.76–6.55 ms**, p95 **7.55–10.02 ms**).
  - 60 fps profile (`present_interval display`, `fps_target 60`): **59.0–59.8 fps** in active playable control in the Veil on Despair (frame time p50 **16.68–16.69 ms**, p95 **18.05–19.09 ms**, GPU p50 **7.41–7.55 ms**, p95 **9.55–10.08 ms**), and **59.4–60.0 fps** across the 3D main menu and Veil cutscene (frame time p50 **16.66–16.76 ms**, p95 **17.48–18.53 ms**, GPU p50 **4.69–6.43 ms**).
  - Speed check: matched 52 s runs from the Veil autosave at native 30 fps vs. 60 fps hit the exact same 3D main menu camera pan frames at 2× frame count (30 fps frames 1150 / 1370 / 1450 matched 60 fps frames 2300 / 2740 / 2900), confirming 1× real-time speed.
- Memory on Mac: flat at **1,770–1,867 MB** resident and **1,098–1,143 MB** Metal GPU allocations once the 3D Veil level loads.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From a fresh save into playable Death on Despair in the Veil: `DM_KEYS="8:Plus,10:A,12:Plus,14:A,18:A,22:A,26:A,30:A,35:A,36:A,43:A,44:A,48:A,49:A"` skips the intro logos and `c_01.mp4` (skip prompts require two `A` presses), starts New Game, and reaches playable control with an autosave (`darksiders2.bin`) around 98 s.
- Left stick moves/rides, right stick rotates the camera, `Y` swings scythes, `B` jumps/spurs, `L+R` summons/banishes Despair, `Plus` pauses.

## Testing

- 2026-12-22, Mac (Apple M6, headless), 1.0.0 (`v0`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 38 files (14.2 GB), rewrote `main`, `subsdk0` and `sdk`, split and compiled 2,724 of 2,724 shaders (0 failures, 0 lost-without-failing), and prebuilt all 1,852 shader pairs plus 181 `pso_manifest.tsv.gz` pipelines with 0 failures.
  - Verified boot through intro movies, title screen, New Game setup, opening lore movie, Veil cutscene, active playable control of Death on Despair (riding, scythe swings, autosave), and Continue main menu at both native 30 fps and 60 fps display pacing: 0 `[RED]` lines, 0 missing shaders, 0 runtime pipeline base compiles, 0 audio underruns across 22,000 callbacks, and flat memory (~1.77–1.87 GB resident / ~1.10–1.14 GB GPU).

## Open

- Final Mac `.app` (`--platform mac-app`) and iOS `.ipa` (`--platform ios`) builds were skipped as requested; iOS is untested.
- Gameplay beyond the opening Veil area (dismounted dungeon combat, Crowfather boss, Forge Lands, inventory/skill menus, audible speaker check) has not been tested.
