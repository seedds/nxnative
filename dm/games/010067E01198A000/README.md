# Biped (`010067E01198A000`)

Update 2.0.0 (`v262144`) over the base game (`v0`). SDK 17.5.4, Unity 2022.3.20f1 IL2CPP with Wwise and FMOD on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk` (no `.nro` / `.nrr` files). Separate release from [Biped (`010053B0117F8000`)](../010053B0117F8000/README.md) (`1.1.0`, SDK 9.4.1, Unity 2017.4.37f1, native 60 fps). Plays on the Mac (MacBook Air M4, macOS 27.3.1) as a double-clickable Mac app (`Biped.app`, 6.4 GB, ad-hoc signed) at 60 fps in both menus and gameplay with no `[RED]` log lines.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM's 16 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | the NSP script's layout for a game with a system resource; the pool is the Switch's |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 (the NSP script's heap check) |
| `fps_target 60` | `game.tsv` | raises gameplay from 30 fps to 60 fps via Unity's internal-call table: see [Frame rate](#frame-rate) |

No code of the game is cut.

## Memory

- In the NSP script's address region check (first 15 s in `nnMain`), the game's regions reach alias `+4.24 GB` of the `4.38 GB` alias region.
- Peak alias use later in play and on iPhone (which uses the same `4.375 GB` alias cap) is not measured yet.

## Files and shaders

- RomFS (`v262144`): 651 files, 3.32 GB (base `v0` was 483 files, 5.52 GB); Wwise `.wem` (367) and `.bnk` (19), plus 15 `.webm` videos.
- 62,597 shaders: 31,277 vertex, 31,281 pixel, 38 compute and 1 geometry shader (62,586 from `Data/`, 11 GLSLC outputs from `main`), 31,272 variation pairs (+6 cover). All built for the Mac with no failures (`lost without failing: nothing`, `unrecognized binding kind 0`).
- Offline Mac pipeline archive (`applegpu_g16g`): 31,259 render bases + 38 compute pipelines (1,662 MB, 13 layer-output pairs left to the device); the Dec 26 build prewarmed the 10 rows then in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (1 MB), and the shipped prewarm list now holds 147 render rows from `2.0.0` inbox captures.

## Frame rate

- By default the game runs menus at 60 fps and gameplay at 30 fps (`Application.targetFrameRate` = `30`, `QualitySettings.vSyncCount` level 0 = `2`).
- The host finds both automatically through Unity's internal-call table (`dm/tools/unity_fps.py`): `targetFrameRate` at `main+0x62989b0`, `vSyncCount` at `[main+0x65862e0]+0x30 + [+0x74] * 0xf8 + 0x88`. Because the host's engine limiter matches both, `fps_target 60` paces presentation at interval 1 without needing `present_interval display`, and `DM_FPS_TARGET=0` restores native pacing.
- Tested on the Mac with `DM_FPS_TARGET=60` and `DM_PRESENT_INTERVAL=display` in `env.txt`: the log reports `Application.targetFrameRate 30 → 60 fps` and `QualitySettings.vSyncCount (level 0) 2 → 1 vsyncs (60 fps)`, and gameplay runs cleanly at 60 fps with normal speed.

## Testing

- 2026-12-26, Mac (MacBook Air M4, macOS 27.3.1, Xcode 27.3, shader chain `639cc368a284`): built `Biped.app` (6.4 GB, ad-hoc signed) from `v0` + `v262144` (2.0.0) using the provisional profile, then ran with `DM_FPS_TARGET=60` and `DM_PRESENT_INTERVAL=display`.
- Menus and gameplay ran smoothly at 60 fps with normal game speed and 0 `[RED]` lines across the entire log (`grep "\[RED\]"` empty).
- Not tested: iPhone / iPad builds, full playthrough, later levels, peak alias memory late in play, `fps_target 60` without `DM_PRESENT_INTERVAL=display`, and a rebuild on the current shader chain.

## Open

- Alias high-water mark reached `+4.24 GB` of `4.38 GB` in the first 15 s on the Mac; if an iPhone run hits alias exhaustion on later levels, evaluate `stdalloc_cap` as on other Unity IL2CPP titles.
- Confirm `fps_target 60` alone (without `DM_PRESENT_INTERVAL=display`) on a rebuild against the registered profile.
