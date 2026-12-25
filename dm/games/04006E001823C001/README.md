# Sonic Racing: CrossWorlds Nintendo Switch 2 Edition (`04006E001823C001`)

Switch 2 base package (`v0`, display version `2.01`) of *Sonic Racing: CrossWorlds* (the [original Switch edition](../01006E001823C000/README.md) has its own profile). Unreal Engine 5, CRIWARE, `NintendoSDK_movie`, Nintendo SDK 19.3.14 (Ounce), and NVN2 (`API 231.16`). The host loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`, rewrites the registered `EOSSDK-Switch2-Shipping.nro`, and reports and mounts all 15 supplied license-only add-on contents (`{1,2,3,4,5,6,7,8,10,12,20,21,22,27,99}`).

**Mac opening, 3D hub, and live E-Stadium Grand Prix race verified.** On 2026-12-25, the Mac development build (`Xcode 27.3` / `27C47`, Apple M6 `Mac18,5`, 16 GB, macOS 27.3, native `2560×1440` swap chain and drawable) booted cleanly from a fresh save through the CRI Mana opening movie, title screen (`2.01`), 3D hub, Grand Prix setup (Dodon Pa intro, racer, vehicle, class, and Donpa Grand Prix selection), and live E-Stadium gameplay (starting grid and driving down the track with speed HUD, ring pickups, reflections, and minimap), with 9 atomic save commits, clean stereo audio (`348,000` device callbacks on `audio #0`, `0` underruns), zero crashes, and zero shader errors. Across 101,700 frames, the only host `[RED]` line was one recovered zero-copy memory-pool allocation retry (`created at retry 1`) during E-Stadium load. Resident memory peaked at `5,819 MB` (`2,470 MB` GPU allocated). Full races, later tracks, multiplayer, final Mac app and iOS IPA builds, and iOS device runs remain unverified.

## Frame rate

Unlike the Switch 1 edition (which runs at 30 fps and needs a game-specific patch for 60 fps), the Switch 2 Edition runs natively at 60 fps (`present interval 1` at 60 Hz) across menus, the 3D hub, and races without any game-specific patch or `fps_target` override.

Measured in the Mac development host on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3, `2560×1440` swap chain and drawable, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`):

| Scene | Sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---:|---:|---:|
| Title screen | 5 × 300-frame windows (frames 4,800–6,300; steady windows) | 59.8–60.0 | 16.67–16.73 / 16.98–17.14 ms | 3.68–7.10 / 4.76–9.11 ms |
| 3D Main Hub | 5 × 300-frame windows (frames 50,100–51,300) | 59.8 | 16.70–16.73 / 17.00–17.06 ms | 6.45–6.57 / 8.21–8.83 ms |
| E-Stadium starting grid / intro | 5 × 300-frame windows (frames 88,800–90,000) | 59.8–60.0 | 16.66–16.72 / 16.92–17.82 ms | 6.86–7.46 / 9.19–10.47 ms |
| E-Stadium live race (warmed) | 5 × 300-frame windows (frames 100,500–101,700) | 59.8–60.0 | 16.66–16.71 / 16.86–17.36 ms | 6.35–7.07 / 8.87–10.63 ms |

## Shaders

- The Unreal Oodle shader decode extracted `235,470` shader records across 13 shader code archives (`ShaderArchive-Global` and `ShaderArchive-UNION_Chunk0..54`, `SF_GLSL_SAGE-SP_GLSL_SAGE`), deduplicating to `79,779` unique NVN2 shaders (`75,431` game material shaders and `4,348` global shaders: `15,014` vertex, `60,482` pixel, `4,277` compute, `6` geometry).
- All `79,779` of `79,779` shaders translated and compiled cleanly for the Mac on chain `db333cfca3b9` (`0` translation or Metal compile failures).
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `690` lines covering startup, hub, and E-Stadium) prepared `767` shaders (`538` render pipelines and `152` compute pipelines) in `3.17 s` on 12 workers with `0` shader keys missing from `shader_map.tsv`.
- The game selects near-zero depth via `nvnDeviceSetDepthMode` at boot; the profile sets `depth_mode zero` so prebuilt pipeline bases match.

## Address space

- The NPDM declares 20 MiB of system resource (`sys_resource 0x1400000`). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14a9d8`, `sdk+0x14aa64`) to fit the profile's 5 GiB guest block (`mem_reserve 0x140000000`, `mem_alias 0x118000000`).
- The shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x116e0`, size store `main+0x11b64`, `AllocateAddressRegion` at `main+0x11b68`), `FMallocBinned3` (constructor `main+0xa06e0` called at `main+0x11b84`, vtable `main+0x5d70480`, reaching `1.54 GB` in use on a host malloc zone), and the frame-rate console variables (`t.MaxFPS` at `main+0x79cc858`, `rhi.SyncInterval` at `main+0x788d228`, `r.Streaming.PoolSize` at `main+0x79ca5a8`, `UEngine::FixedFrameRate` at `[main+0x79cb310]+0xaa8`). No game-specific code patches (`patches.py`) are required.
- During the opening, 3D hub, and E-Stadium race, mapped alias memory reached `+3.00 GB` (`2.51 GB` mapped), within the profile's `4.375 GiB` (`0x118000000`) alias budget. A 25-second headless check under `DM_ALIAS_SIZE=0x118000000` with the persisted save and bundled prewarm manifest confirmed `[mem] Unreal's engine region: 62.00 GB asked, 4.06 GB of address space, what the alias region has room for` and exited cleanly with zero `[RED]` lines.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`). Press `A` on the title screen, choose **Play**, **1P**, **Grand Prix**, select Sonic, a vehicle, a speed class, and **Donpa Grand Prix** to enter E-Stadium.
