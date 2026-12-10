# Another Crab's Treasure (`0100A21017C42000`)

Switch update 2.0.001.6 (`v655360`) uses Unity 2020.3.48f1 IL2CPP, FMOD, Nintendo SDK 16.2.4 and NVN 55.15. The Switch control data reports 2.0.001.6. The title screen shows the internal release tag `v2.0.000.5`. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

- The rewriter matched the shared SDK rules for a 62 MiB address-region node area and 2 MiB region alignment. [Node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) and [region alignment](../../../docs/reference/memory.md#size-class-alignment-doubles-unitys-regions).
- The NPDM declares 16 MiB of system resource. In the first heap check, `StandardAllocator` reserved 3.14 GiB and the game's mappings reached +4.25 GiB in the 4.375 GiB alias region before a null-based write at `main+0x901120`. The profile uses the existing 1 GiB allocator reservation cap to leave space for Unity's later mappings in the smaller address layout. The application pool keeps its Switch size. With the cap, the address-region check reached +2.71 GiB in the first 15 seconds of `nnMain`. The opening Mac run reached +3.50 GiB with the 4.375 GiB layout. [Allocator cap](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics).
- The split found 62,338 shader stages under `Data/` and 11 in `main`. All 62,349 compiled for the Mac with zero unresolved binding slots. The game selects near-zero NVN depth, which the profile also uses for prebuilt pipelines. The prebuild compiled 31,041 bases and deferred 12 pairs to first use, with zero failures. One geometry pair has the existing compute path available. [Geometry shader paths](../../../docs/reference/shaders.md#passthrough-geometry-shaders-drawn-by-the-vertex-shader).

## Mac testing

The development host reached the title, played the intro, wrote a save and reached player control beside the Loan Shark on the opening beach. The five-minute run exited cleanly with audio enabled and zero missing shaders or red diagnostics.

The initial test ran on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52). The game used a 1280×720 NVN window crop, a 2560×1440 Mac drawable and its own two-refresh present interval on a 60 Hz display. FPS uses Metal's on-screen timestamps while the window was visible.

| Scene | Sample | Average FPS | 95th-percentile display interval |
| --- | ---: | ---: | ---: |
| Title menu | 4.95 s | 29.7 | 41.67 ms |
| Opening beach, standing still | 9.97 s | 30.0 | 33.33 ms |

The supplied base release, later gameplay and iOS remain unverified. Final Mac and iOS packages were skipped.

## Frame rate

The profile defaults to **60 FPS** through shared NVN display pacing. The game requests two refreshes when creating its swapchain. The host targets one frame every 16.67 ms. This setting applies across builds and uses the host's presentation policy. Select 30 FPS with the launcher's **Frame rate** setting or `DM_FPS_TARGET=30`. In a direct Mac run, `DM_PRESENT_INTERVAL=game DM_FPS_TARGET=0` restores the game's original pacing. [Shared NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

On the same M6 Mac mini at 1280×720, matched runs from copies of the opening autosave measured the following with warmed pipelines.

| Scene | Original pacing | 60 FPS target |
| --- | ---: | ---: |
| Title menu, about 9 s | 30.0 FPS | 60.0 FPS |
| Opening beach, about 10 s standing still | 30.0 FPS | 60.0 FPS |

On the beach, the 95th-percentile on-screen interval fell from 41.67 to 16.67 ms. A 0.60 s right-stick turn from the same save began and ended at the same compass headings at both rates. Both runs reloaded the save and exited cleanly with zero red diagnostics.

## Running on the Mac

Use `--platform mac` with the NSP script and run the command it prints. Add `DM_METAL_HUD=1` to show the Metal HUD. Press A twice to start a new game on an empty save. Let the intro play until the movement and camera prompts appear beside the Loan Shark. [NSP build script](../../../scripts/build_ipa_from_nsp.py)
