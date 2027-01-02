# Minecraft Dungeons II (`04000D9025B16000`)

The [profile](game.tsv) registers Switch 2 build `v0` (`.nup` `[v131072]`, display version `1.1.1.0`, `5.94 GB` / `61` RomFS files, `5.85 GB`). It runs Unreal Engine `5.6.1` (`SDK MW+EpicGames+UnrealEngine-5_6_1`, `FMallocBinned3`, `SF_GLSL_SWITCH2` / `SP_GLSL_SWITCH2` IoStore shader libraries), Havok `2025.1` (`Havok_Physics-2025_1`), Wwise, `NintendoSDK_movie` (`subsdk0`), `NintendoSDK_libcurl`, and `NintendoSDK_WebSocket` on Nintendo SDK `20.5.15` (Ounce / Switch 2) and NVN2 (device API `231.30`).

## What it needs

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `main` (`116.2 MB` text) imports from `subsdk0` (`NintendoSDK_movie`) and `sdk` (`nnSdk`). |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1400000` | `main.npdm` declares `20 MiB` of system resource (`IsVirtualAddressMemoryEnabled`) on the Switch 2's `9 GiB` pool. The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14df18`, `sdk+0x14dfa4`), and the shared Unreal matchers locate the `62 GiB` engine reservation (`nninitStartup` helper `main+0x14480`, size store `main+0x1490c`, `AllocateAddressRegion` at `main+0x14910`, clamped to `4.06 GB` under the `4.375 GiB` alias budget) and `FMallocBinned3` (constructor `main+0xb11c0` called at `main+0x14930`, vtable `main+0x8692898`). Mapped alias usage reached `+2.00 GB` (`0.75 GB` mapped simultaneously) in Escape from Squid Coast. |
| `romfs_marker Dungeons/Content/Paks/Dungeons-Switch2.ucas` | Identifies the Unreal IoStore RomFS (`Dungeons-Switch2.ucas` `5.5 GB`, `.utoc` `8.1 MB`, `.pak` `234.3 MB`, `global.ucas` `3.6 MB`, `44` `.mp4` movies). |
| `zip_store .cache:.headers:.mp4:.pak:.ttf:.txt:.ucas:.utoc:.metallib` | Stores already-compressed Unreal containers, `.mp4` movies, script caches, and Metal shader libraries without recompression. |
| `depth_mode zero`, `shader_groups ShaderArchive-Global-=global ShaderArchive-=game` | The game calls `nvnDeviceSetDepthMode` with `near = 0` at boot and ships two IoStore shader archives (`ShaderArchive-Global` and `ShaderArchive-Dungeons`). |

No game-specific rewriter cuts or host workarounds are needed. The shared Unreal CVar matcher (`ue_cvar.py`) also locates `t.MaxFPS` (`main+0xa70a840`), `rhi.SyncInterval` (`main+0xa579d50`), and `r.Streaming.PoolSize` (`main+0xa7004a8`); the Switch 2 build already runs natively at `60 fps` (`rhi.SyncInterval = 1`), so no `fps_target` override is set.

## Shaders and pipeline prewarm

- Unreal IoStore shader decode extracted `36,295` shader entries (`ShaderArchive-Dungeons` `31,801` and `ShaderArchive-Global` `4,494`), which `shader_split.py` deduplicated to `18,372` unique NVN2 stages (`3,578` vertex, `12,038` pixel, `2,752` compute, `4` geometry; `14,088` game, `4,284` global).
- All `18,372` of `18,372` shaders translated and compiled cleanly for the Mac development host on chain `e0152b317579` (`2,858` shadow-input, `10,138` alpha/logic-op, `3,449` pulling, and `3,578` bias-clamp side libraries; `0` failures, `0` undecoded bindings, `0` lost without failing; `3,673` Metal libraries reused, `16,699` compiled in `10:23` on an M4 Pro).
- The [prewarm seed](pso_manifest.tsv.gz) holds `417` pipeline rows (`372` render, `45` compute) recorded across the logo movies, 3D campfire title screen, first-run screens, offline lobby, intro cutscene, and Escape from Squid Coast opening. Offline prebuild (`DM_PSO_PREBUILD=tool`) compiled all `417` lines (`361` render / `351` bases, `45` compute, `0` failed) in `2.9 s`.

## Mac validation

Tested on 2027-01-02 on an Apple M4 Pro (`Mac16,7`, `48 GB`, macOS `27.3.1` build `26C91`, Xcode `27.3` build `27C47` / `metalfe-32023.928.1`, `3840 × 2160` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000`:

- **Fresh-save boot through Escape from Squid Coast (`26,400+` frames)**: booted cleanly through the `1920 × 1080` H.264/AAC intro movies (`NintendoSDK_movie`), 4K animated campfire title screen, first-run Accessibility, Brightness, and Terms of Service screens, online/offline selection (**Play Online** gracefully unavailable offline; selected **Play Offline**), LV 1 hero campfire lobby, `24 fps` in-engine intro cutscene (`Skip [B]`), and live 3D gameplay in **Escape from Squid Coast** (left-stick movement, camera tracking, minimap update, and weapon attack verified). Persisted `GlobalSaveDataDefault` and `Character*` save files, logged `0` `[RED]` lines, `0` `UNIMPL` calls, and `0` missing shaders, and exited cleanly on `SIGTERM` (`rc=0`, `3.165 s`, flushing `722` pipelines to the archive).
- **Audio**: `audio #0` (`audren` for logo movie) had `0` underruns across `4,000` callbacks; `audio #1` (`OutputStream`, Wwise) had `0` underruns (`0.0 ms` zero-padded) across every steady-state 2,000-callback window through `90,000` callbacks (two brief loading transitions logged `56` and `24` underruns during initial scene/world load).
- **Memory**: resident memory settled flat at `2,052–2,053 MB` (`556 MB` GPU) on the 4K title/lobby screens and `2,930–3,064 MB` (`871–1,007 MB` GPU; `2,698 MiB` footprint at frame `26,400`, alias peak `+2.00 GB`) in Escape from Squid Coast.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. From a fresh save: press `A` on the title screen, `X` on Accessibility, Brightness, and Terms of Service, `Right` + `A` for **Play Offline**, `A` on **Play**, and hold `B` to skip the intro cutscene into Escape from Squid Coast.

## Frame rate

The Switch 2 build runs natively at a locked `60 fps` (`rhi.SyncInterval = 1`) in menus, the campfire lobby, and live 3D gameplay; the in-engine intro cutscene paces itself at `24 fps`. Measured windowed at `3840 × 2160` on an Apple M4 Pro (`48 GB`, macOS `27.3.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000`, settled 300-frame host timing/power windows):

| Scene | Mode / frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Logo movie (`1920 × 1080`) | Native (`60 fps`, frames 600–1,200) | 59.6–60.0 | 16.64–16.70 / 17.90–18.16 | 0.60–0.61 / 0.92–1.03 |
| Title screen / campfire lobby (4K 3D) | Native (`60 fps`, frames 1,800–2,400; 17,700–18,900) | 59.8–60.0 | 16.65–16.66 / 17.34–17.60 | 6.91–7.56 / 8.82–11.54 |
| Opening in-engine cutscene (4K 3D) | Native (`24 fps`, frames 19,800–20,100) | 23.5–24.0 | 41.71–41.72 / 43.54–43.71 | 9.32–10.02 / 13.65–14.27 |
| Escape from Squid Coast (4K 3D gameplay) | Native (`60 fps`, frames 21,300–21,900; 24,600–26,400) | 60.0 | 16.65–16.67 / 17.83–17.98 | 6.84–7.03 / 8.14–9.01 |

## Found on this game

- [Clear-only attachment load elision, inactive depth-bounds load elision, buffer-backed texture residency redirect, and bindless-in-UBO handle-word reuse](../../../docs/reference/frame-rate.md#clear-only-attachment-load-elision-inactive-depth-bounds-load-elision-buffer-backed-texture-residency-redirect-and-bindless-in-ubo-handle-word-reuse) — cut Escape from Squid Coast attachment DRAM loads `305 → 275–276 MB/frame`, residency commits `509 → 38` per 300 frames (`−92.5%`), GPU p50/p95 `8.70/11.76 → 7.56/10.27 ms`, and NVN replay `10.15M → 9.70M` instructions/frame (`−4.4%`).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Combat, later missions, save reload across restarts, local co-op, and iOS runtime remain unverified. The Switch 1 build's two offline co-op/skin patches ([`0100A7C01B792000/patches.py`](../0100A7C01B792000/patches.py)) have not been tested or ported for this Switch 2 build (`1.1.1.0`).
