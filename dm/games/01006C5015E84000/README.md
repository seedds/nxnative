# Disco Elysium - The Final Cut (`01006C5015E84000`)

The [profile](game.tsv) registers Switch update 1.0.13 (`v851968`) over the base NSP. It uses Unity 2020.3.12f1 IL2CPP, FMOD, Nintendo SDK 11.4.9 and NVN. `subsdk0` is `NintendoSDK_movie`, and the RomFS carries one registered NRO plugin (`Plugins/AmplifyTextureNative.nro`, 0.6 MB, registered in `dynamic.nrr`) for Amplify Texture virtual texturing (40 `.vtc2_nx` megatexture files totaling 3.36 GB under `Data/AmplifyTexture/`) that the packer collects and rewrites alongside the ExeFS modules.

## Memory and shaders

The NPDM declares 16 MiB of system resources (`sys_resource 0x1000000`). Without a cap, `nn::mem::StandardAllocator` reserves 3.14 GiB (`0xC9400000` at alias +0.06 GB), pushing Unity's later regions to alias +4.59 GB during startup and +4.65 GiB in gameplay — past the 4.375 GiB (`0x118000000`) unentitled iPhone alias layout. Capping `StandardAllocator`'s virtual reservation at 2.25 GiB (`stdalloc_cap 0x90000000`, against 1.75–1.76 GiB mapped in Whirling-in-Rags gameplay) keeps the stock 3.21 GiB (`0xCD500000`) application pool while bringing peak alias reach down to +3.76 GiB / 4.38 GiB (2.53 GiB mapped across 203 regions) with headroom on both sides ([StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)).

The shader split extracted 6,183 stages (3,061 vertex, 3,065 pixel, 56 compute, 1 geometry): 6,172 from `Data/` and 11 GLSLC outputs from `main` (`shader_groups /Data/=data /.nrr/=nrr /Plugins/=plugins` is kept from the provisional guess so the cache key matches). All 6,183 compiled for the Mac with chain `7752ec7001b4` with zero failures and nothing lost without failing. The game sets near-zero depth (`depth_mode zero`). The development pipeline prebuild built 3,046 of 3,058 shader pairs, left 12 for first use, and prewarmed 3,083 lines (3,078 render pipelines, 5 compute pipelines; 1,999 bases compiled, 0 failed) from the existing community inbox [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) (5,230 lines from 1.0.0 and 1.0.13; 1,836 lines reference shader keys from another build).

## Mac verification

Verified on an Apple M4 Pro (macOS 27.2.1, Xcode 27.2 build 27B52) in the headless Mac development host (`DM_WINDOW=0`) driven via `DM_CTL`:

- **Native 30 fps fresh start (341 s, 9,079 frames, 64 GiB Mac alias):** booted through the intro video and title screen, started **NEW GAME** → **THINKER** → **BEGIN**, advanced through the Ancient Reptilian Brain monologue (`ro::LoadModule nro0` loaded `AmplifyTextureNative.nro` cleanly), woke up in the Whirling-in-Rags hostel room with AmplifyTexture virtual texturing and shadows rendering cleanly, and walked around. Zero `[RED]` lines, flat gameplay memory at 3,787–3,849 MiB resident (1,212–1,259 MB GPU allocated), `DM_AUDIO_DUMP` recorded non-silent audio in 299 of 311 seconds, and clean `SIGTERM` exit.
- **60 fps compact-alias gameplay (`DM_ALIAS_SIZE=0x118000000`, `stdalloc_cap 0xA0000000`, `DM_FPS_TARGET=60`, 206 s, 11,867 frames):** booted from the prebuilt pipeline archive (prewarm completed in 0.19 s), loaded into the Whirling-in-Rags room and repeated the same timed stick walk (`LRight~0.9`, `LDown~0.7`), landing at the exact same floor position as the 30 fps run to confirm 1× game speed. Gameplay memory stayed flat at 3,865–3,868 MiB resident (1,257 MB GPU allocated), alias peak +4.03 GiB / 4.38 GiB, zero gameplay `[RED]` lines.
- **Final profile compact-alias boot (`DM_ALIAS_SIZE=0x118000000`, `stdalloc_cap 0x90000000`, `fps_target 60`, 71 s, 3,658 frames):** confirmed profile-driven `StandardAllocator` cap (2.25 GiB) and Unity 60 fps override (`vSyncCount` 2 → 1, `targetFrameRate` 30 → 60) through `AmplifyTextureNative.nro` load and Whirling-in-Rags scene initialization with zero `[RED]` lines, alias peak +3.76 GiB / 4.38 GiB (2.53 GiB mapped), flat memory at 3,799 MiB resident (1,211 MB GPU allocated), and clean `SIGTERM` exit.

From a fresh save: press A on **NEW GAME**, A on **THINKER**, A on **BEGIN**, advance the opening dialogue with A (select option 2 with Down + A when prompted to return to the silence) to wake up in the Whirling-in-Rags room.

Final Mac app packaging (`--platform mac-app`) and iOS IPA builds were skipped. Later areas (Martinaise exterior, save/load cycles), windowed/speaker playback, standalone base version (`v0`), and iOS runtime validation are open.

## Frame rate

The native Switch frame rate is 30 fps (`present interval 2`, Unity `QualitySettings.vSyncCount = 2`, `Application.targetFrameRate = 30`). The rewriter's Unity internal-call detector (`dm/tools/unity_fps.py`) locates both `targetFrameRate` and `vSyncCount` automatically; setting `fps_target 60` unlocks 60 fps (`vSyncCount` 2 → 1, `targetFrameRate` 30 → 60) at normal 1× game speed (verified by identical walk distance for identical timed input at 30 fps and 60 fps). Measured on Apple M4 Pro (`DM_NVN_TSV`, 1920 × 1080 game image, headless development host):

| Scene | Mode | Sample | Mean FPS | Steady window FPS | Frame time p50 / p95 | GPU time p50 / p95 |
|---|---|---:|---:|---:|---:|---:|
| Title & menus | Native 30 fps | 901 frames | 29.98 | 30.0 | 33.00 / 34.00 ms | 4.59 / 7.24 ms |
| Whirling-in-Rags room | Native 30 fps | 680 frames | 30.00 | 30.0 | 33.00 / 34.00 ms | 7.28 / 8.89 ms |
| Title & menus | 60 fps target (`DM_ALIAS_SIZE=0x118000000`) | 3,001 frames | 59.94 | 60.0 | 17.00 / 17.00 ms | 4.00 / 4.60 ms |
| Whirling-in-Rags room | 60 fps target (`DM_ALIAS_SIZE=0x118000000`) | 3,468 frames | 59.88 | 60.0 | 17.00 / 17.00 ms | 6.60 / 7.01 ms |
| Whirling-in-Rags scene (final profile) | 60 fps target (`stdalloc_cap 0x90000000`) | 601 frames | 59.80 | 60.0 | 17.00 / 17.00 ms | 6.64 / 6.88 ms |

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of unregistered build 1.0.12 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in the first dialogue. Longer play remains untested.
