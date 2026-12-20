# Atelier Firis: The Alchemist and the Mysterious Journey DX (`010023201421E000`)

Update 1.0.4 (`v262144`, patch title `010023201421E800`) over the base game, SDK 10.6.0. Gust's engine on Koei Tecmo's KTGL (`KtglFsThread`) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`: the opening movie) and `sdk`. Plays on the Mac with a 60 fps target: the opening movie, the title screen (`ver. 1.04`), a New Game through the Ertona opening cutscenes into the first playable field (walking up to a gathering point, turning the camera, opening the main menu). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: no virtual address memory; `nninitStartup` sets a heap of 3.14 GB in the 3.25 GB heap region |
| `pad_layout full` | `game.tsv` | a 3D game: right stick turns the camera, left stick moves; `main` does not import `GetTouchScreenState` |
| `present_interval display`, `fps_target 60` | `game.tsv` | 3D cutscenes and the field request NVN present interval 2 while updating from elapsed time; display pacing runs cleanly at 60 fps (and supports 30 fps) |

No per-game rewriter patches (`patches.py`) are required. Unlike sibling title [Atelier Lydie & Suelle DX](../01001A5014220000/README.md#boot-system-load-banner-deadlock-resolved), rebooting with an existing `save:/SYSTEM_DATA` (1,456 bytes) passed cleanly in 10 consecutive boots on Mac with 0 `[RED]` lines.

## Files and shaders

- RomFS: 20,639 loose files, 7.49 GB (`Data/NX` holds 7.43 GB): 4,217 `.gz` archives, 1,963 G1T textures, 133 G1S shader files, 5 MP4 movies, event scripts and XML tables. `romfs_marker` is `Data/NX/Movie/ending2.mp4`.
- 803 shaders (460 pixel, 300 vertex, 41 compute, 2 geometry; 749 from `Data/NX` and 54 in `main`), all 803 built cleanly for the Mac with 0 failures and 0 lost-without-failing. Single-stage vertex shaders are paired with a cover pixel shader. [Gust's chunked zlib `.gz` files](../../../docs/reference/shaders.md#gusts-chunked-zlib-gz-files) already covers the archives; no missing shader or texture type mismatch appeared in testing.

## Display, input and movies

- The window texture is 1920×1080 with a full crop. Screenshots during testing were taken with `DM_NVN_SHOT_OUT=1280x720`.
- The opening movie is H.264 1280×720 at 30 fps with 48 kHz stereo AAC, decoded by `NintendoSDK_movie` (`subsdk0`) through the host's movie service.
- `main` imports `nn::hid::GetSixAxisSensor*` but not `GetTouchScreenState`, `GetMouseState` or `GetKeyboardState`.

## Frame rate

- The Switch build uses NVN present interval `1` (60 fps) for logos and 2D/UI screens (including the main menu) and switches to interval `2` (30 fps, `main+0x6fe094`) for the opening movie, 3D cutscenes and the 3D field.
- The main loop at `main+0x5ae5d0..0x5ae60c` derives its per-frame update step from `nn::os::GetSystemTick` / `nn::os::GetSystemTickFrequency`, clamps it to `[x19, #0x60]`, and writes it to `[x19, #0x58]`. [Display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) runs the game at one display refresh per frame (60 fps); use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for the original per-scene intervals.
- **Measured on Apple M6 (headless, 1.0.4, `v262144`), opening cutscenes, first playable mine in Ertona, and main menu:**
  - Native baseline (`DM_PRESENT_INTERVAL=game`): 30.0 fps in 3D cutscenes and field (60.0 fps in logos and the 2D main menu), 3D frame time p50 33.31–33.36 ms, p95 34.09–35.12 ms, GPU p50 5.66–6.58 ms (p95 7.76–8.98 ms).
  - 60 fps profile (`present_interval display`, `fps_target 60`): **60.0 fps** in 3D cutscenes, field and menu, frame time p50 **16.63–16.66 ms**, p95 **17.52–18.40 ms**, GPU p50 **5.96–6.30 ms** (p95 8.19–8.72 ms) in 3D scenes and **4.13 ms** in the menu.
  - Speed check: identical wall-clock timing through the ~140 s opening into Ertona, an identical 2.0 s forward walk (`148:LUp~2`), and an identical 1.0 s camera rotation (`152:RRight~1`) matched pixel-for-pixel on landmarks and minimap angle between 30 fps and 60 fps.
- Memory on Mac: 3.77–3.93 GB resident, 0.99–1.17 GB Metal GPU allocations across the opening, cutscenes, field and menu (flat at 3,897–3,927 MB resident / 1,140–1,158 MB GPU across 9,300+ frames).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 132 rows: 119 render pipelines, 13 compute shaders) recorded across boot, the opening movie, the title screen, the New Game opening cutscenes, and the first playable Ertona mine (walking, camera, main menu).

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From boot into the first playable mine in Ertona: `DM_KEYS=11:Plus,17:A,19:A,22:Y,98:Y,112:A*18/1.2,140:Down,141.5:Down,143:A,145:B` skips the opening movie, selects New Game on the title screen, fast-forwards the opening narration and Bernd cutscene, dismisses the Quest Notes tutorial prompt, and reaches free control at ~145 s.
- In the field, left stick moves, right stick rotates the camera, R runs, Y swings, X opens the menu, B jumps, Minus opens the map and Plus checks the quest.

## Testing

- 2026-12-20, Mac (Apple M6, headless), 1.0.4 (`v262144`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 20,639 RomFS files (7.49 GB), rewrote `main`, `subsdk0` and `sdk`, split and compiled 803 of 803 shaders (0 failures, 0 lost-without-failing).
  - Clean fresh boot (creating `save:/SYSTEM_DATA`) and 10 consecutive reboots with existing `save:/SYSTEM_DATA` (0 `[RED]` lines).
  - Baseline 30 fps (`DM_PRESENT_INTERVAL=game`) and 60 fps (`present_interval display`, `fps_target 60`) runs from boot through the opening movie, title screen (`ver. 1.04`), opening cutscenes, and playable Ertona mine (walking, camera rotation, main menu): 0 `[RED]` lines, 0 missing shaders, 0 texture type mismatches; screenshots inspected and camera rotation / walk matched pixel-for-pixel between 30 and 60 fps.

## Open

- Final Mac app bundle (`--platform mac-app`) and iOS IPA (`--platform ios`) were skipped as requested; iOS is untested.
- Not reached: battle, synthesis, saving at an atelier tent, outside areas beyond Ertona; audio output on speakers was not listened to.
- Only update 1.0.4 is registered in `game.tsv` (base 1.0.0 builds from a derived profile).
