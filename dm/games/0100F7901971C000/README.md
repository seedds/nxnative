# Dungeons 4 - Nintendo Switch™ Edition (`0100F7901971C000`)

Update v1.11 (`v589824`) over the base game, SDK 17.5.8. Unity 2022.3.31f1 IL2CPP with FMOD (two AudioOuts) on NVN. Modules `main`, `subsdk0` (`NintendoSDK_movie`, for the Campaign intro movie) and `sdk`. Plays on the Mac: the animated 3D main menu, the Campaign map select, the 1920x1080 opening movie with subtitles and audio, and Mission 1 ("The Last Stand") overworld 3D gameplay (unit selection, camera movement, and defeating the first squad of heroes). No game-specific rewriter cut and no host change of its own. iPhone and iPad validation remains open.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `sys_resource 0x400000` | [`game.tsv`](game.tsv) | the NPDM's 4 MB of system resource: virtual address memory |
| 5 GB guest layout: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `stdalloc_cap 0x40000000` | `game.tsv` | hardware pool with a 1 GB `StandardAllocator` cap so Unity's own alias regions fit inside the 4.38 GB iPhone alias layout; see [Memory](#memory) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 (log: `depth mode near=0`), so the pipeline bases made before it runs take the `main0_z` vertex entries |
| `fps_target 60` | `game.tsv` | raises Unity's `QualitySettings.vSyncCount` (`2 → 1`) and the host's present cap to 60 fps via `unity_fps.py` and `hle_fpslock.c`; see [Frame rate](#frame-rate) |
| `shader_groups /Data/=data` | `game.tsv` | all Unity shader assets live under `Data/` |

## Frame rate

- **60 fps target (`fps_target 60`):** natively the game sets `QualitySettings.vSyncCount` to 2 (`the game sets present interval 1 → 2`) for 30 fps and leaves `Application.targetFrameRate` at -1. `dm/tools/unity_fps.py` locates both fields through Unity 2022.3's relative-offset internal-call registration loops (`targetFrameRate` at `main+0xf368668`, `vSyncCount` at `[[main+0xf63f2e0]+0x30] + [[main+0xf63f2e0]+0x74] * 0xf8 + 0x88`); `hle_fpslock.c` keeps `vSyncCount` at 1 and the host's present cap runs at 60 fps.
- Measured on Mac at 60 fps (windowed, 1920x1080, `DM_AUDIO=1`, 19,500+ frames, 0 `[RED]` lines, 0 audio underruns across 66,000 callbacks):
  - **Main menu:** locked **60.0 fps** (frame time `p50 16.67 ms / p95 16.72 ms / max 16.80 ms`, GPU `p50 7.92 ms / p95 8.38 ms`, CPU `29%`, `1.00 W`).
  - **Campaign intro movie (`nn::movie`):** decoded at normal 30 pictures/s (`20.02 s` of pictures in `19.60 s`) while presenting at 60 fps.
  - **Mission 1 ("The Last Stand") 3D gameplay:** locked **60.0 fps** (frame time `p50 16.67 ms / p95 16.77–16.92 ms / max 17.00–17.53 ms`, GPU `p50 6.08–6.49 ms / p95 9.24–10.54 ms`, CPU `44–56%` of one core, `1.27–1.65 W`), with normal 1.0× voiced cutscene and animation pacing; resident memory held flat at `3.70 GB` (`1.32 GB` GPU).
- Native 30 fps baseline (Mac windowed before `fps_target 60`): 29.8–30.0 fps on the main menu, 30.0 fps in the intro movie, and 29.6–30.0 fps in Mission 1 gameplay (`22–33%` CPU, `0.78–0.98 W`). Headless under `DM_ALIAS_SIZE=0x118000000`: 30.0 fps.

## Memory

- `nninitStartup` hands application pool − used memory (`3.14 GB`, `0xc9000000`) to `nn::mem::StandardAllocator::Initialize(nullptr, size)` at alias `+0.06 GB` (returning to `main+0x1c22cc0`, with `0.28 GB` mapped at boot) and never calls `SetMemoryHeapSize`.
- Both SDK-wide function-matched cuts apply cleanly to this `sdk` build (`71b1a025aa30641a53aa4fc53ca742a6`): `AddressRegionManager node area 1 GB → 62 MB` at `sdk+0x139468` / `+0x1394fc` (implementation 4 of 9) and `AllocateAddressRegion: regions of 4 MB and more aligned to 2 MB, as SDK 20` at `sdk+0x139654` / `+0x13965c` / `+0x139660` (implementation 4 of 4).
- Without `stdalloc_cap`, Unity's own alias regions (`main+0x26b151c`) reach `+5.00 GB` in the first 15 s and `+5.76 GB` (`2.01 GB` mapped) in Mission 1 gameplay on the Mac's 64 GB alias region, which would exceed an unentitled iPhone's 4.38 GB alias layout.
- **Current:** with `stdalloc_cap 0x40000000` (1.00 GB) verified under `DM_ALIAS_SIZE=0x118000000` (4.38 GB iPhone layout), the alias region high-water mark reaches `+3.51 GB` of `4.38 GB` (`2.00 GB` mapped of the `3.21 GB` pool) through the main menu, Campaign intro movie, and Mission 1 gameplay, leaving ~0.87 GB of alias headroom.
- Resident memory in windowed Mac gameplay held flat from frame 11,400 to 18,300 at 3.50–3.58 GB resident and 1.41–1.43 GB GPU allocated (3.46 GB resident / 1.36 GB GPU in the headless `DM_ALIAS_SIZE=0x118000000` check).

## Files and shaders

- Merged RomFS (base v0 + update v1.11 / `v589824`): 1,281 files, 6.46 GB (21 `UnityFS` bundles totaling 5.90 GB under `Data/rfdata`, plus 11 `.mp4` movies).
- 46,262 shaders (`20,369` vertex, `20,373` pixel, `5,515` compute, `5` geometry): `46,251` from `Data/` and the Unity player's `11` GLSLC outputs in `main`. All 46,262 compiled for Mac with zero failures.
- Pipeline prebuild on Mac: `18,126` bases built from `18,139` variation pairs (`13` left to draws, `0` failed, 140 s).
- `pso_manifest.tsv.gz` holds `1,001` unique pipelines recorded across the main menu, Campaign intro movie, and Mission 1 overworld gameplay.

## Mac routes

- Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command.
- From a fresh save, the 3D main menu appears within ~15 s. Press `Down` to highlight **Campaign**, `A` to open the campaign map list (**1. The Last Stand**), and `A` to start.
- The 1920x1080 Campaign intro movie plays through `subsdk0` (`nn::movie`, H.264 + 48 kHz stereo AAC); hold `A` (`A~1.5`) or press `Plus` to skip it, then `A~1.5` to skip the brief in-engine intro into live Mission 1 control of Thalya (`A` selects units, left stick moves the camera, `Y` issues move/attack commands).

## Found on this game

- **Unity 2022.3 relative-offset internal-call tables** (`icall_offset_table` in `dm/tools/unity_fps.py`): Unity 2022.3 registers each module's internal calls in a loop over a `.rodata` table of `int32` offsets from the table base to each name string and a parallel `.data` table of relocated function pointers (29 loops, 8,440 internal calls in Dungeons 4's `main`), allowing `unity_fps.py` to find `targetFrameRate` and `vSyncCount` with an engine binding ([Unity's vSyncCount and targetFrameRate, found through the internal-call table](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)).
- **Unframed pointer tail calls with byte/halfword or unscaled stack moves** (`tail_call_padded` in `dm/tools/patch_nso.py`): `main+0x9e84f10..0x9e84f60` is a straight-line Unity IL2CPP delegate thunk ending in `br x18` followed by two `nop` padding words that moves a 1-byte stack argument with `ldrb`/`strb`, which `tail_call_padded`'s mnemonic allowlist previously omitted ([Unframed pointer tail calls followed by compiler padding](../../../docs/reference/rewriter.md#unframed-pointer-tail-calls-followed-by-compiler-padding)).
- Existing [Function-matched cuts](../../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds) in `dm/tools/sdk_patches.py` match this SDK 17.5.8 `sdk` build automatically (both node-area and 2 MB alignment cuts).

## Open

- iPhone and iPad runtime validation; no final Mac `.app` or iOS `.ipa` has been built yet.
- Sound is verified in the log (two AudioOuts, 104,000+ callbacks with zero underruns) rather than by ear; input was exercised via `DM_CTL` and `DM_KEYS` rather than a physical controller or keyboard.
- Later campaign missions, dungeon-building underground sections, Skirmish/Co-op modes, and memory growth in large late-game dungeons remain untested.
- Base game `v0` alone was not played or registered; packing it takes a derived profile.
