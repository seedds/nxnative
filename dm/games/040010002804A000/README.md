# BRIGANDINE ABYSS (`040010002804A000`)

The [profile](game.tsv) registers Switch 2 base `v0` (display version `1.0.2`, `.nup` with 10 licence-only DLCs `040010002804B001`–`040010002804B00A`). It runs Unreal Engine `5.7.1` (`SDK MW+EpicGames+UnrealEngine-5_7_1`, `FMallocBinned3`), Bink 2, Oodle, `NintendoSDK_movie`, `NintendoSDK_libcurl`, Nintendo SDK `20.5.28` (Ounce), and NVN2.

## What it needs

- **Module layout (`main subsdk0 sdk`)**: `subsdk0` is `NintendoSDK_movie`.
- **Memory (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `sys_resource 0x1400000`)**: `main.npdm` declares `20 MiB` of system resource (`IsVirtualAddressMemoryEnabled` is true). The shared SDK matcher shrinks the `AddressRegionManager` node area (`sdk+0x14df78`, `sdk+0x14e004`), and the shared Unreal matchers locate the 62 GiB engine reservation (`nninitStartup` helper `main+0x13000`, size store `main+0x1348c`, `AllocateAddressRegion` at `main+0x13490`, clamped by the host to `4.06 GB` under the `4.375 GiB` alias budget) and `FMallocBinned3` (constructor `main+0xaaae0` called at `main+0x134b0`, vtable `main+0x5d9d0a0`, running on a host malloc zone up to `0.50 GB` in use). Mapped alias usage reached `+3.77 GB` (`2.26 GB` mapped) in the first tactical battle.
- **Depth mode (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with `near = 0` at boot.
- **60 fps target (`fps_target 60`)**: the game caps itself at `30 fps` via Unreal's `t.MaxFPS`; the shared Unreal CVar matcher (`ue_cvar.py`) locates `t.MaxFPS` (`main+0x8acb988`), `rhi.SyncInterval` (`main+0x8979a90`), and `r.Streaming.PoolSize` (`main+0x8ac2d20`), and `hle_fpslock.c` raises the cap to `60 fps` (`rhi.SyncInterval=1`) with no game-specific code.
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Shaders and pipelines

- Unreal IoStore shader decode extracted `31,114` shader entries (`ShaderArchive-BrigandineAbyss` `26,959` and `ShaderArchive-Global` `4,155`), which `shader_split.py` deduplicated to `20,278` unique NVN2 stages (`2,062` vertex, `13,728` pixel, `4,484` compute, `4` geometry; `16,307` game, `3,971` global).
- All `20,278` of `20,278` shaders translated and compiled cleanly for the Mac development host on chain `266fe5e2ddd4` (`1,493` shadow-input, `13,039` alpha/logic-op, `1,853` pulling, and `2,062` bias-clamp side libraries; `0` failures, `0` undecoded bindings, `0` lost without failing).
- `pso_manifest.tsv.gz` holds `269` prewarm pipeline lines from `1.0.2` inbox captures; offline prebuild (`DM_PSO_PREBUILD=tool`) compiled all `269` entries (`206` render / `194` bases, `55` compute, `0` failed) in `2.3 s`. Only `1` new pipeline base was compiled at run time across the full boot, opening movie, and first tactical battle.

## Mac validation

Tested on 2026-12-28 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `3840 × 2160` NVN swapchain) with `DM_LANG=en-US DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000`:

- **Fresh-save boot through first 3D tactical hex battle (`33,900+` frames)**: booted cleanly through the 4K title screen, main menu, Story Mode faction select (**Gran Dragnica**), difficulty select (**Normal**), Bink 2 opening anime movie with subtitles, Gran Dragnica prologue event, battle intro dialogue, Win/Loss conditions, tutorial popups, and live 3D hex tactical battlefield (cursor navigation and Largo's Unit Menu: `Move`, `Skills`, `Rally`, `Dismiss`, `Status`, `Wait`). Verified `10` licence-only DLCs mounted (`aoc0:`–`aoc9:`), persisted saves (`GameSaveData_0004`, `HeaderSaveData`, `SystemSaveData`), `0` `[RED]` lines, `0` `UNIMPL` calls, `0` missing shaders, and clean `SIGTERM` graceful exit (`rc=0`, `0.042 s`).
- **Audio**: `0` underruns (`0.0 ms` zero-padded) across `200,000` callbacks (`100` windows each) on both `audio #0` (`audren`) and `audio #2` (`OutputStream`).
- **Memory**: resident memory settled flat at `2,311–2,568 MB` (`659–825 MB` GPU) on the title/menu screens, `3,442–3,460 MB` (`1,052–1,214 MB` GPU) in the opening Bink 2 movie, and `4,134–4,295 MB` (`1,527–1,552 MB` GPU) in the live 3D tactical battle.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. Press `A` on the title screen, `A` on **Story Mode**, `A` to pick **Gran Dragnica**, `A` on **Normal**, `Left` + `A` on **Yes**, skip the opening movie and prologue with `Plus` → `Left` → `A`, press `A` on **Win/Loss Cond.**, and press `B` to close the tutorial popups into the live hex battlefield.

## Frame rate

The game runs natively at a locked `30 fps` (`t.MaxFPS=30`) and lifts cleanly to a locked `60 fps` (`59.8 fps`) via the profile's `fps_target 60` (`t.MaxFPS=60`, `rhi.SyncInterval=1`). Measured windowed on an Apple M6 (`16 GB`, macOS `27.3`, `3840 × 2160` NVN swapchain, `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000`, settled 300-frame host timing/power windows):

| Scene | Mode / frame window | FPS | Frame time p50 / p95 (ms) | GPU p50 / p95 (ms) |
|---|---|---:|---:|---:|
| Title screen / main menu | Native 30 fps (frames 600–1,200; 4,500–5,400) | 30.0 | 33.37–33.38 / 33.51–33.64 | 6.03–7.19 / 8.19–11.82 |
| Title screen | `fps_target 60` (`t.MaxFPS` 30 → 60, frames 1,200–3,600) | 59.8–60.0 | 16.66–16.72 / 16.85–17.07 | 5.39–5.84 / 7.30–8.17 |
| Opening Bink 2 movie | Native 30 fps (frames 9,600–10,200) | 29.6–30.0 | 33.39–33.41 / 33.63–33.75 | 5.69–6.86 / 6.86–12.10 |
| First tactical hex battle (3D) | Native 30 fps (frames 17,100–21,600) | 29.9 | 33.39–33.43 / 33.97–34.42 | 10.47–11.49 / 11.42–12.53 |
| First tactical hex battle (3D) | `fps_target 60` (`t.MaxFPS=60`, `rhi.SyncInterval=1`, frames 26,700–28,800) | 59.8 | 16.69–16.73 / 16.93–17.02 | 11.60–12.32 / 12.69–13.43 |

## Found on this game

- [Fullscreen stage-in and indexed first-draw attachment load elision (`pos_expr`)](../../../docs/reference/rendering.md#fullscreen-stage-in-and-indexed-first-draw-attachment-load-elision-pos_expr): in the 3D tactical battle (`38` render passes, `949.1 MB` store, `3840 × 2160` 60 fps on Apple M6), elided color loads on all 22 fullscreen post-processing passes (`687.4 → 423.0 MB/frame`, `−38.5%` / `15.9 GB/s` saved; render encoder sum median `23.97 → 23.33 ms`, GPU frame span mean `10.90 → 10.45 ms`, p90 `13.43 → 10.73 ms`).
- [Unreal host allocator CPU overhead from global zone lookups, cross-core atomics, and quarantine churn](../../../docs/reference/memory.md#unreal-host-allocator-cpu-overhead-from-global-zone-lookups-cross-core-atomics-and-quarantine-churn): in the same 3D tactical battle at 60 fps, cut allocator top-of-stack CPU samples `78 → 29` (`−62.8%`; `malloc_size` + `xzm_malloc_zone_size` `47 → 0`), CPU power `1.19 → 0.85 W` (`−28.6%`), CPU energy `19.9 → 14.3 mJ/f` (`−28.1%`), and total guest CPU time `286 → 259 ms/s` (`−9.4%`).

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Mission Mode, Gallery, Options, later battles/strategic turns, save reload across restarts, and iOS runtime remain unverified.
