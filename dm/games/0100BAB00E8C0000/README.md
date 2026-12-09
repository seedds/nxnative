# Langrisser I & II (`0100BAB00E8C0000`)

The [profile](game.tsv) registers the base game 1.0.0 (`v0`). It uses Unity 2018.1.3f1 IL2CPP, FMOD and NVN from Nintendo SDK 5.4.0, and loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

Started from the NSP script's provisional profile, which booted at 60 fps with no stubs. The profile keeps its keys and adds the depth mode.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | the game selects near-zero NVN depth (`depth mode: near=0` in the log); the pipeline prebuild has to match it |
| `shader_groups /Data/=data` | `game.tsv` | every shader the split finds outside `main` is in Unity files under `Data` |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource, so virtual address memory is disabled |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | the standard layout: the game asks for a 3.14 GiB heap, which fits the 3.25 GiB heap region |
| `modules main subsdk0 sdk` | `game.tsv` | `main` imports from all three |
| `romfs_marker Data/resources.assets.resS` | `game.tsv` | the path checked to confirm the RomFS is present: the main Unity resource file |

## Files

- RomFS: 89 files, 1.61 GB. `Data` holds the Unity serialized files and resources (1.21 GB, the 0.41 GB FMOD bank among them); `Data/StreamingAssets` holds 74 files (0.39 GB: 9 UnityFS bundles and the CSV tables).

## Shaders

- The split found 2,057 stages, 1,031 vertex and 1,026 pixel: `sharedassets0.assets` 1,400, `resources.assets` 311, `Resources/unity_builtin_extra` 304, `Resources/unity default resources` 22, the `ss6anime` bundle in `StreamingAssets` 16, and `main` 4.
- [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) is the prewarm seed list already on `main`.

## Mac playtest

On 2026-12-09, a Mac app built from the provisional profile (nxnative `fcb3cb31`; the same keys but the app name, category and `depth_mode`, which only the prebuild reads, as the host follows the mode the game sets) ran on an Apple M2 Pro (macOS 27.2.1, Xcode 27.2) at 1920×1080, driven with `DM_CTL`. From a fresh boot it showed the publisher logos, started a New Game and played Lucilis's opening and the class questions. It then opened the Class Tree and Commander Details screens, the Chapter 1 (Castle Escape) world map and Battle Preparations, and started the first battle with its dialogue. Menus, sprites, portraits and the battle map drew correctly, and **A**, **B** and **X** did what the on-screen prompts say.

The power lines read 58.3 to 60.1 fps over more than 10,500 frames, most of them 60.0. The log had `stubs=0` and one `[RED]` event, the compute shader under [Open](#open). Audio had 21 underruns (100 ms padded) in the first 2,000 callbacks of boot and none after. The host exited with 0 when the app was quit.

## Running on the Mac

Pass the NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Press **A** (**J** on the Mac keyboard) through the logos and the title, then choose New Game.

## Open

- **A compute shader is missing from the shader map** (fix in [#3906](https://github.com/seedds/nxnative/pull/3906)). When the New Game opening starts, the game dispatches the colour-grading LUT bake (`Lut3DBaker#KGenLut3D_NoTonemap`, key `db9a7801f78cfd92`), which the host reports as not in the shader map, so that dispatch is skipped. No wrong picture was seen in the playtest. The split logged that `dm/gfx/tools/unityfs.py` has no ComputeShader (class 72) layout for Unity 2018.1 (type hash `b2324bdca4e0f8f72db4287f5798e319`), so the 38 kernels in `sharedassets0.assets` and `Resources/unity default resources` are left out. With #3906's `COMPUTE_2018_1` the split finds 2,095 stages, the 38 compute ones included, and the opening runs with no `[RED]` line.
- **An intermittent boot hang** ([#3836](https://github.com/seedds/nxnative/issues/3836)): in 2 of about 9 launches the window stayed black with every guest thread waiting in `svc 0x1C` before the save mount. Quitting and launching again works around it.
- Langrisser II, later chapters, save and load, and iPhone runs are untested.
