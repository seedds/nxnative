# EA SPORTS FC 27 — Nintendo Switch 2 (`0400CE0025D42000`)

Switch 2 base package (`v0`, display version `1.8f.d0b6`) of *EA SPORTS FC 27* (the [original Switch release](../0100C49025D3E000/README.md) has its own title ID and NVN renderer). **Frostbite 2025.1.2** (`Info_Sprout_retail.BuildSettings`, `Data/Sprout` and `Patch/Sprout` superbundles with Oodle Leviathan compression), Nintendo SDK `22.2.0` (`Ounce`), and NVN2 (`API 231.40`). The host loads `main` (`171.5 MB` text) and `sdk`, and collects and rewrites `Engine.Render.Core2.PlatformNvn2.nro` from the RomFS; `subsdk0` (`NintendoSDK_DLSS`) and `subsdk1` (C / libc) are not loaded.

**Mac opening, 3D menus, and Kick Off Classic Match verified.** On 2026-12-26, the Mac development build (`Xcode 27.3` / `27C47`, Apple M6 16 GB, macOS 27.3, `1920×1080` swap chain) booted cleanly from a fresh save through Accessibility Settings, the title screen, offline notice, User Agreement, favourite-team setup, the 3D main menu and Paris street idle scene, Kick Off setup, and live Classic Match gameplay (Atlanta United vs Orlando City at Mercedes-Benz Stadium, passing and mid-field play past `10:05` match time) with 4 atomic save commits, clean stereo audio (`128,000` callbacks on `audio #0`, `0` underruns after startup), zero crashes, and zero shader misses. Full matches, other modes and stadiums, local multiplayer, final Mac `.app` / iOS `.ipa` builds, and iOS device runs remain unverified.

## Found on this game

- [Frostbite's simulation rate, found by name](../../../docs/reference/frame-rate.md#frostbites-simulation-rate-found-by-name): `SimulationTimeSettings` registers its `TypeInfo` via an out-of-line constructor call (`adrp`/`add x1 = record`, `x0 = type info`, `bl`), handled generally by `fb_find_ctor_ti` in `dm/host/hle_fpslock.c`.
- [Ampere BRX / BRXU tracking across GPR and uniform destination registers](../../../docs/reference/shaders.md#ampere-brx--brxu-tracking-across-gpr-and-uniform-destination-registers): 3 compute shaders (`4cf8245646804124`, `5bc5600789f88d9a`, `06b9b728c3acbfbe`) had `R2UR UR12, R1` between `LDC R12, c[0x1][R12]` and `BRX R12`; fixed generally in `DecoderAmpere.cs` / `InstEmitAmpere*.cs` (resolved: all 3 now translate and compile cleanly for Mac and iOS).
- [Buffer textures over unmapped pages of a sparse virtual pool](../../../docs/reference/nvn-objects.md#buffer-textures-over-unmapped-pages-of-a-sparse-virtual-pool): match load bound a 6,592-byte `format 0xa` `TARGET_BUFFER` texture on an unmapped sparse page (`+0x49b1100`), previously logging `[RED] buffer texture storage is not in a memory pool ... page not mapped0, in no run`; fixed generally in `tex_buffer()` / `nvn_vpool_note()` (resolved).
- [Serial async-compute ping-pong, mipmap copy chains, compute/slot argument patching, and wide-MRT pass splits](../../../docs/reference/frame-rate.md#serial-async-compute-ping-pong-mipmap-copy-chains-computeslot-argument-patching-and-wide-mrt-pass-splits): head-to-head headless Classic Match (ATL vs ORL, Apple M6, chain `39f822ea1a25`, steady 1,199 vs 1,651 frames) dropped GPU p50 / p95 from `7.39 / 9.50 ms` to `6.95 / 8.20 ms` (`-6.0% / -13.7%`), `gpuprof` render passes from `66` to `35`, `@args_enc` from `1,025` to `485`, replay `sub_cpu_ms` p50 / p95 from `2.73 / 3.30 ms` to `2.54 / 2.77 ms` (`sub_instr` `28.63 → 26.43 M`), and total process CPU from `31.3` to `25.7 ms/frame` (`-17.9%`).

## Frame rate

The game runs at 30 fps natively (`present interval 2`, `SimulationTimeSettings.ForceSimRate = 30`, `MaxSimFps = 30`). The profile defaults to `fps_target 60`; `DM_FPS_TARGET=0` restores native 30 fps. `hle_fpslock.c` locates `SimulationTimeSettings` (`main+0xd5358f0`, `ForceSimRate +0x38`, `MaxSimFps +0x34`), its `TypeInfo` (`main+0xef5e628`, registered by `bl main+0x36c0dd0` at `main+0x6a57994`), and its instance cache (`main+0xef5bca8`), updating both fields to `60` while the engine-limiter present cap overrides the interval. Like [EA SPORTS FC 26 Switch 2](../0400C460219B2000/README.md#frame-rate), there is no separate paired `30.0` frame regulator store and no build-specific patch is needed.

During live Classic Match gameplay (Atlanta United vs Orlando City, 6-minute halves), the match clock advanced from `08:50` to `10:05` in `10.01` real seconds (`75.0` match seconds vs `75.08` expected at 1× speed).

Measured on Apple M6 (16 GB, macOS 27.3, chain `f45daa4a9e3c`, `1920×1080` swap chain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1` for 60 fps; headless `DM_FPS_TARGET=0` for 30 fps):

| Scene | Mode | Sample | Reported FPS | Frame p50 / p95 | GPU p50 / p95 |
|---|---|---|---:|---:|---:|
| Title / startup menus | 60 fps (default) | 5 × 300-frame windows (frames 1,200–2,700) | 60.0 | 16.66–16.69 / 17.28–17.41 ms | 6.08–6.49 / 8.62–9.25 ms |
| 3D Main Menu / Paris scene | 60 fps (default) | 5 × 300-frame windows (frames 9,300–10,500) | 60.0 | 16.65–16.69 / 17.38–17.56 ms | 8.31–8.90 / 9.93–10.77 ms |
| Classic Match (Mercedes-Benz Stadium) | 60 fps (default) | 9 × 300-frame windows (frames 36,000–38,400) | 59.3–60.1 (60.0 steady) | 16.63–16.71 / 17.94–18.25 ms | 6.73–7.07 / 8.79–9.61 ms |
| Startup / Accessibility menus (native 30 fps) | 30 fps (`DM_FPS_TARGET=0` / unpatched boot) | 300-frame startup window (`DM_ALIAS_SIZE=0x2c0000000 DM_FPS_TARGET=0`) and steady menu windows (frames 1,200–3,900) | 30.0 | 33.33–33.40 / 34.24–35.35 ms | 1.06–7.86 / 8.06–10.46 ms |

## Shaders

- `shader_split.py` (`frostbite.py`, decoded with the game's Oodle decoder in the Mac host) extracted `14,125` unique NVN2 shaders (`5,663` compute, `5,179` pixel, `3,283` vertex; `14,042` in `Data`, `83` in `Patch`). All shader keys matched at runtime without `shader_key_skip`.
- On chain `f45daa4a9e3c` (Xcode `27.3`), `14,122` of `14,125` shaders translated and compiled cleanly for the Mac (`0` compile failures, `0` undecoded slots); the 3 remaining compute shaders (`4cf8245646804124`, `5bc5600789f88d9a`, `06b9b728c3acbfbe`) failed with `Ampere 949 at 0x1200: BRX with no target found in the c1 jump table` and are resolved on chain `39f822ea1a25` (all 3 translate and compile cleanly for both Mac and iOS).
- The game calls `nvnDeviceSetDepthMode` with `near = 0`; the profile sets `depth_mode zero`.
- The bundled prewarm seed list (`pso_manifest.tsv.gz`, `1,504` records: `1,145` render, `359` compute — merging the `1,482` inbox rows with `22` additional pipelines from startup, menus, and Kick Off Classic Match) matched the build's `shader_map.tsv` with `0` missing shader keys (`1,285` shaders / `1,126` render / `356` compute prewarmed in `435.2 ms` for the inbox list; `1,032` shaders / `760` render / `326` compute in `385.2 ms` for the session capture).

## Address space

- The NPDM declares 20 MiB of system resource (`sys_resource 0x1400000`), and `main` requests a `1.77 GiB` heap (`1.875 GiB` heap region). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x16ba48`, `sdk+0x16bad4`).
- On the Mac's 128 GiB alias region, Frostbite's address-region reservations reached `+5.75 GiB` at startup, `+6.75 GiB` at the 3D main menu, and `+9.75 GiB` (`4.76 GiB` mapped) during the Classic Match; resident memory settled at `7,321–7,742 MB` (`4,060–4,096 MB` GPU allocated). The profile reserves `11 GiB` for alias regions (`mem_reserve 0x358000000`, `mem_alias 0x2c0000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `13.375 GiB` total). A headless check under `DM_ALIAS_SIZE=0x2c0000000` with the bundled prewarm list booted cleanly. Unlike FC 26 Switch 2, no 39-bit allocator truncation fault was observed and `mem_39bit` is not needed.

## Driving it on the Mac

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py "<NUP folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`). On first boot, press `A` through Accessibility Settings, title, offline notice, User Agreement, and favourite-team setup to reach the main menu; move down to **Kick Off** and press `A` to start an offline Classic Match.
