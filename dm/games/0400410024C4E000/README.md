# High On Life 2 (`0400410024C4E000`)

Switch 2 base `v0` (display version `1.0.9`). Unreal Engine 5 (`++UE5+Washington_TMU`, 5.5 / 5.6 `FMallocBinned3`), Wwise, Bink 2, Oodle, DLSS, `NintendoSDK_movie`, Nintendo SDK 20.5.17 (Ounce), and NVN2. The host loads `main`, `subsdk2` (`NintendoSDK_movie`), and `sdk` (supplying DLSS from `subsdk0` via MetalFX and CUDA from `subsdk1` on the host), and mounts the 10 supplied license-only add-ons (`0400410024C4F001`–`0400410024C4F00A`, indices 1–10).

**Mac opening alley first-person gameplay verified.** On 2026-12-25, the Mac development build (`Xcode 27.3` / `27C47`, Apple M6 16 GB, macOS 27.3, `1920×1080` game output with MetalFX temporal upscaling from `1904×1072` substituting for DLSS) booted cleanly from a fresh save through the intro splash screens, title screen, main menu, save-slot and difficulty selection, and live 3D first-person gameplay in the opening alley (walking forward, camera look, volumetric neon lighting, floor reflections, HUD prompts, and persisted save files `Slot0` / `Slot0_Swap`), with zero `[RED]` lines, zero crashes, and clean audio across `audren` (`audio #0`, 8 channels) and `OutputStream` (`audio #1`, 2 channels, 0 underruns across 188,000 callbacks). Resident memory settled around `6.25–6.46 GB` (`3.48–3.58 GB` GPU allocated) in first-person gameplay. Later areas, combat, Ares retro minigames, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

The game caps itself at 30 fps via Unreal's `t.MaxFPS` (`main+0xa33c410`). The profile sets `fps_target 60`, which uses the shared engine-wide Unreal CVar matcher (`dm/tools/ue_cvar.py` and `dm/host/hle_fpslock.c`) to raise both the game-thread and render-thread copies of `t.MaxFPS` from `30` to `60` with no game-specific code or build-ID addresses.

Measured in the Mac development host on an Apple M6 (16 GB, macOS 27.3, `1920×1080` game output via MetalFX temporal upscaling from `1904×1072`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`):

| Scene | Mode / sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Title screen / main menu | `fps_target 60`, 5 × 300-frame windows (frames 1,200–2,400) | 59.4–59.8 | 16.66–16.73 / 17.19–17.56 ms | 2.59–5.97 / 4.94–7.21 ms |
| Opening alley (3D first-person gameplay) | `fps_target 60`, 5 × 300-frame windows (frames 36,600–39,300) | 59.2–59.9 | 16.63–16.79 / 22.56–25.49 ms | 9.53–11.16 / 10.77–12.47 ms |
| Opening alley (after movement & look) | `fps_target 60`, 7 × 300-frame windows (frames 54,600–56,400) | 59.8 | 16.71–16.74 / 17.63–17.89 ms | 6.94–6.98 / 7.90–8.14 ms |
| Title screen (baseline, headless) | Native 30 fps, 1 × 300-frame window (frame 900) | 29.9 | 33.42 / 34.53 ms | 6.31 / 7.49 ms |

## Shaders

- The Unreal shader decode extracted `165,767` shader entries from the three IoStore shader code archives (`ShaderArchive-Global` and `ShaderArchive-HighOnLife2_Chunk0..1`), which deduplicated to `60,647` unique NVN2 shaders (`56,432` game material shaders and `4,215` global shaders: `9,817` vertex, `45,082` pixel, `5,734` compute, `14` geometry).
- All `60,647` of `60,647` shaders translated and compiled cleanly for the Mac on chain `db333cfca3b9` (`8,223` shadow-input, `34,820` alpha/logic-op, `9,535` pulling, and `9,817` bias-clamp side libraries; `0` translation or Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `2,994` pipeline lines from 1.0.9 inbox captures) prewarmed `3,545` shaders (`2,641` render pipelines and `353` compute pipelines) with `0` shader keys missing from `shader_map.tsv` and `0` new pipelines recorded during the opening gameplay test; offline pipeline prebuild finished in `35.9 s` (`0` failed).
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 40 MiB of system resource (`sys_resource 0x2800000`). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14df18`, `sdk+0x14dfa4`) to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x116e0`, size store `main+0x11b60`, `AllocateAddressRegion` at `main+0x11b64`), `FMallocBinned3` (constructor `main+0x8b840` called at `main+0x11b80`, vtable `main+0x7ea2310`, running on a host malloc zone up to `1.25 GB` in use), and the frame-rate console variables (`t.MaxFPS` at `main+0xa33c410`, `rhi.SyncInterval` at `main+0xa1fdfc8`, `r.Streaming.PoolSize` at `main+0xa33a068`, `UEngine::FixedFrameRate` at `[main+0xa33af18]+0xbf8`).
- During the opening sequence and first-person gameplay, mapped alias memory reached `+3.76 GB` (`2.50 GB` mapped), within the profile's `4.375 GiB` (`0x118000000`) alias budget. A 35-second headless boot under `DM_ALIAS_SIZE=0x118000000 DM_FPS_TARGET=60` confirmed `[mem] Unreal's engine region: 62.00 GB asked, 4.06 GB of address space, what the alias region has room for` and reached frame 1,800 at `59.8 fps` with zero `[RED]` lines.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` on the title screen, choose `New Game`, pick a save slot and difficulty with `A`, and move through the opening alley with the left and right sticks.
