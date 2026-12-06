# StarVaders (`0100F57028F40000`)

Switch update 1.0.3 (`v65536`), Nintendo SDK 21.4.0. Unity 6000.0.74f1 IL2CPP with NVN and FMOD. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The [profile](game.tsv) registers the tested build of each module.

## What it needs

- The NPDM declares 16 MiB of system resource. Unity maps pages in its alias region and sets no heap. The Mac address-region check reached 1.66 GB into the alias region in the first 15 seconds of `nnMain`, within the profile's 4.375 GiB allocation.
- Unity sets the NVN depth mode to near = 0 (`depth_mode zero`). The packer uses that setting to prebuild the matching Metal pipelines. The Mac development build compiled all 6,264 shaders from the Unity assets under `Data/` and the player in `main`. The pipeline prebuild reported zero failures.

## Mac verification

On an Apple M6 running macOS 27.2.1, the development build reached the title screen and first tutorial battle with FMOD audio and no runtime errors in the log. The game's interval of two 60 Hz ticks yielded **30.0 fps** over 10 seconds on the tutorial board, with a 33.48 ms p95 frame time. This is the host's present rate. macOS reported the game window as covered during the sample, so display timestamps were unavailable.

To reach the same scene, press A at the title screen, choose **Start Tutorial**, press L for **Full Tutorial**, and press A to advance the opening comic.

## Open

- Later battles, the base release, and iOS still need validation.
