# Atelier Lydie & Suelle: The Alchemists and the Mysterious Paintings DX (`01001A5014220000`)

Update 1.0.3 (`v196608`, patch title `01001A5014220800`) over the base game, SDK 10.6.0. Gust's engine on Koei Tecmo's KTGL (`KtglFsThread_Host`, KTSL audio) on NVN. Modules `main`, `subsdk1` (`NintendoSDK_movie`: the opening movie) and `sdk` (`subsdk0` is GLSLC, not loaded). Plays on the Mac with a 60 fps target: the opening movie, the title screen, a New Game through the opening cutscenes into the first playable field (walking, turning the camera, opening the menu). iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: no virtual address memory; `nninitStartup` sets a heap of 3.14 GB in the 3.25 GB heap region |
| `pad_layout full` | `game.tsv` | a 3D game: right stick turns the camera, left stick moves; `main` does not import `GetTouchScreenState` |
| `present_interval display`, `fps_target 60` | `game.tsv` | 3D cutscenes and the field request NVN present interval 2 while updating from elapsed time; display pacing runs cleanly at 60 fps (and supports 30 fps) |
| Boot system-load banner deadlock cut | [shared engine patch](../../tools/engine_patches.py) (`MATCH_CUTS`, structural locator: `main+0x1329b0` on 1.0.3, `main+0x132620` on 1.0.0) | race in the game's boot scene when an existing `save:/SYSTEM_DATA` loads in under one 60 Hz frame on fast storage (below) |

### Boot system-load banner deadlock (resolved)

- **Symptom:** boots cleanly on a fresh save (creating `save:/SYSTEM_DATA`), then hangs indefinitely on a black screen on subsequent boots (5 of 5 unpatched boots), with `m_pLoadingThread` spinning in its 1 ms `SleepThread` wait (`main+0xfadc8`) for the boot scene state `[x19, #0x30]` to advance past `2`.
- **Cause:** in the boot scene (`main+0x1327b0..0x132ec0`), `SaveLoadNX_ExecuteSystemLoad` (`main+0x40b00`) runs on a worker thread, sets the in-flight status byte (`0x40200`) to `3`, reads the 1,088-byte `save:/SYSTEM_DATA`, sets the system-data-loaded flag (`GOT 0x1006598`), clears the busy flag, and resets the status byte to `-1`. On Switch eMMC the load spans multiple frames, so the main thread observes `0x40200() == 3` and opens the "Loading System Data" banner (`[x19, #0x40]->Open()` at `main+0x132e40`), which lets `main+0x1327e4` tick the 1.0 s minimum-display timer `[x19, #0x34]`. On fast Mac storage the load finishes in under one 60 Hz frame: the banner never opens (`0x2de90` stays `0`), its timer stays `0.0` forever, and `main+0x132994..0x1329b0` (`if (timer < 1.0 && system_data_loaded) return`) deadlocks state `2`. (A fresh save avoids it because `system_data_loaded` stays `0`.)
- **Fix:** [shared engine patch](../../tools/engine_patches.py) structurally locates `main+0x1329b0` (`cbnz w8, <return>`) and replaces it with `nop`, so state `2` calls `dialog->Close()` (`main+0x2fe50`, which marks an unopened dialog closed immediately without touching animations) and advances to state `3` as soon as `SaveLoadNX_ExecuteSystemLoad` finishes. Structural matching verified on both 1.0.3 (`main+0x1329b0`) and base 1.0.0 (`main+0x132620`), and 5 of 5 consecutive boots with existing `SYSTEM_DATA` reached the opening movie and title with 0 `[RED]` lines.

## Files and shaders

- RomFS: 17,670 loose files, 9.03 GB (`Data/NX` holds 8.98 GB): 3,309 `.gz` archives, 2,342 G1T textures, 186 G1S shader files, 5 MP4 movies, event scripts and XML tables. `romfs_marker` is `Data/NX/Movie/ending.mp4`.
- 1,054 shaders (555 pixel, 389 vertex, 108 compute, 2 geometry; 1,000 from `Data/NX` and 54 in `main`), all 1,054 built cleanly for the Mac with 0 failures and 0 lost-without-failing. Single-stage vertex shaders are paired with a cover pixel shader. [Gust's chunked zlib `.gz` files](../../../docs/reference/shaders.md#gusts-chunked-zlib-gz-files) already covers the archives; no missing shader or texture type mismatch appeared in testing.

## Display, input and movies

- The window texture is 1920×1080 with a full crop. Screenshots during testing were taken with `DM_NVN_SHOT_OUT=1280x720`.
- The opening movie is H.264 1280×720 at 30 fps with 48 kHz stereo AAC, decoded by `NintendoSDK_movie` (`subsdk1`) through the host's movie service.
- `main` imports `nn::hid::GetSixAxisSensor*` but not `GetTouchScreenState`, `GetMouseState` or `GetKeyboardState`.

## Frame rate

- The Switch build uses NVN present interval `1` (60 fps) for logos and 2D/UI screens and switches to interval `2` (30 fps, `main+0x4c6dd4`) for the opening movie, 3D cutscenes and the 3D field.
- The main loop at `main+0x6bd450..0x6bd4b0` derives its per-frame update step from `nn::os::GetSystemTick` / `nn::os::GetSystemTickFrequency`, clamps it to `[x19, #0x60]`, and passes it to the engine update (`[vtable + 0x80]`, `[vtable + 0x88]`). [Display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) runs the game at one display refresh per frame (60 fps); use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for the original per-scene intervals.
- **Measured on Apple M6 (headless, 1.0.3, `v196608`), opening cutscene and first playable field:**
  - Native baseline (`DM_PRESENT_INTERVAL=game`): 30.0 fps in cutscenes and field, frame time p50 33.35–33.40 ms, p95 33.98–35.26 ms, GPU p50 6.42–7.35 ms (p95 7.68–10.63 ms).
  - 60 fps profile (`present_interval display`, `fps_target 60`): **60.0 fps** in cutscenes and field, frame time p50 **16.66–16.68 ms**, p95 **16.91–16.99 ms**, GPU p50 **5.90–6.67 ms** (p95 8.67–11.27 ms).
  - Speed check: an identical 2.0 s forward walk (`79:LUp~2`) from the field spawn matched pixel-for-pixel on fixed landmarks and minimap position between 30 fps and 60 fps. The opening movie decoded 30 source pictures per second in both modes.
- Memory on Mac: 3.85–3.89 GB resident, 1.20–1.23 GB Metal GPU allocations across the opening, cutscenes and field (flat over 5,100 frames).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 104 rows) recorded across boot, the opening movie, the title screen, the New Game opening cutscene, and the first playable field (walking, camera, menu).

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From boot into the first playable field: `DM_KEYS=11:Plus,15:A,18:A,22:Plus,24:A,26:Plus,28:A,30:A*42/1.1` skips the opening movie, selects New Game on the title screen, advances the opening cutscenes and tutorials, and reaches free control in the first field at ~74 s.
- In the field, left stick moves, right stick rotates the camera, R runs, Y swings, X opens the menu and B jumps.

## Testing

- 2026-12-19, Mac (Apple M6, headless), 1.0.3 (`v196608`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 17,670 RomFS files (9.03 GB), rewrote `main`, `subsdk1` and `sdk`, split and compiled 1,054 of 1,054 shaders (0 failures, 0 lost-without-failing).
  - 5 of 5 consecutive boots with existing `save:/SYSTEM_DATA` passed cleanly after the boot deadlock cut (0 `[RED]` lines).
  - Baseline 30 fps (`DM_PRESENT_INTERVAL=game`) and 60 fps (`present_interval display`, `fps_target 60`) runs from boot through the opening movie, title screen (`ver. 1.03`), opening cutscenes, and the first playable field (walking, camera rotation, menu): 0 `[RED]` lines, 0 missing shaders, 0 texture type mismatches; screenshots inspected and 2 s walk distance matched between 30 and 60 fps.
  - Structural patch locator verified offline on base 1.0.0 (`main` build `53914bb2…`, matched at `main+0x132620`).

## Open

- Final Mac app bundle (`--platform mac-app`) and iOS IPA (`--platform ios`) were skipped as requested; iOS is untested.
- Not reached: battle, synthesis, saving in the atelier, later paintings; audio output on speakers was not listened to.
- Only update 1.0.3 is registered in `game.tsv` (base 1.0.0 builds from a derived profile and matches the [shared engine patch](../../tools/engine_patches.py)).
