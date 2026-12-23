# 30XX (`010059B017F9E000`)

The [profile](game.tsv) registers Switch update `1.3.6` (`v851968`) over the base NSP (`v0`). It uses Batterystaple Games' custom C++ engine, FMOD Studio audio, Nintendo SDK `13.3.5`, and OpenGL (EGL).

## What it needs

- **Module layout (`main subsdk0`)**: the title packages `nnSdk` (`NintendoSdk_nnSdk-13_3_5`) and `NintendoSDK_NVN-13_3_5` inside `subsdk0` rather than a module named `sdk`. The host supplies EGL and OpenGL (`dm/gfx/gl/hle_gl.m`), so `subsdk1` (`NintendoSDK_OpenGL`) and `subsdk2` (`GLSLC`) are not loaded.
- **No virtual address memory (`sys_resource 0x0`)**: the NPDM declares `0 MB` of system resource (`IsVirtualAddressMemoryEnabled` is false), and `nninitStartup` allocates a `2.93 GB` heap inside the `3.25 GB` heap region (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). The shared SDK rewriter applies the `AddressRegionManager` node-area (`subsdk0+0x37c140`, `0x37c1dc`) and `AllocateAddressRegion` alignment (`subsdk0+0x37c334`, `0x37c33c`, `0x37c340`) cuts.
- **No game-specific code patches**: no `patches.py`, `gl_capture.tsv`, or host overrides are needed.

## Shaders

`gl_shaders.py` translates all `112` RomFS `.glsl` files under `/shaders/essl/bin/` into `55` deduplicated Mac Metal shaders (`10` vertex, `45` fragment; `gl_shaders.metallib`) in 4 s with zero failures (Glslang `11:16.7.0`, SPIRV-Cross `41c2648`, Apple Metal `32023.928`). No runtime shader capture is needed.

## Mac validation

Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1280 × 720` GL window surface) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`, both on the default Mac alias layout and with the compact iOS alias size (`DM_ALIAS_SIZE=0x10000000`) plus warm save reload:

- Booted cleanly to the title screen (`PLAY!`, `SETTINGS`, `DLC AVAILABLE!`, `v1.3.6`), loading screen, and opening stage gameplay (Ace) with responsive movement, jumping, and melee attacks (`8` pipelines on title, `15` pipelines in gameplay).
- Transactional save data (`save:`) mounted, committed atomically (`5` commits writing `20xxv103.key`, `20xxv90.stat`, and `30XXv001.sav`), and reloaded cleanly on the second run.
- Zero `[RED]` lines, zero `UNIMPL` calls, zero missing shaders, and clean `SIGTERM` exit (`rc=0`).
- Stereo 48 kHz audio (`240` frames/callback) ran with `0` underruns (`0.0 ms` zero-padded) across `50,000` callbacks in run 1 and `2,000` callbacks in run 2.
- Resident memory stayed flat: `1376 MB` footprint (`841 MB` Metal allocated; `1401` textures, `154` buffers / `56 MB`) on the title screen (frames 1,800–3,600), and `2623–2624 MB` footprint (`1824 MB` Metal allocated; `1590` textures, `638` buffers / `60 MB`) in opening stage gameplay (frames 5,400–14,400).

On the Mac keyboard (`J` = A, `K` = B, `I` = Y, `L` = X, arrows / WASD = movement), press A on **PLAY!** at the title screen to enter the opening stage.

## Frame rate

The game runs natively at 60 fps (`present interval 1`; no frame-rate patch needed). Measured on the Apple M6 Mac window (`1280 × 720` GL surface, counting `[gl] frame` emissions over wall time; display link reported `0` dropped/merged frames):

| Scene | Frames | Time | FPS |
|---|---:|---:|---:|
| Title screen (`DM_ALIAS_SIZE=0x10000000`, frames 300–900) | 600 | 10.033 s | 59.8 |
| Opening stage gameplay (frames 10,500–11,400) | 900 | 15.034 s | 59.9 |

Individual 300-frame windows measured **59.6–60.0 fps** on the title screen and **59.7–60.0 fps** in gameplay.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Base-only (`v0`), later biomes/bosses, Nina/co-op/multiplayer modes, and iOS runtime remain unverified.
