# Life is Strange: Double Exposure (`0100B2301F4A8000`)

The [profile](game.tsv) targets version 1.0.3 (update `v196608` over `v0`). The game uses Unreal Engine 5, Wwise, Nintendo SDK 18.3.2 and NVN. The `subsdk0` module supplies NintendoSDK_movie.

## Memory and shaders

The shared Unreal matchers identify `FMallocBinned3` and the engine's 62 GiB address reservation. The 15-second Mac boot check measured 0.23 GiB mapped in that region. The compact layout leaves 4.06 GiB for it within the 4.375 GiB alias region. The NPDM declares 20 MiB of system resources.

The global library and eight Chronos chunks in IoStore contain 25,304 shader entries. All 22,352 unique stages (19,490 pixel, 2,044 vertex and 818 compute) compiled for the Mac with no undecoded bindings. Pipeline prebuild uses the near-zero depth mode the game selects at startup.

Two Chronos chunk 0 pixel shaders (`acd0e771fa4fec3e` and `a9ae878becf795f3`) contain SAM/RAM sequences outside the translator's [zero-gradient cube comparison](../../../docs/reference/shaders.md#zero-gradient-cube-comparisons-between-sam-and-ram) case. Neither appeared in the recorded render pipelines. Their rendering is unverified.

## Running on the Mac

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) on the folder with the base game and update using `--platform mac`. Add `DM_METAL_HUD=1` to the printed command to show the HUD.

Press **A** (**J** on the keyboard) at the snowy campus title screen. First launch presents the Terms of Service and Privacy Notice. Use the D-pad (arrow keys) to navigate, **A** to select and **B** (**K**) to go back.

In the host's default offline mode, dismiss the Square Enix Members or network message with **A**. Press **+** (Return) to confirm brightness. If no menu item is highlighted, press **Down** to focus **New Game**. Choose an empty slot and press **B** at the outfit screen to begin Chapter 1.

## Frame rate

The profile targets **60 FPS**. The Switch default in `BaseSwitchDeviceProfiles.ini` is `rhi.syncinterval=2`, one frame every two refreshes on a 60 Hz display. The [shared Unreal matcher](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) finds the variable by its registered name. With `fps_target 60`, the host changed both the game and render thread values from 2 to 1 and the game requested interval 1. Only the target belongs to this profile. Set `DM_FPS_TARGET=0` to restore the game's own pacing.

The Mac development host ran in a 1280×720 swap chain with audio and the Metal HUD on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3). Rates use elapsed host frame times from `DM_NVN_TSV` because on-screen timestamps were unavailable.

### 60 FPS verification

The rebuilt development host used the profile default with `DM_FPS_TARGET` unset. The 60 FPS run reused the pipeline archive and the expanded prewarm list. The table compares the same scenes, with a 20-second stationary sample at each rate for gameplay.

| Scene | Original FPS | New FPS | New median frame time |
|---|---:|---:|---:|
| Chapter 1 outfit selection | 29.70 | 60.00 | 16.67 ms |
| Chapter 1 opening between matching camera cuts | 29.78 | 59.93 | 16.68 ms |
| Bowling alley entrance, standing still | 30.00 | 59.95 | 16.66 ms |

Between two matching draw-count spikes in the opening, the original run took 84.92 seconds for 2,529 frames and the new run took 84.84 seconds for 5,085 frames. The intermediate cuts also lined up in elapsed time. The cinematic retained its playback speed. At the movement prompt, 1,200 frames took 20.02 seconds with a 95th percentile frame time of 17.56 ms. The run created the chapter and photo saves and exited cleanly with no runtime red diagnostics or reported audio underruns.

### Original 30 FPS measurements

| Scene | Frames | Average FPS | Median frame time |
|---|---:|---:|---:|
| Title screen | 300 | 30.20 | 33.34 ms |
| First-launch notice | 900 | 30.00 | 33.34 ms |
| Chapter 1 outfit selection | 150 | 29.70 | 33.39 ms |
| Chapter 1 opening cinematic | 600 | 29.75 | 33.37 ms |
| Chapter 1 gameplay, standing at the bowling alley entrance | 600 | 30.00 | 33.38 ms |

The cinematic sample includes a 162 ms frame while the host built a new pipeline and loaded two shader libraries. After these measurements, the profile gained 346 recorded prewarm entries alongside the 30 existing ones. A fresh Mac pipeline prebuild processed all 376 entries in 2.4 seconds with zero failures. The effect on gameplay hitches was not measured.

The game reloaded preferences on a second launch and wrote the first save slot and photo save when Chapter 1 began. Both runs exited cleanly with no runtime red diagnostics or reported audio underruns. Testing stopped at the “Enter the Bowling Alley” movement prompt. Walking, later scenes, the base game alone and iOS remain unverified.
