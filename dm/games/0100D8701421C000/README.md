# Atelier Sophie: The Alchemist of the Mysterious Book DX (`0100D8701421C000`)

Update 1.0.3 (`v196608`, patch title `0100D8701421C800`) over the base game, SDK 10.6.0. Gust's engine on Koei Tecmo's KTGL (`KtglFsThread_Host`, KTSL audio) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`: the opening movie) and `sdk`. Plays on the Mac with a 60 fps target: the opening movie, the title screen (`ver. 1.03`), a New Game through the opening cutscenes into free control in Sophie's Atelier (walking, camera rotation, Main Menu). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: no virtual address memory; `nninitStartup` sets a heap of 3.14 GB in the 3.25 GB heap region |
| `pad_layout full` | `game.tsv` | a 3D game: right stick turns the camera, left stick moves; `main` does not import `GetTouchScreenState` |
| `present_interval display`, `fps_target 60` | `game.tsv` | 3D cutscenes and gameplay request NVN present interval 2 while updating from elapsed time; display pacing runs cleanly at 60 fps (and supports 30 fps) |

No rewriter patches are needed: unlike [Atelier Lydie & Suelle DX](../01001A5014220000/README.md#boot-system-load-banner-deadlock-resolved), `PlatformNX::SaveLoadStateSystemLoad::updateWaitProcess` (`main+0x136e60`) unconditionally opens the loading banner and ticks its 1.0 s hold timer regardless of load completion speed (verified across 7 consecutive boots with an existing `save:/SYSTEM_DATA`).

## Files and shaders

- RomFS: 10,075 loose files, 5.63 GB (`Data/NX` holds 5.60 GB): 1,704 `.gz` archives, 1,329 G1T textures, 98 G1S shader files, 3 MP4 movies, event scripts and XML tables. `romfs_marker` is `Data/NX/Movie/ending.mp4`.
- 853 shaders (381 pixel, 367 vertex, 105 compute; 808 from `Data/NX` and 45 in `main`), all 853 built cleanly for the Mac with 0 failures and 0 lost-without-failing. Single-stage vertex shaders (367) are paired with a 2-shader cover pixel set. [Gust's chunked zlib `.gz` files](../../../docs/reference/shaders.md#gusts-chunked-zlib-gz-files) already covers the archives; no missing shader or texture type mismatch appeared in testing.

## Display, input and movies

- The window texture is 1920×1080 with a full crop. Screenshots during testing were taken with `DM_NVN_SHOT_OUT=1280x720`.
- The opening movie is H.264 1280×720 at 30 fps with 48 kHz stereo AAC, decoded by `NintendoSDK_movie` (`subsdk0`) through the host's movie service.
- `main` imports `nn::hid::GetSixAxisSensor*` and vibration APIs, but not `GetTouchScreenState`, `GetMouseState` or `GetKeyboardState`.

## Frame rate

- The Switch build uses NVN present interval `1` (60 fps) for logos and switches to interval `2` (30 fps, `main+0x77f444`) for the opening movie, title screen, 3D cutscenes and gameplay.
- `elixir::EXFramework::doFrame` (`main+0x66ecd0`) derives its per-frame update step from `nn::os::GetSystemTick` / `nn::os::GetSystemTickFrequency`, clamps it to `[x19, #0x60]` (`0.05 s`), and passes it to `GustApp::animate` (`main+0x2481f0`), `FMBrainUser::getInputVector` (`main+0x3fac10`, multiplies speed by `dt`) and `CameraCFieldMap::InputYawAndPitch` / `AnimateYawAndPitch` (`main+0x3b69e0` / `0x3b7750`, scales by `dt / (1/30)`). [Display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) runs the game at one display refresh per frame (60 fps); use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for the original per-scene intervals.
- **Measured on Apple M6 (headless, 1.0.3, `v196608`), opening cutscenes and playable Atelier:**
  - Native baseline (`DM_PRESENT_INTERVAL=game`): **29.6 fps** avg in the Atelier (28.8 fps across cutscenes with transitions), steady frame time p50 **33.36–33.41 ms**, p95 35.03–36.28 ms, GPU p50 3.78–3.80 ms (p95 5.62–7.57 ms).
  - 60 fps profile (`present_interval display`, `fps_target 60`): **57.8–57.9 fps** avg (including transitions / unprewarmed menu compile; steady **60.0 fps**), frame time p50 **16.67 ms**, p95 **17.26–18.16 ms**, GPU p50 **1.88–3.47 ms** (p95 5.87–7.01 ms).
  - Speed check: the prologue cutscene reached the same closing line at 53 s in both 30 fps and 60 fps runs, and a matching `1.2 s` walk + `0.8 s` camera turn in the Atelier verified 1x movement and camera speed.
- Memory on Mac: 3.55–3.65 GB resident, 0.78–0.91 GB Metal GPU allocations across the opening, cutscenes and Atelier (flat at 3,568 MB resident / 856 MB GPU across 1,000+ steady frames).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 119 rows) recorded across boot, the opening movie, the title screen, the New Game opening cutscenes, and Sophie's Atelier (walking, camera rotation, Main Menu).

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From boot into Sophie's Atelier: `DM_KEYS=12:Plus,15:A,18:A*115/0.45` skips the opening movie, selects New Game on the title screen, advances the opening cutscenes and Monika's visit, and reaches free control in the Atelier around 70 s.
- In the Atelier, left stick moves, right stick rotates the camera, ZR runs, L3 enters Photo Mode, X opens the Main Menu, B jumps and A checks objects.

## Testing

- 2026-12-20, Mac (Apple M6, headless), 1.0.3 (`v196608`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 10,075 RomFS files (5.63 GB), rewrote `main`, `subsdk0` and `sdk`, split and compiled 853 of 853 shaders (0 failures, 0 lost-without-failing).
  - 7 consecutive boots with existing `save:/SYSTEM_DATA` passed cleanly (0 `[RED]` lines).
  - Baseline 30 fps (`DM_PRESENT_INTERVAL=game`) and 60 fps (`present_interval display`, `fps_target 60`) runs from boot through the opening movie, title screen (`ver. 1.03`), opening cutscenes, and playable control in Sophie's Atelier (walking, camera rotation, Main Menu): 0 `[RED]` lines, 0 missing shaders, 0 texture type mismatches; screenshots inspected across every stage.

## Open

- Final Mac app bundle (`--platform mac-app`) and iOS IPA (`--platform ios`) were skipped as requested; iOS is untested.
- Not reached: synthesis, town exploration, gathering fields, battle, saving in the Atelier; audio output on speakers was not listened to.
- Only update 1.0.3 is registered in `game.tsv` (base 1.0.0 builds from a derived profile).
