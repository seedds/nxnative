# I am an Air Traffic Controller AIRPORT HERO Centrair 20TH ANNIVERSARY (`01004D8020468000`)

The [profile](game.tsv) registers Switch update 1.0.7 (`v458752`) over the base XCI. It uses Unity 2022.3.33f1 IL2CPP, FMOD, Nintendo SDK 18.3.2, `NintendoSDK_movie` (`subsdk0`), and NVN. Supported languages are `en-US` and `ja`.

## Memory layout

The NPDM declares 16 MiB of system resources (`sys_resource 0x1000000`), and Unity allocates through SDK address regions. On the Mac's 64 GiB alias space, `nn::mem::StandardAllocator::Initialize` (returning to `main+0x837e30`) reserved 3.14 GiB while mapping ~0.12 GiB at boot, pushing Unity's own regions to `alias +4.86 GiB` within the first 15 s in `nnMain` — past the 4.375 GiB compact iPhone layout.

The profile sets `stdalloc_cap 0x40000000` (1 GiB) while keeping the standard compact layout (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`). In Stage 1 runs with `DM_ALIAS_SIZE=0x118000000 DM_STACK_SIZE=0x10000000`, `StandardAllocator` mapped 156.5–161.4 MiB of its 1 GiB cap and peak alias reach stayed at 3.44–3.47 GiB of 4.38 GiB.

## Graphics

The splitter found 9,484 shaders (4,721 vertex, 4,725 pixel, 37 compute, 1 geometry): 9,473 from Unity assets and bundles under `Data/` and 11 GLSLC outputs in `main`. All 9,484 compiled cleanly on Mac (`chain 2f6d7c6c1d8e`, zero failures).

The game calls `nvnDeviceSetDepthMode` with near = 0 at startup (`depth_mode zero`). Pipeline prebuild built 4,627 bases from 4,640 pairs with zero failures and left 13 pairs to the draws.

## Mac controls and testing

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On the default Mac key map, `J` is Switch A and `K` is Switch B; press A from the title screen to enter **OPERATION**, select **Stage 1**, confirm **Yes**, and press A on **READY** to begin Stage 1.

Verified on an Apple M6 Mac (macOS 27.3.1, build 26C91, Xcode 27.3 / 27C47) with `1920×1080` output, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, and `DM_LANG=en-US`. The intro movie (`NintendoSDK_movie` video and PCM audio), publisher logos, 3D Centrair title screen, Operation stage select, Stage 1 loading, Stage 1 3D airport apron (`NPA563` 737-800 at Spot 3, radar, flight strips, clock, and tutorial dialogs), and Stage Clear result screen all rendered cleanly with zero `[RED]` lines and zero audio underruns across 12,000–18,000 logged callbacks (0.0 ms zero-padded). Resident memory stabilized at 2,623–2,645 MiB (855–868 MiB GPU allocated) in Stage 1 with no growth across settled 300-frame windows.

## Frame rate

Menus run at 60 fps (`present interval 1`), while Stage 1 switches to 30 fps (`present interval 2`, `QualitySettings.vSyncCount = 2`). The [Unity locator](../../../dm/tools/unity_fps.py) finds both `Application.targetFrameRate` and `QualitySettings.vSyncCount` automatically with no build-specific addresses. With `fps_target 60`, the host sets `QualitySettings.vSyncCount` (level 5) from 2 to 1; set `DM_FPS_TARGET=0` to restore the game's native 30 fps in stages. Dialog typewriter pacing stayed real-time at 60 fps.

Measured on an Apple M6 Mac (macOS 27.3.1, Xcode 27.3, `1920×1080`, audio and Metal HUD enabled):

| Scene / target | Measured FPS | Frame time p50 / p95 | GPU p50 |
|---|---:|---:|---:|
| Title & menus (native) | 59.8–60.0 | 16.66 / 17.05–17.31 ms | 2.39–2.60 ms |
| Stage 1 (native 30 fps) | 30.0–30.2 | 33.33 / 33.38–33.39 ms | 4.72–4.82 ms |
| Stage 1 (`fps_target 60`, compact alias) | 59.4–60.0 | 16.67 / 16.70–16.75 ms | 5.01–5.03 ms |

## Untested

Extended multi-aircraft ATC gameplay in Stages 2+, DLC content, save reload, the base XCI (`v0`) alone, and iOS runtime remain untested. Final Mac app and iOS IPA builds were skipped.
