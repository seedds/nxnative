# The Rise of the Golden Idol (`01009F301D746000`)

The [game profile](game.tsv) registers Switch updates 1.5.0 (`v327680`) and 1.15.0 (`v983040`) over the base NSP. Both use Unity 2022.3.38f1 IL2CPP, FMOD, Nintendo SDK 18.3.2 and NVN 55.15. Only `main` changed between the two builds. The SDK and NintendoSDK_movie (`subsdk0`) have the same build IDs. Neither update needs a game-specific patch.

## Memory and shaders

The NPDM declares 32 MiB of system resources. On 1.5.0, the Mac probe with the stock 3.14 GiB StandardAllocator reservation reached alias +4.35 GiB in the 4.375 GiB fallback layout. An FMOD worker loaded a null audio state pointer from its object and faulted while reading offset `0x9d28` at `main+0x118b58c`. The [1 GiB StandardAllocator cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) leaves room for other reservations and preserves the stock 3.21 GiB application pool. The capped region check reached alias +2.44 GiB in the first 15 seconds on 1.5.0 and +2.63 GiB on 1.15.0.

The game selects near-zero depth. Both Mac builds used that mode for pipeline prebuild, with 13 pairs left for first draw and zero failures on each. All 16 render pipelines in the existing 1.15.0 prewarm list matched the 1.15.0 shader map and prebuilt successfully.

| Update | Shader chain | Stages in `Data/` | GLSLC outputs in `main` | Mac shaders ready | Pipeline bases built |
|---|---|---:|---:|---:|---:|
| 1.5.0 | `7752ec7001b4` | 579 | 11 | 590 / 590 | 258 |
| 1.15.0 | `f7bc1b4600d0` | 593 | 11 | 604 / 604 | 265 |

## Mac verification

From the title screen, press A (J on the default Mac keyboard map) on **New Game**. In the chapter selector, press D-pad Down to highlight the illustrated card and A to open **Constriction**. Press A again to enter the investigation and B to continue past its opening overlay.

**1.5.0** showed internal version 1.10.57.2594 at the title screen. Both runs exited cleanly with no `[RED]` lines or missing shaders. The 55-second FPS run passed through the title and first investigation in the 4.375 GiB layout, reached alias +2.51 GiB and committed the test save. The initial run logged 16 startup audio underruns (76.3 ms of padding). The replay logged zero underruns through 10,000 audio callbacks.

**1.15.0** showed internal version 1.21.72.3734. Two windowed runs (55 and 47 seconds) reached Constriction with the 4.375 GiB alias region and separate fresh saves. Both detected DLC indices 1 and 2, committed saves and exited cleanly with no `[RED]` lines or missing shaders. The replay dismissed the opening card and showed the investigation hotspots.

The first test save used an empty pipeline archive. The host spent 2.0 seconds building bases after audio started and logged 429 underruns (2.14 seconds of padding) in the first 2,000 callbacks, then none in the next 8,000. With the development build's prebuilt archive, the replay logged zero underruns over 8,000 callbacks.

Final Mac app and iOS IPA builds were skipped. The standalone base build, later investigations, DLC gameplay, save reload and iOS runtime are unverified.

## Frame rate

**1.5.0** was measured on an M4 Pro MacBook Pro with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). The game requests present interval 1 at 60 Hz. The Mac host used a 1920 × 1080 game image, a 2560 × 1440 drawable, audio and the Metal HUD. Each sample counts Metal's reported presentations over 10 seconds of the loaded scene.

| Scene | Displayed frames | Displayed FPS | Game frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 600 | 60.0 | 16.67 / 16.70 ms |
| Constriction, investigation idle | 600 | 60.0 | 16.67 / 16.70 ms |

**1.15.0** ran on an Apple M6 with the same macOS and Xcode versions, resolutions, audio and HUD settings. The game requested interval 1 at 60 Hz. Each sample spans 600 consecutive Metal presentation intervals (`@pres_at_ms`) between screenshots. The averages include uneven frame spacing. In the investigation, 374 intervals were 16.7 ms, 113 were 8.3 ms and 113 were 25.0 ms.

| Scene | Elapsed | Displayed FPS | Game frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen, first run | 9.992 s | 60.0 | 16.67 / 16.93 ms |
| Constriction, investigation idle on replay | 10.000 s | 60.0 | 16.67 / 16.83 ms |
