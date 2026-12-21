# Kingdom Come: Deliverance - Royal Edition

Switch, `0100650018FE0000`, update v131072 (1.9.6H), CryEngine (Saber Interactive Switch port), SDK 14.3.0, NVN. Tested in English on an Apple M6 Mac (macOS 27.3).

## Profile

The game requests a 0.10 GiB heap and reserves virtual address regions through alias +7.00 GiB by Skalitz gameplay (reaching +6.10 GiB in the first 15 seconds). The profile reserves 9 GiB for the alias region (`mem_alias 0x240000000`, `mem_reserve 0x268000000`, needing extended VA on iOS), keeps the NPDM's 10 MiB system resource (`sys_resource 0xa00000`), and enables `mem_39bit on` so Mac allocations stay below 2³⁹ (16 GiB alias region below 2³⁹ on the test run). The game calls `nvnDeviceSetDepthMode` with near zero at startup (`depth_mode zero`). No code patches or frame-rate overrides are used.

## Found on this game

- [Tagged pointers](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb). CryEngine's lock-free singly-linked list stores an ABA tag in bits 39..63 (`main+0x91e410`: `mov x9, #0x8000000000`; `main+0x91e418`: `ands x8, x10, #0x7fffffffff`) and dereferences `x8` at `main+0x91e420`. With an unrestricted Mac alias region crossing 2³⁹, `0x803581fc00` masked to `0x3581fc00` and faulted. `mem_39bit on` keeps all guest regions below 2³⁹.
- [Oodle-compressed CryEngine `.pak` archives](../../../docs/reference/shaders.md#cryengines-oodle-compressed-pak-archives-zip-version-64-method-15). Thirty-seven `.pak` archives store Oodle-compressed entries with ZIP `extract_version` 6.4 and compression method 15 (plus empty method-15 placeholders and a local-header case difference on `data/_fastload/startup_graphics.pak`'s `Objects/.../burned_plank_01.cgf`), while the shaders live in `engine/shadercache.pak`, `engine/shadercachestartup.pak` (`CPCK` v10), and `main`. The strict split found 3,016 shaders (1,503 vertex, 1,498 pixel, 13 compute, 2 geometry; 2,991 from `engine`, 25 from `main`) with 0 unreadable files, and all 3,016 compiled for Mac.
- [Conservative rasterization](../../../docs/reference/rendering.md#conservative-rasterization). CryEngine's `OBJECTS VELOCITY` (`hair_motionblurpass`) draws enable conservative rasterization with `dilate = 0.75`. Resolved on the host via `nvn_cons_rast.inc` and `dmsh_pull.py` `<entry>_cr` (verified in Skalitz gameplay with right/left camera pans: 3,000+ draws and 15.7M+ triangles expanded cleanly at 30.0 fps with zero `[RED]` lines).

## Mac gameplay

On a fresh save in the windowed Mac host (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`), the intro cinematic (`NintendoSDK_movie` in `subsdk0`) decoded video and audio cleanly. Pressing A reached the 3D Skalitz main menu. Selecting New Game → Normal Mode played the opening cutscene, which skipped with held B into Henry's house. Completing Mother's opening dialogue (two choices, then `(End dialog)`) entered first-person gameplay with firelight, steam, HUD, and sunlit exterior through the window. Moving the right stick (`RRight`) turned the camera smoothly from `E / SE / S` to `S / SW / W`.

In Skalitz opening gameplay on Apple M6 (macOS 27.3), the game held its native **30.0 fps** cap (`Config/nx.cfg` sets `sys_maxFPS=30`) with median frame time **33.30–33.34 ms** (p95 33.62–34.40 ms, p99 33.99–35.20 ms), NVN submit+present p50 **2.69–3.10 ms**, and GPU p50 **7.67–8.92 ms**. Resident memory stayed flat from frame 21,000 (4,669 MB resident, 1,583 MB GPU) through frame 72,300 (4,705 MB resident, 1,608 MB GPU). No missing shaders were logged; `pso_manifest.tsv.gz` seeds the 765 pipelines captured across boot, menu, cutscene, dialogue, and Skalitz gameplay.

## Open

- Later areas outside Henry's house, extended play, and iOS remain untested.
