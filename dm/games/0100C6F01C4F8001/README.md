# METAL GEAR SOLID: Peace Walker - Master Collection Version, Japanese release, Program 1 (`0100C6F01C4F8001`)

Program 1 of [METAL GEAR SOLID: Peace Walker - Master Collection Version, Japanese release](../0100C6F01C4F8000/README.md), packed with it, update 1.3.0 (v131072), SDK 19.3.11. Ships the exact same `main` (`bca1a793…`), `subsdk0`, and `sdk` builds and 104 NVN shaders as [Western Program 1 (`010099801C4FA001`)](../010099801C4FA001/README.md), differing only in its base RomFS layout (`JPN/` instead of `MLG/`), optional Multilingual Pack DLC (`0100C6F01C4F9001`), and `-selfregion JP` launch parameter.

**Status (reported in [#3212](https://github.com/seedds/nxnative/issues/3212)):**
- **Mac (M1 Max, macOS 27.0.1):** DamienDrash verified all 6 functions of the shared `MATCH_STUBS` render-thread synchronization fix (`kick_render` `0x8ba40`, `wait_render` `0x8bbe4`, `render_thread` `0x8bca0`, event thunks `0x4d580`/`0x4d590`/`0x4d5b0`) and passed 6/6 runs (3× `DM_PREEMPT=0`, 3× `DM_PREEMPT=1`, `DM_AUDIO=1`) with 0 crashes, 0 `[RED]` lines, steady 30.0 fps, and 0 steady-state audio underruns. Campaign play past `swkbd` player-name entry and opening cutscenes reached 11,700+ frames at 30.0 fps with 0 steady-state audio underruns across 76,000 callbacks via Program 0 → `oe::ExecuteProgram(1)` handoff.
- **iPhone 15 Pro Max (A17 Pro / 8 GB RAM):** standalone Program 1 built and ran via `DmShell` (`romfs.img` + `launch_param`) into campaign gameplay with working audio and saves.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `program_of 0100C6F01C4F8000` | [`game.tsv`](game.tsv) | packed with Japanese Program 0 (the Unity launcher) |
| `romfs_marker JPN/disc0_rel/SLOT.DAT` and `shader_groups /JPN/=jpn …` | [`game.tsv`](game.tsv) | JP base RomFS uses `JPN/` instead of `MLG/`; Western languages come from Multilingual Pack DLC `0100C6F01C4F9001` (index 1) |
| `launch_param hex:…` | [`game.tsv`](game.tsv) | 74-byte ASCII fallback (`-region jp -lan jp -selfregion JP -resolution 0 -upscale 0 -launcherpath 0`) for standalone runs without the Multilingual Pack DLC; overridden by `DM_LAUNCH_PARAM` on Program 0 handoff |
| 3.5 GB layout (`mem_reserve 0xe0000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0`) | [`game.tsv`](game.tsv) | same 0 MB system-resource / 625.8 MB BSS layout as [010099801C4FA001](../010099801C4FA001/README.md#what-it-needs) |
| `depth_mode zero`, `pad_layout full` | [`game.tsv`](game.tsv) | near = 0 depth mode; third-person right-stick camera |
| Native 60 Hz timing | [`patches.py`](patches.py) | shares the structurally matched timing cut [verified on Western 1.3.0](../010099801C4FA001/README.md#frame-rate) |
| Render-thread synchronization | [`patches.py`](patches.py) | imports the shared `game`-bound `MATCH_STUBS` fix from `dm/tools/engine_patches.py`; see [Western Program 1's analysis](../010099801C4FA001/README.md#render-thread-synchronization) |

## Found on this game

- [Explicit CPU / manual renderer](../../../docs/reference/audio.md#explicit-cpu--manual-renderer): first reported on this release in [#3212](https://github.com/seedds/nxnative/issues/3212) (`b2d41ac5`).

## Open

- The 60 Hz cut rewrites the identical 1.3.0 main under this profile. Local Japanese gameplay at 60 fps remains open. The contributor's 30 fps verification is in [#3212](https://github.com/seedds/nxnative/issues/3212).
- Initial boot loading incurs transient audio underruns during shader/asset setup before settling to 0 underruns in steady state.
