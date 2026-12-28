# Kingdom Come: Deliverance - Royal Edition

Switch, `0100650018FE0000`, update v131072 (1.9.6H), CryEngine (Saber Interactive Switch port), SDK 14.3.0, NVN. Tested in English on an Apple M6 Mac (macOS 27.3).

## Profile

The game requests a 0.10 GiB heap and reserves virtual address regions through alias +7.00 GiB by Skalitz gameplay (reaching +6.10 GiB in the first 15 seconds). The profile reserves 9 GiB for the alias region (`mem_alias 0x240000000`, `mem_reserve 0x268000000`, needing extended VA on iOS), keeps the NPDM's 10 MiB system resource (`sys_resource 0xa00000`), and enables `mem_39bit on` so Mac allocations stay below 2³⁹ (16 GiB alias region below 2³⁹ on the test run). The game calls `nvnDeviceSetDepthMode` with near zero at startup (`depth_mode zero`), and sets `fps_target 60` via the engine-level CryEngine frame limiter (`CRY_MAXFPS` and `CRY_RENDER_PERIOD`) with no code cuts.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). CryEngine's lock-free singly-linked list stores an ABA tag in bits 39..63 (`main+0x91e410`: `mov x9, #0x8000000000`; `main+0x91e418`: `ands x8, x10, #0x7fffffffff`) and dereferences `x8` at `main+0x91e420`. With an unrestricted Mac alias region crossing 2³⁹, `0x803581fc00` masked to `0x3581fc00` and faulted. `mem_39bit on` keeps all guest regions below 2³⁹.
- [Oodle-compressed CryEngine `.pak` archives](../../../docs/reference/shaders.md#cryengines-oodle-compressed-pak-archives-zip-version-64-method-15). Thirty-seven `.pak` archives store Oodle-compressed entries with ZIP `extract_version` 6.4 and compression method 15 (plus empty method-15 placeholders and a local-header case difference on `data/_fastload/startup_graphics.pak`'s `Objects/.../burned_plank_01.cgf`), while the shaders live in `engine/shadercache.pak`, `engine/shadercachestartup.pak` (`CPCK` v10), and `main`. The strict split found 3,016 shaders (1,503 vertex, 1,498 pixel, 13 compute, 2 geometry; 2,991 from `engine`, 25 from `main`) with 0 unreadable files, and all 3,016 compiled for Mac.
- [CryEngine `sys_MaxFPS` and Saber render-thread minimum period](../../../docs/reference/frame-rate.md#cryengines-sys_maxfps-and-sabers-render-thread-minimum-period). Structural discovery in `fps_target.py` locates both `sys_MaxFPS` (`main+0x56fd1c8` on v131072, `main+0x5714048` on v0) and the render thread's `0.022 s` minimum frame period (`main+0x5704028` on v131072, `main+0x571ae30` on v0), letting `hle_fpslock.c` drive both from `fps_target` / `DM_FPS_TARGET` without code cuts or `.pak` edits.
- [Unsubmitted `nvnCommandBufferFenceSync` wait semantics](../../../docs/reference/nvn-objects.md#a-sync-fenced-in-an-unsubmitted-command-buffer-fails-nvnsyncwait). CryEngine's `CDeviceBufferManager` / `SBufferPool` fences its 4-frame dynamic vertex/index/uniform ring via `nvnCommandBufferFenceSync` and polls `nvnSyncWait` before submitting the command buffer; returning `NVN_SYNC_WAIT_RESULT_FAILED` instead of `ALREADY_SIGNALED` stops early dynamic-buffer reuse (26/31 corrupted main-menu frames → 0/31 at 60 fps on Apple M6; issue #4278).
- [Packaged sRGB / linear twin sharing](../../../docs/reference/nvn-objects.md#packaged-srgb--linear-twins-kept-stale-contents-after-a-gpu-copy-into-their-storage). Terrain tiles around Skalitz alias each BC1 256×256 storage as `RGBA_DXT1` (`0x42`, filled by `CopyBufferToTexture`) and `RGBA_DXT1_SRGB` (`0x46`, sampled by terrain shaders); sharing one `NvPkg` across sRGB / linear twins via a pixel-format view eliminates stale pre-copy tile contents ([#4567](https://github.com/seedds/nxnative/issues/4567)).

## Mac gameplay

On a fresh save in the windowed Mac host (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`), the intro cinematic (`NintendoSDK_movie` in `subsdk0`) decoded video and audio cleanly. Pressing A reached the 3D Skalitz main menu. Selecting New Game → Normal Mode played the opening cutscene, which skipped with held B into Henry's house. Completing Mother's opening dialogue (two choices, then `(End dialog)`) entered first-person gameplay with firelight, steam, HUD, and sunlit exterior through the window. Moving the right stick (`RRight`) turned the camera smoothly from `E / SE / S` to `S / SW / W`.

In Skalitz opening gameplay on Apple M6 (macOS 27.3), the game held its native **30.0 fps** cap (`Config/nx.cfg` sets `sys_maxFPS=30`) with median frame time **33.30–33.34 ms** (p95 33.62–34.40 ms, p99 33.99–35.20 ms), NVN submit+present p50 **2.69–3.10 ms**, and GPU p50 **7.67–8.92 ms**. Resident memory stayed flat from frame 21,000 (4,669 MB resident, 1,583 MB GPU) through frame 72,300 (4,705 MB resident, 1,608 MB GPU). No missing shaders were logged; `pso_manifest.tsv.gz` seeds the 765 pipelines captured across boot, menu, cutscene, dialogue, and Skalitz gameplay.

## Frame rate

Two independent limits cap the stock game to 30 fps while NVN already presents at interval 1 (the game never calls `nvnWindowSetPresentInterval`):

- `Config/nx.cfg` (inside Oodle-compressed `engine/engine.pak`) sets CryEngine's integer CVar `sys_MaxFPS` to `30` (read every frame by `CSystem::LimitFps` at `main+0x1d202a8` and by gameplay scalers such as `wh_pl_FastTravelVirtualFramerate`; also temporarily set to `30` during sequences).
- Saber's NVN renderer constructor (`main+0x1aa097c`, `g_renderer+0xa78`) initializes a `0.022 s` (`22 ms`, ~45.45 fps) minimum frame period that the render thread checks against elapsed time (`main+0x1aa52b8`) and sleeps out via `nn::os::SleepThread`.

The rewriter (`dm/tools/fps_target.py` `find_cryengine_fps`) locates both static `.bss` globals structurally without build IDs or code cuts (`CRY_MAXFPS` via `IConsole::Register("sys_MaxFPS", &var, ...)` and `CRY_RENDER_PERIOD` via the `nn::os::SleepThread` wait): `main+0x56fd1c8` / `main+0x5704028` on v131072 (`1.9.6H`) and `main+0x5714048` / `main+0x571ae30` on base `v0` (checked offline). With `fps_target 60` (`DM_FPS_TARGET=30` or `0` reverts to 30 fps), `hle_fpslock.c` writes `sys_MaxFPS` to `target` and caps the render-thread period to `ms_want(target) * 1e-3f` (`0.01617 s` at 60 fps; stock `0.022 s` stays untouched at 30 fps).

Measured on Apple M6 (macOS 27.3, windowed Mac host with Metal HUD and audio) on the same Skalitz gameplay save (15.0 s steady window after identical `LUp~2.0` walk and `RRight~0.8` camera pan):

| Mode | FPS | `@frame_ms` p50 / p95 / p99 / max | `@display_ms` p50 / p99 / max | `@nvn_ms` p50 | `@gpu_ms` p50 / p95 |
|---|---:|---|---|---|---|
| Default (`fps_target 60`) | **60.01** (901 frames) | **16.66 / 16.81 / 16.88 / 17.12 ms** | **16.67 / 16.67 / 16.67 ms** | 1.93 ms | 6.73 / 10.01 ms |
| Stock (`DM_FPS_TARGET=0`) | **30.02** (450 frames) | 33.32 / 33.61 / 34.20 / 56.50 ms | 33.32 / 34.18 / 56.50 ms | 1.96 ms | 7.37 / 11.18 ms |
| Launcher 30 (`DM_FPS_TARGET=30`) | **30.02** (450 frames) | 33.31 / 33.70 / 34.71 / 39.42 ms | 33.33 / 33.33 / 33.33 ms | 2.04 ms | 7.79 / 11.40 ms |

Speed checks confirmed 1.0× timing: identical `LUp~2.0` walk and `RRight~0.8` camera pan reached the same position and compass heading (`S / SW / W`) at both 30 and 60 fps, and on a fresh save the 30 fps opening movie (`NintendoSDK_movie`) delivered `20.00 s of pictures in 20.00 s` at 60 fps vs `20.00 s in 20.01 s` at stock 30 fps with matching frames at matching timestamps. No missing shaders and no new `[RED]` lines were logged.

## Open

- The host logged one unimplemented NVN call in gameplay: [`nvnCommandBufferSetConservativeRasterDilate`](../../../docs/reference/rendering.md#conservative-rasterization-remains-unimplemented) (the same CryEngine call seen on Crysis 1–3 Remastered). It did not block or visibly affect opening gameplay.
- Later areas outside Henry's house, extended play, and iOS remain untested.
