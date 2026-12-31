# I am an Airtraffic Controller AIRPORT HERO HANEDA ALLSTARS (`01002EE01BAE0000`)

The [profile](game.tsv) registers Switch update 1.0.10 (`v655360`) over the base XCI (`v0`). It uses Unity 2021.3.20f1 IL2CPP, FMOD, Nintendo SDK 15.3.2, `NintendoSDK_movie` (`subsdk0`), and NVN. Supported languages are `en-US` and `ja`.

## Memory layout

The NPDM declares 16 MiB of system resources (`sys_resource 0x1000000`), and Unity allocates through SDK address regions. On the Mac's 64 GiB alias space, `nn::mem::StandardAllocator::Initialize` (returning to `main+0x6ea5c0`) reserved 3.14 GiB while mapping 143 MiB at boot and 217 MiB in Stage 1, pushing Unity's own regions to `alias +3.82 GiB` in the first 15 s in `nnMain`, `alias +4.94 GiB` on the 3D title screen, and `alias +5.74 GiB` in Stage 1 — past the 4.375 GiB compact iPhone layout.

The profile sets `stdalloc_cap 0x40000000` (1 GiB) while keeping the standard compact layout (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). In Stage 1 with `DM_ALIAS_SIZE=0x118000000 DM_STACK_SIZE=0x10000000`, `StandardAllocator` mapped 211.75 MiB of its 1 GiB cap and peak alias reach stayed at 3.58 GiB of 4.38 GiB.

## Graphics

The splitter found 8,921 unique shaders (4,430 vertex, 4,434 pixel, 56 compute, 1 geometry; 4,427 variation pairs plus 6 cover pairs): 8,910 from Unity assets and bundles under `Data/` and 11 GLSLC outputs in `main`. All 8,921 compiled cleanly on Mac (`chain a15c8485ac83`, Apple Metal `32023.928` / `metalfe-32023.928.1`, zero failures, 8,679 bounded uniform shaders in `cb_extent.tsv`).

The game calls `nvnDeviceSetDepthMode` with near = 0 at startup (`depth_mode zero`). Pipeline prebuild built 4,414 bases from 4,427 pairs with zero failures (leaving 13 pairs to draws), plus all 249 entries in [pso_manifest.tsv.gz](pso_manifest.tsv.gz) (245 render pipelines across 231 bases and 4 compute pipelines, zero failures).

## Mac controls and testing

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On the default Mac key map, `J` is Switch A and `K` is Switch B; press A from the title screen to enter **OPERATION**, select **Stage 1**, confirm **Yes**, and press A on **READY** to begin Stage 1.

Verified on an Apple M6 Mac mini (`Mac18,5`, macOS 27.3.1 build `26C91`, Xcode 27.3 / `27C47`) with `1920×1080` output, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, and `DM_LANG=en-US`. The intro movie (`NintendoSDK_movie` video and PCM audio), 3D Haneda title screen (`Ver.1.0.10`), Operation stage select, Stage 1 loading and `READY` screen, and Stage 1 3D Haneda airport apron (`ANA1389` 777-300ER at Spot 61, Haneda runway radar, flight strips, clock, and tutorial dialogs) rendered cleanly with zero `[RED]` lines and zero audio underruns (0.0 ms zero-padded across 54,000 callbacks in the native run and 40,000 callbacks in the 60 fps compact-alias run). Resident memory stayed flat in Stage 1 at 2,462 MB (772 MB GPU allocated) in the native run and 2,389–2,399 MB (764–782 MB GPU allocated) across 3,000 frames in the 60 fps compact-alias run.

## Frame rate

Menus run at 60 fps (`present interval 1`), while Stage 1 switches to 30 fps (`present interval 2`, `QualitySettings.vSyncCount = 2`). The shared [Unity locator](../../../dm/tools/unity_fps.py) finds both `Application.targetFrameRate` and `QualitySettings.vSyncCount` automatically with no build-specific addresses. With `fps_target 60`, the host sets `QualitySettings.vSyncCount` (level 5) from 2 to 1; set `DM_FPS_TARGET=0` to restore the game's native 30 fps in stages.

Measured on an Apple M6 Mac mini (macOS 27.3.1, Xcode 27.3, `1920×1080`, audio and Metal HUD enabled; 300-frame host timing windows):

| Scene / target | Measured FPS | Frame time p50 / p95 | GPU p50 |
|---|---:|---:|---:|
| Title & menus (native) | 59.6–60.0 | 16.67 / 16.88–16.99 ms | 6.17–6.29 ms |
| Stage 1 (native 30 fps) | 29.9–30.0 | 33.33 / 33.39–33.42 ms | 6.07–7.49 ms |
| Stage 1 (`fps_target 60`, compact alias) | 59.8–60.0 | 16.67 / 16.71–16.75 ms | 5.91–7.50 ms |

## Untested

Extended multi-aircraft ATC gameplay in Stages 1+, DLC packs, save reload, the base XCI (`v0`) alone, and iOS runtime remain untested. Final Mac app and iOS IPA builds were skipped.
