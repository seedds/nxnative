# Darksiders Warmastered Edition (`0100E1400BA96000`)

Base release 1.0.0 (`v0`), SDK 5.6.0. Vigil Games / Kaiko's engine (Keen framework, Havok, FMOD, Scaleform) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac with a 60 fps target in High Quality (1920×1080): intro logo movies, title screen, Main Menu, New Game / Difficulty selection, Autosave prompt, opening lore movie with subtitles, active playable control of War in the burning city (movement, camera, Chaoseater combat, Pause and Options menus), and Continue reload from autosave. iOS is untested.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares no system resource: no virtual address memory; `nninitStartup` sets a heap of 3.14 GB in the 3.25 GB heap region |
| `depth_mode zero` | `game.tsv` | the game sets `NVN_DEPTH_MODE_NEAR_IS_ZERO` at boot; offline pipeline bases use `main0_z` |
| `pad_layout full` | `game.tsv` | a 3D action-adventure game: left stick moves, right stick turns the camera; `main` does not import touch or motion APIs |
| `present_interval display`, `fps_target 60` | `game.tsv` | the default High Quality mode sets NVN present interval 2 (30 fps at 1920×1080), while the engine is delta-time driven (and has an in-game 60 fps High Performance mode); display pacing runs High Quality at 60 fps at 1× speed |
| Keen `KPKl` / `bKPK` aPLib archive reader | `dm/gfx/tools/shader_split.py` (`keen_pak_shaders`, `aplib_decompress`) | `main` embeds 77 built-in engine `BNSH` shaders (Scaleform UI, video, FXAA, bloom, post-processing) inside `/linkedresourcespakfile` ([Keen PakFileDevice archives](../../../docs/reference/shaders.md#kaiko--keen-pakfiledevice-kpkl--bkpk-archives)) |

No host changes or game-specific rewriter patches are needed. The shared SDK address-region cuts (`dm/tools/sdk_patches.py`) match automatically on `sdk` build `d32250c3…`.

## Found on this game

- [Kaiko / Keen PakFileDevice (`KPKl` / `bKPK`) archives](../../../docs/reference/shaders.md#kaiko--keen-pakfiledevice-kpkl--bkpk-archives): `main` embeds 77 built-in engine `BNSH` shaders in a 4 KiB block-compressed aPLib `KPKl` archive (`/linkedresourcespakfile`).

## Files and shaders

- RomFS: 686 files, 13.12 GB (`media/*.oppc` 618 `OBPK` packs, `media/streams.ospc` 1.67 GB FMOD `FSB4`, `media/scripts.obsp` 26.5 MB, `media/pc.mnfst`, `media/worlds.mnfst`, 63 `videos/*.mp4` totaling 7.53 GB, and `/darksiders.shadercache` 125 MB). `romfs_marker` is `media/streams.ospc`.
- 13,260 unique shaders (7,963 vertex, 5,297 pixel, 0 compute): 13,196 from `BNSH` entries in `/darksiders.shadercache` and 64 unique from the 77 `BNSH` entries in `main`'s embedded `KPKl` archive. All 13,260 compiled cleanly for macOS (0 failures, 0 undecoded bindings, 0 runtime driver-bank reads, 0 lost-without-failing).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz), 176 rows: 1 inbox row + 175 rows recorded across boot, movies, menus, and burning-city combat) prebuilt with 0 failures; 0 missing shaders (`DM_NVN_SHDUMP` empty).

## Display, input and movies

- The swap chain initializes at 1920×1080 (`format 0x38`, 3 active textures, upper-left origin, near=0 depth). Screenshots during testing were taken with `DM_NVN_SHOT_OUT=1280x720`.
- Intro logos and the opening lore movie decode H.264 1920×1080 and 44.1/48 kHz AAC through `NintendoSDK_movie` (`subsdk0`). FMOD opens 6-channel surround audio (`audio #0`, 4,000 callbacks with 0 underruns / 0.0 ms zero-padded) alongside movie audio outputs (2,000 callbacks with 0 underruns).
- Controller-only input (`FullKey`, `JoyDual`, `Handheld`); `main` does not import touch, motion, mouse, or keyboard APIs.

## Frame rate

- In-game **Video Options → Performance Mode** defaults to **High Quality** (1920×1080, NVN present interval `2` = 30 fps at `main+0x8c7f24` and `main+0x8cb708`); **High Performance** targets 60 fps at lower resolution.
- Because the engine is delta-time driven, [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) runs the default High Quality 1920×1080 mode at 60 fps (`present_interval display`, `fps_target 60`). Use `DM_FPS_TARGET=30` for a 30 fps cap or `DM_PRESENT_INTERVAL=game` for native pacing.
- **Measured on Apple M6 (headless, 1.0.0, `v0`):**
  - Native High Quality 30 fps (`DM_PRESENT_INTERVAL=game`): **29.7–29.9 fps** in active burning-city gameplay (frame time p50 **33.38–33.45 ms**, p95 **34.38–35.89 ms**, GPU p50 **2.60–3.41 ms**, p95 **5.08–5.59 ms**).
  - 60 fps profile (`present_interval display`, `fps_target 60`) in High Quality 1920×1080: **60.0 fps** locked across 10 consecutive 300-frame windows of active burning-city movement and combat (frame time p50 **16.64–16.66 ms**, p95 **17.04–21.12 ms**, NVN submit+present p50 **0.54–1.67 ms**, GPU p50 **3.89–6.94 ms**, p95 **4.57–9.78 ms**).
  - Memory on Mac: flat at **1,574–1,583 MB** resident and **1,056–1,073 MB** Metal GPU allocations across 6,000 frames (frames 6,600–12,600) in the burning city.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`; its last line runs the game.
- From the title screen: `A` on `START GAME`, `A` on `NEW GAME`, `A` on `NORMAL`, `A` on the Autosave notice; after the opening lore movie (`Plus` / `B` skips once skippable), War enters playable control in the burning city and writes an autosave (`svd_00_00`).
- Left stick moves, right stick rotates the camera, `Y` swings Chaoseater, `B` jumps, `Plus` pauses (with **Options → Video Options → Performance Mode**).

## Testing

- 2026-12-22, Mac (Apple M6, headless), 1.0.0 (`v0`):
  - `scripts/build_ipa_from_nsp.py --platform mac`: extracted 691 files (13.1 GB), rewrote `main`, `subsdk0` and `sdk`, split and compiled 13,260 of 13,260 shaders (13,196 from `/darksiders.shadercache`, 64 unique from `main`'s `KPKl` archive; 0 failures, 0 lost-without-failing).
  - Verified boot through intro movies, title screen, Main Menu, New Game difficulty selection, Autosave notice, opening lore movie with subtitles, active playable control of War in the burning city (movement, Chaoseater combat, camera rotation, Pause and Options menus), and Continue reload from autosave (`svd_00_00`) at both native 30 fps and 60 fps display pacing: 0 game `[RED]` lines, 0 missing shaders, 0 audio underruns across 6,000 real callbacks, and flat memory (~1.57–1.58 GB resident / ~1.06–1.07 GB GPU).

## Open

- Final Mac `.app` (`--platform mac-app`) and iOS `.ipa` (`--platform ios`) builds were skipped as requested; iOS is untested.
- Gameplay beyond the opening burning-city prologue (Straga boss fight, Crossroads, Twilight Cathedral, audible speaker check) has not been tested.
