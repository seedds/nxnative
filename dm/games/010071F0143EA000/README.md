# Fire Emblem Warriors: Three Hopes (`010071F0143EA000`)

The [game profile](game.tsv) registers Switch update 1.0.2 (`v131072`) over the base game, with DLC index 1 (Digital Purchase Bonus). Koei Tecmo's KTGL engine on NVN, Nintendo SDK 12.3.7. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`, with no game-specific code patches or host changes.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 4 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | [`game.tsv`](game.tsv) | the NPDM declares 0 MB of system resource (`META +0x14 = 0`): `IsVirtualAddressMemoryEnabled` is false and `nninitStartup` sizes the heap from the application pool minus used memory (3.14 GB in a 3.25 GB heap region) |
| `depth_mode zero` | `game.tsv` | the runtime log reports `[nvn] depth mode near=0 (as D3D / Metal)`, so offline pipeline prebuild uses `main0_z` |
| `pad_layout full` | `game.tsv` | 3D action camera on the right stick |
| [`shader_seen.tsv`](shader_seen.tsv) | profile | 3,999 shader keys seen from boot through the prologue 3D battle for fast `--seen-shaders` Mac builds |

## Files and shaders

- Merged RomFS (1,770 files, 13.36 GB): KTGL's newer RDB under `File/CMN/Asset/FDataPackage/Master/` (`root.rdb` + `root.rdx`, `system.rdb` + `system.rdx`, 1,417 PDRK/IDRK `.fdata` files, 28 `data/*.file`), 300 `.webm` movies under `File/REGION/`, and 19 `LINKDATA` `.BIN` archives under `LinkData/`. `romfs_marker` is `File/CMN/Asset/FDataPackage/Master/root.rdb`.
- Shaders: `shader_split.py` finds 63,902 GLSLC outputs (58,808 pixel, 4,794 vertex, 298 compute, 2 geometry): 63,767 from the RDB `.fdata`/`.file` archives and 135 in `main`, with single-stage vertex programs paired to a cover pixel shader ([Koei Tecmo archives](../../../docs/reference/shaders.md#g2s-containers-in-ktgl-rdb-archives)).
- All 3,999 shaders seen from boot through the prologue 3D battle compiled for Mac with 0 failures, 0 undecoded bindings, 0 unfillable driver-segment reads, and 0 losses (with 5,116 1D integer buffer-texture fetches in 758 shaders automatically mapped to 16,384-texel 2D row textures, and 545 shadow-input vertex libraries replacing CPU vertex conversion).

## Mac validation

December 13, 2026, Apple M4 Pro, macOS 27.2.1 (26B131), shader chain `392958dc9115`. Tested headless with scripted input (`DM_KEYS` and `DM_KBD=Shez`) and `DM_NVN_SHOT` screenshots using the 3,999-shader partial Mac library (`shader_seen.tsv`).

- **Flow checked:** boot, user data creation, DLC confirmation ("Digital Purchase Bonus content confirmed."), 3D Garreg Mach title screen, Casual/Classic mode selection, save creation, opening WebM movie (`NintendoSDK_movie` VP9 at 30 fps, decoded and rendered cleanly without `tex_flush_upload`), protagonist and Byleth form selection, name entry (`nn::swkbd`), camp dialogue scenes, and the prologue 3D battle (movement and sword attacks, 903 draws/frame).
- **Frame rate (native present interval 1, no frame-rate patch needed):**
  - 3D title screen / mode select: **58.9–59.4 fps** (frame time p50 16.45–16.55 ms, submit+present p50 0.23–0.33 ms, GPU p50 2.54–3.45 ms).
  - Opening WebM movie: **30.0 fps** (frame time p50 33.33 ms, native 30 fps video).
  - Protagonist selection & camp 3D cutscenes: **58.5–59.5 fps** (frame time p50 16.65–17.04 ms, submit+present p50 0.86–1.32 ms, GPU p50 6.32–7.42 ms).
  - Prologue 3D battle (frames 6,300–10,500, moving and attacking): **59.2–59.5 fps** (frame time p50 16.76–16.87 ms, p95 17.60–17.88 ms, submit+present p50 1.32–1.57 ms, GPU p50 5.40–7.47 ms, p95 7.10–10.68 ms).
- **Audio and memory:** `OpenAudioRenderer` ran with 0 underruns (31,461 non-silent frames of 36,000 in the battle run). Memory stabilized in battle with no leak (frames 6,600–9,000: resident 3,785–3,786 MB, GPU allocated 1,960–1,999 MB).
- **Observed benign `[RED]` lines in battle:** four pixel shaders (`174ae6db94b77c50`, `8466ddf3f227ffca`, `b0271fe39d03c2a9`, `e4924632cc101b32`) logged a slot 13 texture-type mismatch (2D texture declared where a buffer texture was bound; host binds the zero dummy), and `fa4e98fe05a4f3a5` logged an incompatible same-pass feedback view (`type 2 as 3`, left as is). No visual artifacts appeared in the captured screenshots.

## Open

- **Intermittent post-movie loading spin (1 of 5 runs):** in one scripted run (`boot8`), skipping the opening WebM movie at frame 1,800–1,900 left the game on an endless loading screen while `AppDefaultResourceLoader` spun at ~98% CPU inside KTGL's resource stage pump (`main+0x6eb7d8` → `main+0x361a54`). Four other runs with the same skip passed cleanly. Root cause is not yet isolated.
- Only the 3,999 shaders seen through the prologue battle were compiled for Mac; later battles, camp exploration, full 63,902-shader compilation, standalone base version `v0`, final Mac `.app` and iOS `.ipa` builds remain untested.
