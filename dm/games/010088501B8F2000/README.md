# Cat Quest III (`010088501B8F2000`)

Update 1.4.7 (`v983040`) uses Unity 2022.3.55f1 IL2CPP, FMOD, Nintendo SDK 19.3.13 and NVN. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`. The shared SDK rewriter matches the `AddressRegionManager` node area function (`0x1423fc`, `0x142468`), and `unity_fps.py` matches `Application.targetFrameRate` and `QualitySettings.vSyncCount`. Cat Quest III needs no game-code patch. [Game profile](game.tsv) · [SDK address regions](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory and shaders

The NPDM requests 16 MiB of system resources. Without a cap, address reservations reached alias +4.26 GiB during the startup heap check (out of the 4.375 GiB alias region). Capping `StandardAllocator` at 1 GiB (`stdalloc_cap 0x40000000`) brought the startup check peak to alias +2.95 GiB and the Catuga Beach gameplay peak to alias +3.50 GiB (1.75 GiB mapped of the 3.21 GiB application pool), with a steady 2.86–2.91 GiB resident footprint.

The shader split found 3,085 stages in Unity's `Data/` assets and 11 in `main` (3,096 total: 1,527 vertex, 1,531 pixel, 37 compute, 1 geometry). All 3,096 compiled for Mac with chain `7752ec7001b4` (0 failures), and pipeline prebuild built 1,511 bases across 1,524 shader pairs (0 failures) plus all 41 render pipelines in the existing prewarm list. NVN selects near-zero depth (`depth_mode zero`). Every pipeline used from boot through Catuga Beach gameplay (32 of 41) hit the prewarm list with zero runtime base compiles. [Prewarm list](pso_manifest.tsv.gz)

## Mac verification

Build with `scripts/build_ipa_from_nsp.py` and `--platform mac`, then run the printed command with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1 MTL_HUD_ENABLED=1`.

1. **First boot (stock 30 fps):** Selected English, verified the opening `.mp4` cutscene decoded through `NintendoSDK_movie` (30 pictures/s with PCM audio), skipped to the title screen (`1.4.7`), started a Single Player New Game on Easy into slot 1, cleared Captain Cappey's opening dialogue, and walked onto Catuga Beach with HUD and tutorial prompts visible. Save files (`cq3_settings.dat`, `cq3_save0.dat`, `cq3_autosave0.dat`) persisted cleanly.
2. **Save reload (60 fps via `DM_FPS_TARGET=60`):** Skipped the intro, selected **Continue**, reloaded Catuga Beach, verified movement, attack (`Y`), dodge (`B`), and enemy combat. Stereo FMOD audio ran with zero underruns in gameplay, and zero `[RED]` lines appeared across both runs.

## Frame rate

Cat Quest III sets `QualitySettings.vSyncCount = 2` (present interval 2, 30 fps) natively. Enabling `fps_target 60` changes `vSyncCount` from 2 to 1 through the shared `unity_fps.py` hook. A 1.0-second `LRight` stick hold from the Catuga Beach spawn point moved the pirate cat to the identical beach position at 30 fps and 60 fps, confirming delta-time simulation speed.

Measured on an Apple M4 Pro MacBook Pro (48 GB, macOS 27.2.1), 1920 × 1080 windowed with audio and Metal HUD enabled (300-frame settled windows):

| Scene | Native (30 fps) | `fps_target 60` |
|---|---|---|
| Title / menus | 30.0 fps (p50 33.33 ms, GPU 1.15–1.46 ms) | 60.0 fps (p50 16.67 ms, GPU 4.10–4.32 ms) |
| Catuga Beach gameplay | 30.0 fps (p50 33.33 ms, GPU 2.07–3.49 ms) | 60.0 fps (p50 16.67 ms, GPU 2.81–3.34 ms) |

Later areas, sailing, dungeons, local co-op and iOS runtime remain unverified. Final Mac app and iOS IPA builds were skipped.
