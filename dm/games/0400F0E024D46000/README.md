# Lies of P: Complete Edition (`0400F0E024D46000`)

The [profile](game.tsv) registers display version `1.13.0` (the supplied NUP is labelled `v131072`, base record `v0`, `36.74 GB`, with `1.13.2` shown on the title screen). The game uses Unreal Engine 4.27, Bink 2, `NintendoSDK_movie`, Nintendo SDK `20.5.21` (Ounce), and NVN2 API `231.30`.

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk2 sdk` | Loads the game, `subsdk2` (`NintendoSDK_movie`), and `sdk`; the host supplies the C / libc interfaces from `subsdk0` and `subsdk1`. |
| `sys_resource 0x8000000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | The NPDM requests 128 MiB of system resource for virtual address memory, with the 9 GiB Switch 2 application pool. The shared SDK matcher shrinks the [address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) from 1 GB to 62 MB (`sdk+0x14df78`, `sdk+0x14e004`). The shared Unreal matchers locate the 62 GiB engine reservation (`main+0x927fa0` in `nninitStartup`'s `0x927e84`, size store `main+0x927f9c`), `FMallocBinned3` (constructor `main+0x2ce8d1c`, called at `main+0xe9f10`, vtable `main+0x61c3d18`, slot 19), `nvn.NumBufferedFrames` (`main+0x693db78`, 4 copies), and the frame-rate console variables (`t.MaxFPS`, `rhi.SyncInterval`, `r.Streaming.PoolSize`, `UEngine::FixedFrameRate`). Alias usage peaked at `2.75 GB` mapped up to `+3.01 GB` across gameplay and the 1440p mode switch, within the profile's `4.375 GiB` alias region. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0 at boot; the offline pipeline bases match that entry point. |
| `fps_target 60` | Raises Unreal's `t.MaxFPS` from `30` to `60` in Picture Quality mode (and `rhi.SyncInterval` / `UEngine::FixedFrameRate` if set) via the shared engine matchers (`ue_cvar.py`, `ue_fixed_rate.py`), with no build-bound cuts; see [Frame rate](#frame-rate). |
| `romfs_marker LiesofP/Content/Paks/LiesofP-Sage.pak`, `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | Identifies the 79-file (`36.64 GB`) Unreal RomFS and splits the decoded LZ4 global and game shader archives. |

No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save).
- Booted cleanly through Language Settings, Brightness/HDR calibration, the auto-save warning, the Complete Edition benefit item popups, the 3D title screen (`1.13.2`), EULA, Settings, and into opening gameplay in the train car with HUD and controls, running `225,900` frames with zero crashes, zero hangs, and zero missing shaders.
- Switching live to Picture Quality mode recreated the NVN swapchain from `1920×1080` (`1536×864` DLSS / MetalFX temporal upscaling) to native `2560×1440` (`2560×1440` G-buffer, depth, DLSS / MetalFX, and swapchain). Note that the Mac host window opens at a `1280×720` Metal drawable by default (which Metal Performance HUD reports) until resized or fullscreened (`⌃⌘F`).
- Stereo 48 kHz audio (`audio #0` via `AudioRenderer` and `audio #2` via `OpenAudioOut`, 240 frames) completed `1,212,000` callbacks each (`0` underruns on `audio #2`; one transient burst of `12` underruns / `30.0 ms` on `audio #0` at callback `440,000`).
- Resident memory settled flat at `5.81 GB` (`4.39 GB` GPU allocated, `3.99 GB` residency set) with no growth across steady frames.

## Frame rate

Performance mode paces natively at 60 fps (`present interval 1`), while Picture Quality mode caps `t.MaxFPS` at `30` (`PP.Option.UseSyncInterval` is 0 on Switch 2, so `rhi.SyncInterval` and the NVN present interval stay `1`, and `UEngine::bUseFixedFrameRate` stays off). The profile sets `fps_target 60` using the shared Unreal engine matchers ([Unreal's frame limit and present interval, found by name](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name): `t.MaxFPS` at `main+0x761fdd0`, `rhi.SyncInterval` at `main+0x74d52b8`, `UEngine::FixedFrameRate` at `[main+0x7620030]+0x7a8`), raising `t.MaxFPS` `30 → 60` on both the game and render threads across TV and Handheld Picture Quality modes with no build-bound cuts (`DM_FPS_TARGET=0` restores the game's own 30 fps cap).

Measured in the Mac development host on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3`, `DM_WINDOW=1`):

- **Stock (`DM_FPS_TARGET=0`, chain `61b12039b76a`, 20 s `DM_NVN_TSV` windows):**

| Scene | Mode / resolution | Window | Average FPS | Frame p50 / p95 / p99 | GPU p50 / p95 |
|---|---|---|---:|---:|---:|
| Title screen | TV Performance: `1920×1080` (`1536×864` DLSS) | 1,200 frames / 20.04 s | 59.82 | 16.71 / 16.96 / 17.10 ms | 7.97 / 8.49 ms |
| Opening gameplay | TV Performance: `1920×1080` (`1536×864` DLSS) | 1,200 frames / 20.11 s | 59.64 | 16.67 / 17.44 / 17.99 ms | 10.44 / 11.50 ms |
| Opening gameplay | TV Picture Quality: `2560×1440` native | 600 frames / 20.00 s | 29.95 | 33.34 / 34.30 / 35.08 ms | 25.12 / 26.93 ms |

- **With `fps_target 60` (chain `8c76fb9e5c5b`, 300-frame steady windows on the same M6):**
  - TV Picture Quality (`2560×1440` native, `DM_OPMODE=1`, `TVMode=0`): title screen holds `59.8–59.9 fps` (frame p50 `16.69–16.71` / p95 `16.92–16.93 ms`, GPU p50 `14.27–14.54` / p95 `14.78–15.77 ms`); opening train-car gameplay unlocks from `29.95` to `40.4–41.1 fps` (frame p50 `24.29–24.39` / p95 `26.13–26.62 ms`, GPU p50 `24.11–24.30 ms`, GPU-bound at native 1440p on the base M6).
  - Handheld Picture Quality (`1920×1080` native, `DM_OPMODE=0`, `HandheldMode=0`): opening train-car gameplay rises from `29.9 fps` (`DM_FPS_TARGET=0`, frame p50 `33.39–33.40 ms`, GPU p50 `13.19–13.21 ms`) to `59.5–59.8 fps` (`fps_target 60`, frame p50 `16.65–16.71` / p95 `17.90–18.16 ms`, GPU p50 `10.74–13.86` / p95 `14.15–15.15 ms`).
  - **Game speed:** an unobstructed 1.5 s walk (`LLeft~1.5`) down the opening train aisle in Handheld Picture Quality mode lands at the same spot at `29.9 fps` (`DM_FPS_TARGET=0`) and `59.5–59.8 fps` (`DM_FPS_TARGET=60`).

## Shaders

- Decoded `92,975` LZ4-compressed records (`ShaderArchive-Global-SF_GLSL_SAGE.ushaderbytecode` 4,236 and `ShaderArchive-LiesofP-SF_GLSL_SAGE.ushaderbytecode` 88,739), yielding `53,382` unique shaders (`12,956` compute, `110` geometry, `33,268` pixel, `8` stock UE4 global ray-tracing modules, `7,040` vertex; `50,559` game and `2,823` global).
- On chain `61b12039b76a` (inputs `270a5f056ebb`), `53,374` of `53,375` compiled cleanly for Mac (`0` raster or compute failures; `2,508` shadow-input, `32,905` alpha/logic-op, `6,626` pulling side libraries); `1` ray-tracing library (`8` stock UE4 global RT modules) was skipped (`unsupported executable entry kind`), as in [Unsupported ray-tracing modules in full shader builds](../../../docs/reference/shaders.md#unsupported-ray-tracing-modules-in-full-shader-builds).
- The bundled `pso_manifest.tsv.gz` (`810` inbox prewarm lines from `1.13.0`) prebuilt cleanly in `30.6 s` (`492` render pipeline bases, `269` compute pipelines, `0` failed) and loaded in `0.22 s` at boot.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <game folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Confirm Language Settings (`A`), Brightness (`A`), the auto-save notice (`A`), and the Complete Edition item popups (`A`), then press `A` on the title screen, accept the EULA (`A`), and start a New Game. Resize or fullscreen the window (`⌃⌘F`) to view the `1920×1080` or `2560×1440` output above the default `1280×720` window size.

## Open

- Native ray-tracing execution for the eight stock UE4 global RT modules remains unsupported (the game makes zero runtime RT API calls; left skipped in full shader builds as in [Unsupported ray-tracing modules in full shader builds](../../../docs/reference/shaders.md#unsupported-ray-tracing-modules-in-full-shader-builds)).
- Later chapters, combat beyond the opening, save reload, final Mac `.app` and iOS `.ipa` builds, and iOS device runs remain unverified.

## Found on this game

- [Sub-32-bit integer buffer textures read through wrapped 1D pools](../../../docs/reference/rendering.md#sub-32-bit-integer-buffer-textures-read-through-wrapped-1d-pools) (eliminated the 7 `[RED] [pool-type]` lines on `format 0x8` `NVN_TEXTURE_TARGET_BUFFER` textures and their silent zero reads).
- [Texture-only ordinary pools in `gmem_map` and unbounded hoisted geometry scratch](../../../docs/reference/memory.md#texture-only-ordinary-pools-in-gmem_map-and-unbounded-hoisted-geometry-scratch) (eliminated both ~120 ms `slow residency commit` sources; title-screen residency set dropped from `2,861 MB` to `2,084 MB`, `gmem_map-only` resident pools from `927 MB` to `126 MB`, and steady geometry scratch from `338.7 MB` to `201.4 MB`).
