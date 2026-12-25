# Unpacking (`0100701015846000`)

Update 2.01 (`v327680`, patch title `0100701015846800`) over the base game. SDK 13.3.2, NVN API 55.15, Unity 2019.4.34f1 IL2CPP with Wwise audio on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. Plays on the Mac at 60 fps through the intro movie, title screen, album creation (`nn::swkbd`) and the opening 1997 room. No code of the game is cut.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM declares 16 MB of system resource (virtual address memory) |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | virtual address memory layout matching the Switch's 3.21 GB application pool; peaks at alias +3.75 GB within the 4.38 GB unentitled iOS alias region |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0; pipeline bases built ahead of it match that mode |

No code of the game is cut, and no frame-rate patch is needed (the game runs natively at 60 fps, present interval 1).

## Memory and shaders

- `nninitStartup` reserves 3.14 GB for `StandardAllocator` at alias +0.06 GB (`main+0x226570`). In the Mac validation run with `DM_ALIAS_SIZE=0x118000000` (4.38 GB, matching unentitled iOS), alias reservations peaked at +3.75 GB with 0.75 GB mapped out of the 3.21 GB application pool (`0.63 GB` of virtual headroom remaining), so no `stdalloc_cap` is needed.
- Steady-state memory in the 1997 room on Mac: 1,444 MB resident, 403 MB GPU allocated, 20 memory pools (peak 26), flat across the run.
- RomFS: 123 files, 0.83 GB (`Data/StreamingAssets` holds 75 files / 0.27 GB including Wwise `.bnk`/`.wem` banks and the opening `.mp4`; `Data` holds 44 files / 0.56 GB).
- Shaders: 3,948 stages (1,947 vertex, 1,945 pixel, 55 compute, 1 geometry; 3,937 under `Data/` and 11 GLSLC outputs in `main`). All 3,948 compiled cleanly for Mac with 0 failures, 0 unresolved bindings and 0 losses; `DM_NVN_SHDUMP` was empty (0 missing shaders).
- Prewarm seed list ([`pso_manifest.tsv.gz`](pso_manifest.tsv.gz)): 96 entries (93 render pipelines, 3 compute pipelines).

## Frame rate

Measured on an Apple M6 (`Mac18,5`, 16 GB, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`, Apple metal version `32023.928` / `metalfe-32023.928.1`) in a windowed run (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x118000000`) at 1920 × 1080 with native present interval 1 (300-frame windows).

| Scene | Displayed FPS | Frame time p50 / p95 | NVN submit+present p50 | GPU p50 / p95 | CPU (100 = 1 core) |
|---|---:|---:|---:|---:|---:|
| Title screen | 59.8–60.0 | 16.66–16.67 / 17.11–17.21 ms | 0.41–0.44 ms | 2.21–2.36 / 3.43–3.58 ms | 29–33% (0.08 W) |
| 1997 bedroom (gameplay) | 60.0 | 16.64–16.67 / 16.82–17.34 ms | 0.37–0.77 ms | 2.48–2.67 / 3.65–4.03 ms | 22–37% (0.11–0.20 W) |

## Mac verification

- **Build:** `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`.
- **Route (fresh save):** the 1920 × 1080 30 fps H.264 intro movie plays to EOS (`151 packets in, 151 frames out; average 2.16 ms/packet`), advancing to the title screen. Press A to open **Play**, A on an album slot to open the red album, enter a name via `nn::swkbd` (or pass `DM_KBD=Player`), and press A to load the 1997 bedroom. In the room, A opens moving boxes and picks up / places items.
- **2026-12-26, Mac (`Mac18,5`, Apple M6, macOS 27.3 `26C62`), update 2.01 (`v327680`):** verified windowed with audio, Metal HUD, and `DM_ALIAS_SIZE=0x118000000` from launch through the intro movie, title screen, album creation, loading into the 1997 bedroom, opening a moving box and unpacking an item. 0 game/host `[RED]` lines, 0 `UNIMPL` calls, 0 missing shaders; Wwise audio ran through 22,000 `AudioOut` callbacks (240 frames each, 4.4 blocks queued on average) with 0 underruns and 0.0 ms zero-padded; save files (`preferences`, `main`, `save0`) committed cleanly.

## Found on this game

- [CPU-mode video exposes four output indices over 16 internal slots](../../../docs/reference/movies.md#cpu-mode-video-exposes-four-output-indices-over-16-internal-slots): Unity 2019.4.34f1's Switch `VideoPlayer` holds two decoded CPU-mode frames before releasing the oldest (`deque.size() < 3`), which deadlocked the intro movie when `MD_NOUT_VIDEO_CPU` was `2`; disassembly of `NintendoSDK_movie` 13.3.2 (`subsdk0`) showed hardware `ACodec` reallocating port 1 to at least 4 output buffers (`nDecodeSurfaces + 3`), and raising `MD_NOUT_VIDEO_CPU` to `4` in `dm/host/hle_movie.c` fixed playback cleanly.

## Open

- Final Mac `.app` (`--platform mac-app`) and iOS `.ipa` (`--platform ios`) builds were skipped as requested; on-device iOS runtime is unverified.
- Later years/rooms beyond 1997, full room completion, save reload, and the standalone base `v0` build were not tested.
