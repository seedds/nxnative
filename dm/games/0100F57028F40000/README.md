# StarVaders (`0100F57028F40000`)

Switch update 1.0.3 (`v65536`), Nintendo SDK 21.4.0. Unity 6000.0.74f1 IL2CPP with NVN and FMOD. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The [profile](game.tsv) registers the tested build of each module.

## What it needs

- The NPDM declares 16 MiB of system resource. Unity maps pages in its alias region and sets no heap. The Mac address-region check reached 1.66 GB into the alias region in the first 15 seconds of `nnMain`, within the profile's 4.375 GiB allocation.
- Unity sets the NVN depth mode to near = 0 (`depth_mode zero`). The packer uses that setting to prebuild the matching Metal pipelines. The Mac development build compiled all 6,264 shaders from the Unity assets under `Data/` and the player in `main`. The pipeline prebuild reported zero failures.

## Frame rate

The Switch release sets Unity's `Application.targetFrameRate` to 30 and `QualitySettings.vSyncCount` to 2. The profile selects 60 FPS through the shared Unity mechanism. The rewriter found both settings at different addresses in base 1.0.1 and update 1.0.3 through Unity's internal-call table. In 1.0.3 the host applied 60 FPS, set `vSyncCount` to 1 and paced NVN presentation at one refresh per frame. The launcher offers 30 FPS, and `DM_FPS_TARGET=0` uses the game's own settings. [Unity's frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On an Apple M6 running macOS 27.2.1, update 1.0.3 went from 30.0 to 59.8 displayed FPS on the first tutorial board. The p95 display interval fell from 33.33 ms to 16.67 ms. Over roughly eight seconds at each rate, Unity's game clock advanced 8.03 seconds in 8.05 wall seconds at stock settings and 8.10 seconds in 8.10 wall seconds at 60 FPS.

## Mac verification

On an Apple M6 running macOS 27.2.1, the development build reached the title screen and first tutorial battle with FMOD audio and no runtime errors in the log.

To reach the same scene, press A at the title screen, choose **Start Tutorial**, press L for **Full Tutorial**, and press A to advance the opening comic.

## Open

- Later battles, the base release, and iOS still need validation.
