# Alba: A Wildlife Adventure (`01007FB013B10000`)

The base release, version 1.2.3 (`v0`), uses Unity 2019.4.13f1 IL2CPP, Nintendo SDK 10.4.1 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The shared SDK rewriter matches the address-region node area and large-region alignment functions. Alba needs no game-code patch. [Game profile](game.tsv) · [SDK address regions](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory and shaders

The NPDM requests 16 MiB of system resources. Unity reserved 3.14 GiB through StandardAllocator with the stock application pool. Its address reservations reached alias +3.31 GiB during the startup check and +3.41 GiB at the beach. The Mac playtest used the profile's 4.375 GiB alias region and 256 MiB stack region.

The shader split found 9,060 stages in Unity's `Data/` assets and 11 in `main`. All 9,071 compiled for Mac with chain `25b5449adec0`. NVN selected near-zero depth. The host prepared all 181 render pipelines and one compute pipeline recorded from startup through the opening beach tutorial. [Prewarm list](pso_manifest.tsv.gz)

## Mac verification

Build with `scripts/build_ipa_from_nsp.py` and `--platform mac`, then run the command it prints with `DM_METAL_HUD=1`. From a fresh save, select **New Game** with A (J on the default keyboard map). The game created its first save slot, played the beach introduction and reached the **Move Alba** tutorial. Stereo audio output was active.

The first playtest's five-second shutdown limit interrupted the pipeline archive write. The repeat allowed the host to finish, verified left-stick movement on the beach and exited cleanly.

### Loading from the external drive

The loading screen paused for 13.5 seconds on the first boot from the X9 Pro and for up to 16.1 seconds on the repeat. In all three watchdog samples, Unity's preload manager was waiting for its async reader, which was in macOS `pread` reading `Data/data.unity3d`. Each boot recovered and reached gameplay.

A title-only check kept that 200 MiB asset resident in the Mac's file cache. It used the same 179 opening pipeline entries and an empty starting archive as the repeat. Frame 300 showed the title at 29.7 seconds with the asset resident and at 105.3 seconds on the drive-backed repeat. The resident run had zero watchdog stalls. The shipped profile uses ordinary file reads.

## Frame rate

Metal display timestamps on an Apple M4 Pro MacBook Pro (48 GB, macOS 27.2.1) gave the following rates. Each sample covers ten seconds with audio and the Metal HUD enabled, a 1920 × 1080 game image and a 2560 × 1440 drawable. Alba selected present interval 2 on the 60 Hz display link.

| Scene | First run | Repeat with opening pipelines prewarmed |
|---|---:|---:|
| Title menu | 27.8 FPS | 29.6 FPS |
| Standing on the beach at **Move Alba** | 29.3 FPS | 30.0 FPS |

Later gameplay, save reload and iOS runtime remain unverified. Final Mac app and iOS IPA builds were skipped.
