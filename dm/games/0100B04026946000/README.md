# Chained Beasts (`0100B04026946000`)

The [profile](game.tsv) registers Switch update `1.2.0` (`v393216`) over the base NSP (`v0`). It uses Unity `6000.3.21f1` IL2CPP, FMOD, UnityTransport (`baselib_Socket`), Nintendo SDK `22.2.8`, and NVN. `subsdk0` is `NintendoSDK_movie`.

## What it needs

- **Address space**: the NPDM declares 16 MiB of system resource (virtual address memory) and `main` never sets a fixed heap. On the compact unentitled iOS alias layout (`0x118000000`, `4.375 GiB`), live tutorial arena gameplay peaks at alias `+2.76 GiB` (`1.62 GiB` headroom), so no `stdalloc_cap` is needed. (During `main` rewrite, the Unity bucket-allocator matcher notes that Unity 6000.3 passes `"ALLOC_BUCKET"` in `x0` rather than `x1` and leaves the reservation untouched, which is harmless here.)
- **Near-zero depth (`depth_mode zero`)**: the game sets NVN `near = 0` (`nvnDeviceSetDepthMode`), so offline pipeline bases are built for `main0_z` vertex entries.
- **60 fps target (`fps_target 60`)**: the game runs at present interval 2 (30 fps) on Switch. The shared Unity internal-call matcher (`unity_fps.py`) locates `Application.targetFrameRate` (`main+0x91943a0`), `QualitySettings.vSyncCount` (`[[main+0x9440898]+0x20] + [[main+0x9440898]+0x64] * 0x108 + 0x88`, level 0 `2 → 1`), the NVN vSyncCount (`main+0x91990a8`), and the NVN fresh-stamp vblank period (`main+0x91990b4`, `0.03333 s → one vblank`) for locked 60 fps (`DM_FPS_TARGET=0` restores native 30 fps).
- **No game-specific code patches**: no `patches.py` or host overrides are needed.

## Found on this game

- [POSIX `close`, `fcntl`, `read`, `write` on host sockets and offline Linux `errno`](../../../docs/reference/services.md#posix-close-fcntl-read-write-on-host-sockets-and-offline-linux-errno): Unity 6's `baselib_Socket` (`UnityTransport`) opens a loopback UDP socket for solo play and calls POSIX `fcntl(F_GETFL)` / `close()` through `nnmusl` while reading `*__errno_location()` with Horizon's Linux errno numbers. Routing open host socket descriptors in `close`/`fcntl`/`read`/`write` to `dm_sk_*`, moving offline descriptors to `64..127` (disjoint from `nnmusl` `0..63`), and unifying offline `*__errno_location()` + Linux errno numbers unblocked `PLAY → SOLO` into the tutorial arena.

## Shaders

`shader_split.py` extracted 4,452 unique shader stages (947 compute, 1 geometry, 1,754 pixel, 1,750 vertex; 4,441 from `Data/` and 11 GLSLC outputs from `main`) and 1,747 variation pairs (+ 3 cover pairs). On 2026-12-23 with Apple Metal `32023.928` (`metalfe-32023.928.1`) and shader chain `639cc368a284`, `dmsh_build.py` compiled all 4,452 of 4,452 Mac shader libraries with zero failures, zero undecoded bindings, and zero unfillable driver-bank reads (`3,817` uniform extent rows in `cb_extent.tsv`, `495` in `c1_full.tsv`). Pipeline prebuild archived 1,734 bases from the 1,747 variation pairs (13 left to draws, 0 failed) and all 55 seed lines. [pso_manifest.tsv.gz](pso_manifest.tsv.gz) holds 67 render pipeline lines (25 existing inbox captures from `1.0.1` plus 42 captured across menus and the tutorial arena on Mac).

## Mac validation

Tested on 2026-12-23 on an Apple M6 (`Mac18,5`, 16 GB, macOS `27.3` build `26C62`, Xcode `27.3` build `27C47`, `1920 × 1080` swapchain) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1` on the compact unentitled iOS layout (`DM_ALIAS_SIZE=0x118000000 DM_KEEP_ALIAS_CUTS=1`) at both stock 30 fps (`DM_FPS_TARGET=0`, 50 s) and 60 fps (`DM_FPS_TARGET=60`, 50 s + 25 s fresh-save boot):

- Fresh-save boot mounted transactional save data (`ChainedBeasts:` → `PlayerPrefs`, `SaveData`, `SaveDataPrivate`, `Settings`), committed 4 times cleanly, and played the `NintendoSDK_movie` VP8 (`1920 × 1080`, 24 fps) + Vorbis (`48 kHz` stereo) opening cinematic with subtitles.
- Reloading the save booted to the main menu, entered `PLAY → SOLO → FIGHT` (Armoured Rhino character select), loaded the live 3D tutorial arena, responded to left-stick movement (`LUp~1.0`), stretched the anchor chain, and triggered the next tutorial prompt (`First, press X to pick up a shield.`).
- Zero `[RED]` lines, zero `UNIMPL` calls, zero missing shaders (`DM_NVN_SHDUMP` empty), and zero crashes or freezes across all runs.
- Stereo 48 kHz audio ran with `0` underruns (`0.0 ms` zero-padded) across all 8,000 callbacks at 30 fps and across steady callbacks 2,001–8,000 at 60 fps (7 startup underruns / `32.3 ms` during initial boot load).
- Resident memory settled at `2,777 MB` (`481 MB` GPU allocated) at frame 2,400 and held flat at `2,774 MB` at frame 2,700.

On the Mac keyboard (`J` = A, `K` = B, `I` = X, arrows / WASD = left stick), skip or watch the intro movie on first launch, then press `J` on `PLAY`, `J` on `SOLO`, and `J` on `FIGHT` to enter the tutorial arena.

## Frame rate

Chained Beasts natively paces at 30 fps (`present interval 2`). With `fps_target 60`, the host updates Unity's `QualitySettings.vSyncCount` and NVN vblank wait from 2 vblanks to 1 ([Unity's frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)). Identical timed `1.0 s` left-stick walks (`LUp~1.0`) in the tutorial arena produced matching character displacement and chain position at 30 fps (`f1120`) and 60 fps (`f2240`), confirming `1.0×` game speed.

Measured on the Apple M6 Mac window (`1920 × 1080` swapchain, compact alias layout, 300-frame windows):

| Mode & Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 | CPU (1 core = 100%) / Energy |
|---|---:|---:|---:|---:|
| Stock 30 fps — Menus (frames 300–600) | 29.3 | 33.33 / 33.57 ms | 1.14 / 5.87 ms | 25% / 0.26 W |
| Stock 30 fps — Tutorial arena (frames 900–1,200) | 29.7 | 33.34 / 33.72 ms | 5.73 / 7.89 ms | 29% / 0.37 W |
| 60 fps target (`compact alias`) — Menus (frames 600–900) | 59.8 | 16.66 / 16.79 ms | 1.10 / 1.43 ms | 31% / 0.08 W |
| 60 fps target (`compact alias`) — Tutorial arena (frames 2,100–2,700) | 59.2–59.8 | 16.66–16.67 / 16.93–17.01 ms | 6.61–7.96 / 8.57–9.42 ms | 34% / 0.66–0.67 W |

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- Base-only (`v0`), later arena waves and combat, local co-op / online lobby modes, and iOS device runtime remain unverified.
