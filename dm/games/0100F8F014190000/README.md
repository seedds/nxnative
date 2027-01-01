# Darksiders III (`0100F8F014190000`)

Update 1.0.1 (`v65536`) over the base game (`v0`), SDK 11.4.0. Gunfire Games' Unreal Engine 4 (PhysX, Oodle, `nn::audio` AudioRenderer, Hydra5 NRO) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`), `sdk`, and runtime NRO `nro/hydra5-NX64.nro`. Plays on the Mac at 60 fps: THQ Nordic intro logo, animated title screen, New Game / Continue / Difficulty / Nightmare Mode menus, 1080p opening lore movie (`Darksiders_Intro.mp4`), 3D Charred Council and Haven arrival cutscenes, and active playable control of Fury in Haven (running, camera rotation, barbed whip combat, jumping, tutorial HUD). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x5000000` | [`game.tsv`](game.tsv) | the NPDM declares 80 MiB of system resource (virtual address memory); `nninitStartup` takes a 0.01 GB heap, the engine-wide Unreal region gate fits the 62 GB engine region (`main+0x6e2d68`) into the alias region, and `FMallocBinned3` (`main+0x755910`) runs on a host malloc zone |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode(NVN_DEPTH_MODE_NEAR_IS_ZERO)` at boot; offline pipeline bases use `main0_z` |
| `pad_layout full` | `game.tsv` | a 3D action-adventure game: left stick moves Fury, right stick turns the camera; `main` does not import `GetTouchScreenState` |
| `fps_target 60` | `game.tsv` | `Darksiders3/Config/DefaultDeviceProfiles.ini` sets `t.MaxFPS=0` and `rhi.SyncInterval=2` (30 fps on Switch); Unreal's structurally matched `rhi.SyncInterval` (2 → 1) and `t.MaxFPS` controls run cleanly at 60 fps |

No host changes or game-specific rewriter patches are needed. All engine-wide Unreal structural hooks match automatically on `main` (`ue_cvar.py`, `ue_fixed_rate.py`, `FMallocBinned3`, Unreal's engine region, and `nvn.NumBufferedFrames`), and the runtime NRO `nro/hydra5-NX64.nro` (`/.nrr/hydra5-NX64.nrr`) is collected, rewritten, and loaded cleanly via `nn::ro`.

## Files and shaders

- RomFS: 14 files, 6.68 GB (`Darksiders3/Content/Paks/pakchunk0-Switch.pak` 3.45 GB / 97,574 files, `pakchunk1-Switch.pak` 3.09 GB / 45,162 files, 3 `.mp4` movies totaling 131 MB, `nro/hydra5-NX64.nro` 2.7 MB + `.nrr/hydra5-NX64.nrr`, `Engine/Content/SlateDebug/Fonts/LastResort.ttf`, and UE4 manifests). `romfs_marker` is `Darksiders3/Content/Paks/pakchunk0-Switch.pak`.
- Both paks are unencrypted Unreal pak version 9 with frozen indices and Oodle-compressed entries (`methods=['Oodle', 'Zlib', ...]`). `pakchunk0-Switch.pak` holds two version-2 shader code archives stored as Oodle-compressed pak entries whose individual shader records are LZ4-compressed `LSLG`: `Darksiders3/Content/ShaderArchive-Darksiders3-GLSL_SWITCH.ushaderbytecode` (26,409 shaders) and `Darksiders3/Content/ShaderArchive-Global-GLSL_SWITCH.ushaderbytecode` (1,447 shaders). `Engine/GlobalShaderCache-GLSL_SWITCH.bin` contains no inline shaders.
- 27,589 unique shaders (3,162 vertex, 23,743 pixel, 621 compute, 63 geometry; sources `game` 26,146, `global` 1,443). All 27,589 compiled cleanly for macOS (0 failures, 0 undecoded bindings, 0 runtime driver-bank reads the replay layer cannot fill, 0 lost-without-failing).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 524 lines from 1.0.1) prebuilt cleanly in 3.4 s (506 render pipelines / 472 bases, 8 compute pipelines, 0 failed) with 0 missing shaders (`DM_NVN_SHDUMP` empty) and 0 runtime pipeline base compiles during Haven exploration and combat.

## Display, input and movies

- The swap chain initializes at 1920×1080 (`DM_NVN_SHOT_OUT=1280x720` used for test captures), upper-left origin, near=0 depth.
- Intro logos (`THQNORDIC_LOGO.mp4`, `Gunfire_Logo.mp4`) and the opening lore movie (`Darksiders_Intro.mp4`) decode 1920×1080 H.264 through `NintendoSDK_movie` (`subsdk0`).
- Audio runs through Horizon's `nn::audio` AudioRenderer at 32 kHz (160 samples/frame, 192 voices, resampled to 48 kHz on the host): render time mean **0.04–0.08 ms** / max **0.24 ms** (5 ms budget), 10,678/12,000 non-silent frames during cutscenes/gameplay, 0 underruns.
- Controller input (`FullKey`, `JoyDual`, `Handheld` + vibration); `main` does not import `GetTouchScreenState`.

## Frame rate

- `Darksiders3/Config/DefaultDeviceProfiles.ini` configures Switch with `t.MaxFPS=0` and `rhi.SyncInterval=2` (30 fps). Without `fps_target`, the game also sets NVN present interval `1 → 0`, which runs uncapped headless (~660 fps) until paced by a window or `fps_target`.
- With `fps_target 60`, Unreal's structurally matched `rhi.SyncInterval` (2 → 1) and `t.MaxFPS` / present pacing lock cleanly at 60 fps (`DM_FPS_TARGET=30` restores 30 fps).
- **Measured on Apple M6 (headless, 1.0.1 / `v65536`):**
  - 60 fps profile (`fps_target 60`): **59.5–60.5 fps** in active 3D Haven gameplay (running, camera rotation, barbed whip combat, jumping) and opening 3D cutscenes — frame time p50 **16.59–16.73 ms**, p95 **17.06–19.11 ms**, GPU p50 **5.43–7.24 ms**, p95 **7.36–9.69 ms**, CPU energy **0.57–1.52 W**; **59.9–60.0 fps** on the animated title screen and 1080p intro movie (GPU p50 **3.13–4.57 ms**, CPU energy **0.11–0.42 W**).
  - 30 fps (`DM_FPS_TARGET=30`): **29.8 fps** in Haven — frame time p50 **33.34–33.42 ms**, p95 **35.61–36.63 ms**, GPU p50 **3.76–4.38 ms**, CPU energy **0.80 W**.
- Memory on Mac: bounded at **2,806–3,285 MB** resident and **738–1,224 MB** Metal GPU allocations once Haven loads (0 MB freed-but-alive).

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From a fresh save into playable Fury in Haven: `DM_KEYS="7:A,10:A,13:A,16:A,19:A,26:A,26.8:A~3.5,33:A,33.8:A~3.5,41:A,41.8:A~3.5,49:A,49.8:A~3.5"` confirms New Game, Balanced difficulty, Nightmare Mode No, and taps then holds `A` to fill the `(A) Skip` ring on the intro movie and opening cutscene.
- From the Haven save (`save_0`): `DM_KEYS="7:A,10:A,28:LUp~2.5,31:Y,31.4:Y,31.8:Y,33:RRight~1.5,35:LUp~2.5,38:B"` continues into Haven, walks out of the crater, swings Fury's barbed whip, rotates the camera, runs up the stairs, and jumps.

## Found on this game

- **Oodle-compressed `.ushaderbytecode` entries inside Unreal paks** (`uepak.py` `pak_archives_need_decoder`, `job`, `scripts/build_ipa_from_nsp.py` `decode_ue_shaders`): [Oodle-compressed shader archives inside Unreal paks](../../../docs/reference/shaders.md#oodle-compressed-shader-archives-inside-unreal-paks).

## Testing

- 2026-12-22, Mac (Apple M6, headless), 1.0.1 (`v65536`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 19 files (6.7 GB), rewrote `main`, `subsdk0`, `sdk`, and `nro/hydra5-NX64.nro`, decoded 27,856 shaders from the two Oodle-compressed pak archives in 2 s, split 27,589 unique shaders in 16 s, compiled 27,589 of 27,589 for macOS (0 failures, 0 lost-without-failing), and prebuilt all 524 `pso_manifest.tsv.gz` lines with 0 failures.
  - Verified boot through THQ Nordic logo, animated title screen, New Game / Difficulty / Nightmare Mode menus, save creation (`profile`, `save_0`), 1080p `Darksiders_Intro.mp4`, Charred Council and Haven arrival 3D cutscenes, and active playable control of Fury in Haven (running, camera, barbed whip combo, jump, tutorial HUD) at 60 fps (`59.5–60.5 fps`) and 30 fps (`29.8 fps`): 0 `[RED]` lines, 0 missing shaders, 0 runtime pipeline base compiles in Haven, active 32 kHz AudioRenderer output (0 underruns), and bounded memory (~2.81–3.29 GB resident / ~0.74–1.22 GB GPU).

## Open

- Final Mac `.app` (`--platform mac-app`) and iOS `.ipa` (`--platform ios`) builds were skipped as requested; iOS is untested.
- Gameplay beyond the opening Haven area (combat against enemies/bosses, Hollow forms, Vulgrim serpent holes, later zones, audible speaker check) has not been tested.
