# METAL GEAR SOLID: Peace Walker - Master Collection Version, Japanese release (`0100C6F01C4F8000`)

Update 1.3.0 (v131072), Japanese release. One game of two programs, packed as one, as on the cartridge: one NSP script run makes one IPA, one Mac app or one Mac run command, and the Unity launcher starts Peace Walker HD Edition through `oe::ExecuteProgram`. The [Western/Global release's note](../010099801C4FA000/README.md) describes the shared multi-program layout and memory requirements.

| Program | What it is | Here |
|---|---|---|
| 0, the launcher (this profile) | Master Collection launcher (Game Selection, Master Book, Screenplay Book, Options): Unity 6000.1.2f1 IL2CPP, FMOD, `subsdk0` (`NintendoSDK_movie`) on NVN, SDK 19.3.11 | runs (60 fps; contributor-verified) |
| 1, [Peace Walker HD Edition](../0100C6F01C4F8001/README.md) | Konami's ported PSP/HD Edition engine on NVN, `subsdk0` (`NintendoSDK_movie`), explicit CPU / manual `nn::audio` AudioRenderer, SDK 19.3.11 | runs (30 fps; contributor-verified on Mac and A17 Pro) |

**Status (reported in [#3212](https://github.com/seedds/nxnative/issues/3212)):** DamienDrash verified Program 0 (752 shaders, `main` `9995809d…`, with the Multilingual Pack `0100C6F01C4F9001` and Pre-Order Bonus `0100C6F01C4F9002` DLCs) on an M1 Max (macOS 27.0.1) at 60.0 fps with 0 crashes, 0 `[RED]` lines, and 0 steady-state audio underruns (callbacks 2000–8000), including `oe::ExecuteProgram(1)` handoff into Program 1 campaign gameplay (11,700+ frames at 30.0 fps). Japanese NSP files are not local here; only the Western release was run locally.

## Differences from the Western release

- **Program 0 `main`:** build `9995809dff29fbe1c55288dccaab93ae` (`subsdk0` and `sdk` match `010099801C4FA000`; the 752 shader keys match, with the 11 `main` GLSLC shaders shifted `-0x10` bytes).
- **DLC:** Index `1` (`0100C6F01C4F9001`, Multilingual Pack, 3.24 GB) supplies non-Japanese language data for Program 1; Index `2` (`0100C6F01C4F9002`, Pre-Order Bonus) is licence-only. The packing script extracts both under `aoc/1.img` and `aoc/2.img`, and the host exposes them through `DM_AOC_DIR` for both programs.
- **Launch parameters:** Game Selection calls `oe::ExecuteProgram(1, ...)` with a 74-byte ASCII parameter string carrying `-selfregion JP` (for example `-region jp -lan jp -selfregion JP -resolution 0 -upscale 0 -launcherpath 0`, or with the Multilingual Pack DLC installed, `-region eu -lan gr -selfregion JP -resolution 0 -upscale 0 -launcherpath 0` for German).

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB layout (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x1000000`) | [`game.tsv`](game.tsv) | same 16 MB virtual address memory layout as [010099801C4FA000](../010099801C4FA000/README.md#what-it-needs) |
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | `subsdk0` (`NintendoSDK_movie`) for video playback |
| `depth_mode zero` | [`game.tsv`](game.tsv) | calls `nvnDeviceSetDepthMode` with near = 0 |
| `programs 1=0100C6F01C4F8001` | [`game.tsv`](game.tsv) | packs Program 1 with the launcher |

No rewriter patch for Program 0. Program 1 imports the shared function-matched synchronization stub ([0100C6F01C4F8001/patches.py](../0100C6F01C4F8001/patches.py)).

## Open

- Local JP NSP files are not available here; runtime verification rests on the contributor report in [#3212](https://github.com/seedds/nxnative/issues/3212).
- iPhone: standalone Program 1 ran on iPhone 15 Pro Max (A17 Pro) via `DmShell`; a bundled multi-program IPA (`--romfs bundle`) handoff from Program 0 has not been run on a device yet.
- Master Book, Screenplay Book, and Return to Launcher from Program 1 were not exercised yet.
