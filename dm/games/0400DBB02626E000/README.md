# HOT WHEELS INFINITE RUSH (`0400DBB02626E000`)

The [profile](game.tsv) registers Switch 2 base `v0` (display version `1.0.9`, `.nup` with 10 licence-only DLCs `0400DBB02626F001`–`0400DBB02626F00A`). It runs Unreal Engine `5.7.4` (`SDK MW+EpicGames+UnrealEngine-5_7_4`, `FMallocBinned3`), Wwise, Oodle, `NintendoSDK_movie`, `NintendoSDK_libcurl`, `NintendoSDK_libz`, Epic Online Services (`nro/EOSSDK-Switch2-Shipping.nro` via `ModuleInfo-Shipping.nrr`), Nintendo SDK `20.5.15` (Ounce), and NVN2 (`API 231.30`).

## What it needs

- **Module layout (`main subsdk0 sdk` + `nro/EOSSDK-Switch2-Shipping.nro`)**: `subsdk0` is `NintendoSDK_movie`. The rewriter collects and rewrites `nro/EOSSDK-Switch2-Shipping.nro` (`14.1 MB`, `238` imports bound at runtime), while the host's offline network/SSL/account boundary keeps Milestone and EOS services offline.
- **Memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x2800000`)**: `main.npdm` declares `40 MiB` of system resource (`IsVirtualAddressMemoryEnabled` is true). The shared SDK matcher shrinks `AddressRegionManager`'s node area (`sdk+0x14df18`, `sdk+0x14dfa4`), and the shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x130c0`, size store `main+0x1354c`, `AllocateAddressRegion` at `main+0x13550`) and `FMallocBinned3` (constructor `main+0xac100` called at `main+0x13570`, vtable `main+0x8644090`, running on a host malloc zone up to `3.01 GB` in use). Open-world Hot Wheels City loads reach alias `+5.51 GB` (`3.50 GB` mapped), which fits the Mac's `128 GiB` alias region and entitled iOS's `16 GiB` auto-probed alias region; forcing an unentitled `4.375 GiB` alias region (`DM_ALIAS_SIZE=0x118000000`) clamps Unreal's reservation to `4.06 GB` and triggers `FPlatformMemory::OnOutOfMemory` (`nn::diag::Abort` via `main+0x146b8` → `main+0x13ed0` → `main+0x139e4`) during track load.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` at boot.
- **60 fps target (`fps_target 60`)**: the game caps itself at `30 fps` via Unreal's `t.MaxFPS`; the shared Unreal CVar matcher (`ue_cvar.py`) locates `t.MaxFPS` (`main+0xbe5d8a8`), `rhi.SyncInterval` (`main+0xbd08b10`), and `r.Streaming.PoolSize` (`main+0xbe54b60`), lifting live driving cleanly to a locked `60 fps` (`59.8–59.9 fps`) with no game-specific code.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- Unreal IoStore shader decode extracted `50,363` shader entries (`ShaderArchive-hotwheels3_Chunk0` `43,822` and `ShaderArchive-Global` `6,541`), which `shader_split.py` deduplicated to `42,919` unique NVN2 stages (`13,897` vertex, `23,745` pixel, `5,275` compute, `2` geometry; `36,420` game, `6,499` global).
- All `42,919` of `42,919` shaders translated and compiled cleanly for the Mac development host on chain `c961160a56c1` (`12,825` shadow-input, `19,924` alpha/logic-op, `13,776` pulling, and `13,897` bias-clamp side libraries; `0` failures, `0` undecoded bindings, `0` lost without failing).
- [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) seeds `519` prewarm pipeline lines recorded across boot, title, Garage, Hot Wheels City flyover, and live driving.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`:

- **Fresh-save boot through live 3D Hot Wheels City driving (`12,300+` frames)**: booted cleanly through `Intro.mp4` (`1920 × 1080` VideoToolbox AVC + 48 kHz AAC), title screen, EULA, offline Milestone services dialog (`CANCEL`), 5-page initial setup wizard, 3D **Hot Wheels Garage** vehicle select (**Bone Shaker**), open-world **Hot Wheels City** flyover, **Basic Controls** popup, and live driving (`0` → `125 KM/H`, checkpoint `170m` → `120m` with tire smoke, reflections, shadows, and HUD). Verified all `10` licence-only DLCs mounted (`aoc1:`–`aoc10:`), `EOSSDK-Switch2-Shipping.nro` loaded (`238` imports bound), persisted saves (`Career`, `PlayerProfile`) reloaded across restarts, `0` `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, and clean `SIGTERM` graceful exit (`rc=0`, `0.071 s`).
- **Audio**: `0` underruns (`0.0 ms` zero-padded) across `54,000–60,000` callbacks (`240` frames each) on `audio #1` (`OutputStream`, Wwise) and `audio #3` (`audren`).
- **Memory**: settled flat in live Hot Wheels City driving at `9,412–9,469 MB` resident (`3,193–3,435 MB` GPU allocated, `5,876–6,484` residency set objects, `0` memory pressure warnings/criticals).

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. Press `A` on the title screen, `A` on the EULA / offline notice, `Down` + `A` on **Cancel** for Milestone services, `Plus` through the 5 initial settings pages, `A` to pick **Bone Shaker** in the Garage, `A` on **Basic Controls**, and hold `ZR` to drive.

## Frame rate

The game runs natively at a locked `30 fps` (`t.MaxFPS=30`) and lifts cleanly to a locked `60 fps` (`59.8–59.9 fps`) under `fps_target 60` (`t.MaxFPS=60`, `rhi.SyncInterval=1`). Measured windowed on an Apple M6 (`16 GB`, macOS `27.3`, `1920 × 1080` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1`, settled 300-frame host timing/power windows):

| Scene | Mode / frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Title screen / initial menus | Native 30 fps (frames 3,000–6,900) | 30.0 | 33.33–33.34 / 33.60–33.75 | 5.86–6.37 / 7.20–7.94 |
| 3D Hot Wheels Garage (vehicle select) | Native 30 fps (frames 14,700–15,600) | 29.8–30.0 | 33.33–33.34 / 33.50–33.78 | 7.39–9.00 / 12.52–13.92 |
| Hot Wheels City (live 3D driving) | Native 30 fps (frames 7,500–8,100) | 29.8–30.0 | 33.32–33.34 / 33.59–33.75 | 7.84–8.60 / 12.25–13.03 |
| Hot Wheels City (live 3D driving) | `fps_target 60` (`t.MaxFPS=60`, `rhi.SyncInterval=1`, frames 9,600–9,900; 10,800) | 59.8–59.9 | 16.67 / 16.88–16.99 | 7.10–7.45 / 8.56–9.34 |

## Found on this game

- [Interleaved and sub-region GPU-to-storage writebacks in `gsb_temp_dst`](../../../docs/reference/memory.md#interleaved-and-sub-region-gpu-to-storage-writebacks-in-gsb_temp_dst): during Hot Wheels City load, interleaved tile writebacks into three `13328 × 13328` (`175.7 MB`) Virtual Texture physical pools thrashed the 1-entry `gsb_temp_dst` cache (`73` duplicate `175 MB` buffers = `12,836 MB` shared-buffer residency, `kIOGPUCommandBufferCallbackErrorOutOfMemory` freeze at 25% load). Deduplicating active in-flight ranges in `g_gsb_tmp` eliminated the OOM (`12,836 → 320 MB` shared-buffer residency), scoping `gsb_temp_dst` to `gsb_written_span()` cut idle/load `gsb_temp_dst` residency adds `96,999 → 285–651 MB` (`−99.3%`), and splitting GOB-block-row-crossing sub-regions into per-band slices + isolating transient `gsb_temp_dst`/`up_big_src` buffers in `g_tmp_res` lifted active 60 fps Hot Wheels City driving (`35.8–38.8` VT tiles/frame) from `45.4–46.6` to `59.5–60.0 fps` (wired bytes `37.3–38.0 → 2.42–2.45 GB` / 300 frames, residency commits `814.8–848.5 → 193.8–199.1 ms`, `NVN submit+present` p50 `23.84–24.05 → 9.02–9.62 ms`, submit CPU `19.65–20.11 → 8.44–8.46 ms/frame`, CPU energy `141.6–144.6 → 82.6–83.6 mJ/frame`).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Open-world track loads reach alias `+5.51 GB` (`3.50 GB` mapped), so unentitled iOS (`4.375 GiB` alias limit) aborts during track load; entitled iOS (`16 GiB` auto-probed alias) and iOS runtime remain unverified.
- Races, events, challenges beyond the opening free-roam tutorial, and multiplayer/online menus remain unverified.
