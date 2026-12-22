# Inscryption (`010027F017B12000`)

Update 1.34.0 (`v65536`) over the base game, SDK 14.3.0, NVN API 55.15. Unity 2019.4.39f1 IL2CPP with FMOD on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`. No host change or game-specific code patch was needed; `stdalloc_cap` and `fps_target 60` were added over the NSP script's provisional profile.

Plays on the Mac at 60.0 fps (raised from the Switch's native 30 fps at the same real-time game speed): floppy-disk load, Devolver Digital / Daniel Mullins Games / Huey splashes, opening audio/caption sequence, `INSCRYPTION` title screen (`V1.10-H1.34.0`), save creation, and Act 1's 3D cabin card table ("PLAY THE SQUIRREL CARD.").

## What it needs

| Setting | Where | Why |
|---|---|---|
| Node area 1 GB → 62 MB and regions of 4 MB and more aligned to 2 MB (as SDK 20) | `dm/tools/sdk_patches.py`, SDK-wide rules on `sdk` build `2aef2cff…` (`sdk+0x12d8b0` / `+0x12d94c` and `sdk+0x12daa4` / `+0x12daac` / `+0x12dab0`) | matched automatically for this SDK 14.3.0 build |
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM's 16 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | `game.tsv` | the NSP script's layout for a game with a system resource; the pool is the Switch's |
| `stdalloc_cap 0x80000000` (2 GB) | `game.tsv` | `StandardAllocator` opens 3.14 GB at boot; without a cap, entering Act 1's cabin reached +4.26 GB of the iPhone's 4.38 GB alias region: see [Memory](#memory) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 (the NSP script's heap check) |
| `fps_target 60` | `game.tsv` | raises Unity's `QualitySettings.vSyncCount` from 2 (30 fps) to 1 (60 fps) at the same real-time game speed: see [Frame rate](#frame-rate) |

No code of the game is cut.

## Memory

- `nninitStartup` calls `StandardAllocator::Initialize(nullptr, 3.14 GB)` (returning to `main+0x322320`), taking alias `+0.06` to `+3.20 GB` while mapping `0.85 GB` at boot; Unity's own regions follow above it.
- Under the compact iPhone alias layout (`DM_ALIAS_SIZE=0x118000000`, 4.38 GB) without a cap, entering Act 1's cabin pushed the alias high-water mark to **+4.26 GB of 4.38 GB** (`2.01 GB` mapped), leaving only ~120 MB of alias headroom.
- **Fix:** `stdalloc_cap 0x80000000` caps `StandardAllocator` to `2.00 GB` of address space through the [host's allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space). With the cap under `DM_ALIAS_SIZE=0x118000000`, the same boot-to-cabin run reached **+3.26 GB of 4.38 GB** (`2.00 GB` mapped), leaving >1.1 GB of alias headroom.
- **Current:** flat on the Mac at ~1,720–1,825 MB resident / 265–301 MB GPU on the title screen and ~2,887–2,922 MB resident / 555–565 MB GPU in Act 1's 3D cabin across frames 3000–4800.

## Files and shaders

- RomFS: 111 files, 3.09 GB under `Data/` (21 UnityFS bundles in `Data/StreamingAssets/aa/Switch/`, 0.31 GB; 4 FMOD `.resource` banks, 0.63 GB; serialized Unity assets and `.resS` data).
- 74,397 shaders: 39,194 vertex, 35,121 pixel, 58 compute, and 24 geometry shaders (74,386 from `Data/`, 11 GLSLC outputs in `main`). All 74,397 compiled for the Mac with 0 failures, 0 undecoded bindings, 0 unfillable driver-bank reads, and nothing lost without failing. Zero missing shaders at run time across title and Act 1 cabin runs.
- The existing 96-row prewarm manifest (`pso_manifest.tsv.gz`, inbox captures from 1.20.1 and 1.41.2) matched 100% of shaders on 1.34.0 (0 keys missing from the map; all 78 pipelines recorded through Act 1's cabin were already covered by it).

## Frame rate

- **Native:** 30 fps on the Switch (`the game sets present interval 1 → 2`, frame time p50 `33.33–33.34 ms`, p95 `33.50–33.59 ms`, GPU p50 `2.92–2.99 ms`, 29.7–29.9 fps in the opening sequence).
- **Current (`fps_target 60`):** **60.0 fps** on an Apple M6 (`Mac18,5`) through the title and Act 1's 3D cabin:
  - Title screen (frames 300–2700): `59.4–60.0 fps`, frame time p50 `16.65–16.68 ms`, p95 `16.79–17.66 ms`, GPU p50 `0.60–3.13 ms`.
  - Act 1 3D cabin (frames 3600–4800): `60.0 fps`, frame time p50 `16.65–16.67 ms`, p95 `16.99–17.07 ms`, GPU p50 `4.23–4.63 ms`, p95 `5.99–6.69 ms`, CPU 57–64% of one core.
- The rewriter finds `Application.targetFrameRate` at `main+0x4d63820` and `QualitySettings.vSyncCount` at `[[main+0x517c2e0]+0x30] + [[main+0x517c2e0]+0x4c] * 0xa8 + 0x68` via [`dm/tools/unity_fps.py`](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table), updating `vSyncCount (level 0)` `2 → 1` (`present interval 2 → 1`).
- Game speed: verified identical real-time pacing between 30 fps and 60 fps (the opening caption line appears at ~22.5 s and the `INSCRYPTION` title screen + initial save commit arrive at ~33 s in both modes).

## Audio

- One `AudioOut` (opened from `main+0x321ff0`, started from `main+0x139527c`, stereo 48 kHz, 240-frame callbacks).
- **0 underruns** and `0.0 ms` zero-padded across 16,000 callbacks (4.5 blocks queued on average) in the 60 fps title-to-cabin runs.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py "/Volumes/S790/nsp/Inscryption" -k <prod.keys> --platform mac`.
- From a fresh save, the opening logos and audio/caption sequence reach the `INSCRYPTION` title screen at ~33 s and write the initial save. On the title menu, `NEW GAME` starts disabled as intended; pressing `A` (dismiss prompt), `Right` (select `CONTINUE`), then `A` enters Act 1's 3D cabin (`DM_KEYS=38:A,42:Right,45:A,55:A,60:A,65:A,70:A,75:A` reaches the first card battle prompt `"PLAY THE SQUIRREL CARD."`). Add `DM_ALIAS_SIZE=0x118000000` to test the compact iPhone alias layout.

## Testing

- 2026-12-22, Mac (`Mac18,5`, Apple M6, macOS 27.3, Xcode 27.3 / metal `32023.928`):
  - Full development build (`scripts/build_ipa_from_nsp.py --platform mac`): 74,397 / 74,397 shaders compiled cleanly; 96-row prewarm manifest matched 100% of shaders (90 render bases + 4 compute pipelines compiled, 0 missing).
  - Native 30 fps boot (35 s, `DM_WINDOW=1 DM_AUDIO=1`): verified floppy load, Devolver Digital splash, opening captions, initial save write, 29.7–29.9 fps, 0 `[RED]` lines.
  - 60 fps boot & Act 1 cabin run with repository profile (`stdalloc_cap 0x80000000`, `fps_target 60`) under compact iPhone alias layout (`DM_ALIAS_SIZE=0x118000000`, 85 s / 4,900+ frames): verified title screen, `CONTINUE` into Leshy's 3D cabin, card table rendering, 60.0 fps (p50 `16.65–16.67 ms`, GPU p50 `4.23–4.63 ms`), 0 audio underruns across 16,000 callbacks, flat cabin memory (`2,887 MB` resident / `555 MB` GPU), and alias high-water mark `+3.26 GB` of `4.38 GB` (down from `+4.26 GB` without `stdalloc_cap`), with zero game `[RED]` lines.

## Open

- Later Act 1 encounters, Act 2 / Act 3 / live-action video playback (`NintendoSDK_movie` in `subsdk0`), Kaycee's Mod, and physical iPhone testing.
- Final Mac `.app` and iOS `.ipa` packaging (skipped per request during this Mac development bring-up).
- Built with Xcode 27.3's Metal compiler (`32023.928`), not the lock's recommended Xcode 27.2 (`32023.922`); rendering looked clean in all checked scenes.

## Found on this game

No host, graphics, or tool change was needed.
