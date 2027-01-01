# High On Life (`0100C1101EE5A000`)

Update `v327680` (display version `1.0.5`). Unreal Engine 4 (`4.26 / 4.27` `FMallocBinned3`, project `Oregon`), Wwise, Bink 2, `NintendoSDK_movie`, Nintendo SDK 18.3.2, and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`.

**Mac opening verified.** On 2026-12-25, the Mac development build (`Xcode 27.3` / `27C47`, Apple M4 Pro `Mac16,7`, macOS 27.3.1, `2560×1440` drawable with a `1920×1080` swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_SHOW_FPS=1 DM_FPS_TARGET=60 DM_ALIAS_SIZE=0x118000000`) booted cleanly from a fresh save through the splash logos, Bink 2 intro videos, the *Buck Thunder II: Xenoslaughter* title screen and difficulty menu, and into live 3D first-person opening gameplay with the elevator doors opening onto the first corridor and HUD control prompts. The run logged zero `[RED]` diagnostics, zero crashes, persisted save files (`Slot0` and `Slot0_Swap`), and clean audio across `audren` (`audio #0`, 8 channels) and `OutputStream` (`audio #1`, 2 channels, 0 underruns across 18,000 callbacks on each). Resident memory settled at `3,886 MB` (`1,259 MB` GPU allocated) in opening gameplay. Later gameplay, combat, the base game alone (`v0`), final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

The game defaults to 30 fps via Unreal's `t.MaxFPS` (`30`) and `rhi.SyncInterval` (`2`). The profile sets `fps_target 60`, using the shared engine-wide Unreal CVar matcher (`dm/tools/ue_cvar.py` and `dm/host/hle_fpslock.c`) to raise `t.MaxFPS` (`30 → 60 fps`) and lower `rhi.SyncInterval` (`2 → 1 vsyncs`) on both the game and render threads with no game-specific code or build-ID addresses. Select 30 fps in the launcher's Frame rate setting, or pass `DM_FPS_TARGET=0`, to keep the game's native 30 fps cap.

Measured in the Mac development host on an Apple M4 Pro (`Mac16,7`, macOS 27.3.1, `2560×1440` drawable / `1920×1080` swapchain):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Title screen / difficulty menu | `fps_target 60`, 5 × 300-frame windows (frames 1,800–3,000, visible window) | 59.8 | 16.72 / 16.90–16.94 ms | 3.89–4.72 / 5.18–6.36 ms |
| Opening 3D gameplay (*Xenoslaughter*) | `fps_target 60`, 6 × 300-frame windows (frames 3,900–5,400, visible window) | 59.1–59.8 | 16.63–16.75 / 18.48–20.97 ms | 7.18–7.75 / 10.28–11.38 ms |
| Opening sequence (baseline, headless) | Native 30 fps (`DM_WINDOW=0`), 1 × 300-frame window (frame 1,500) | 30.0 (32.0 window avg across transition) | 33.37 / 34.57 ms | 3.02 / 3.49 ms |

## Shaders

- The Unreal shader decode extracted `20,800` LZ4-compressed shader entries from `ShaderArchive-Global-SF_GLSL_SWITCH.ushaderbytecode` (`1,582`) and `ShaderArchive-Oregon-SF_GLSL_SWITCH.ushaderbytecode` (`19,218`), which deduplicated to `20,251` unique NVN shaders (`18,670` game material shaders and `1,581` global shaders: `7,591` vertex, `11,453` pixel, `1,110` compute, `97` geometry).
- All `20,251` of `20,251` shaders translated and compiled cleanly for the Mac on chain `db333cfca3b9` (`1,497` readable-tile, `1,917` shadow-input, `11,416` alpha/logic-op, `7,414` pulling, and `7,591` bias-clamp side libraries; `0` translation or Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `1,472` pipeline lines from `1.0.3` inbox captures) prewarmed `65` shaders (`1,307` render pipelines and `165` compute pipelines) in `65.8 ms` with `0` shader keys missing from `shader_map.tsv`; offline pipeline prebuild finished in `23 s`.
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 80 MiB of system resource (`sys_resource 0x5000000`). The shared SDK matchers shrink the `AddressRegionManager` node area (`sdk+0x13be4c`, `sdk+0x13bee0`) and align 4 MiB+ regions to 2 MiB (`sdk+0x13c034`, `sdk+0x13c03c`, `sdk+0x13c040`) to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x14ef9d0`, size store `main+0x14efe5c`, `AllocateAddressRegion` at `main+0x14efe60`), `FMallocBinned3` (constructor `main+0x1551620` called at `main+0x14f02f4`, vtable `main+0x60b34b8`, running on a host malloc zone up to `1.25 GB` in use), `nvn.NumBufferedFrames` (`main+0x66baadc`, 4 copies), and the frame-rate console variables (`t.MaxFPS` at `main+0x7784120`, `rhi.SyncInterval` at `main+0x7254088`, `r.Streaming.PoolSize` at `main+0x7781e40`, `UEngine::FixedFrameRate` at `[main+0x77837e8]+0x7a8`).
- Under `DM_ALIAS_SIZE=0x118000000`, the host sized Unreal's 62 GiB engine reservation to `4.06 GB`, and mapped alias memory peaked at `+1.26 GB` (`1.00 GB` mapped) through opening gameplay.

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with the game's NSP folder and `--platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`; add `DM_METAL_HUD=1` to show the Metal HUD). Press **A** at the *Buck Thunder II: Xenoslaughter* prompt, confirm the difficulty with **A**, and move out of the elevator into the opening corridor with the left stick.
