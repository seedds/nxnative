# Rune Factory 3 Special (`0100E000191B4000`)

The [game profile](game.tsv) registers Switch update 1.0.4 (`v131072`) over the base package. It uses Unity 2020.3.40f1 IL2CPP, Nintendo SDK 14.3.0 and NVN 55.15, with CRIWARE and FMOD. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The NRO collector finds `Plugins/SanDLL.nro` through `dynamic.nrr`, and the game loads it at startup. The seven supplied add-ons contain licenses for content already in the game.

## Memory and shaders

- The NPDM declares 16 MiB of system resource. The SDK matched the shared region node-area and alignment rules. With those rules, the uncapped startup reached +4.29 GiB in the 4.375 GiB alias region. The 1 GiB `stdalloc_cap` uses the shared allocator hook to leave address space for Unity's later regions while preserving the reported 3.21 GiB application pool. Capped startup and the opening scenes stayed within +2.50 GiB. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- The game sets NVN near depth to zero, which the profile also uses for offline pipelines. The standard Unity splitter found 4,023 shader stages from the RomFS and `main`. All compiled for Mac, with zero unresolved binding slots. The offline prebuild made 1,966 pipeline bases and left 12 pairs to compile on first draw, with zero failures.

## Mac testing

The development build ran on Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and shader chain `da51882ee408`. The fresh-save run used the 4.375 GiB alias region, real audio and the Metal HUD. It committed the initial save, mounted all seven DLC licenses and rendered **New Game** through the opening dialogue and Micah waking up. It presented over 13,600 frames and exited cleanly. Both the opening run and a repeat boot had zero runtime `[RED]` lines.

The opening run's empty pipeline archive took 18.1 seconds to build before the first frame. Audio started before that build finished and logged 18.15 seconds of zero padding across the first 4,000 device callbacks. The remaining reported intervals had zero underruns. A repeat boot using the prebuilt archive had zero underruns across its first 4,000 callbacks and logged 15 ms of zero padding in the next interval.

Press A (J on the Mac) to dismiss the bonus notices, choose **New Game** and advance the opening dialogue.

## Open

- Free movement, later gameplay, save reload, the base package on its own and iOS remain unverified. The final Mac app and iOS IPA builds were skipped.
