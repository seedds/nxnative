# Gloomhaven (`010035E0184E2000`)

The [profile](game.tsv) registers Switch update 1.0.7.0 (`v458752`) over the base game. It uses Unity 2021.3.5f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN 55.15. The shared loader handles `Plugins/ApparanceEngine.nro`, and the supplied add-ons provide licenses for indices 1, 2 and 3.

## Memory

The NPDM declares 16 MiB of system resource. The shared SDK node-area and alignment rules matched. The uncapped `StandardAllocator::Initialize` reserves 3.14 GiB at alias +0.06 GiB. Within 15 seconds of `nnMain`, Unity's later reservations extend to +4.67 GiB on the Mac's 64 GiB alias layout.

With a 4.375 GiB alias region on the Mac, `ALLOC_DEFAULT_MAIN` receives a null base for a 16 MiB block. The store at `main+0x8672cc` writes the block header at base + 16 MiB − 0x20 and faults. The existing allocator hook gives `StandardAllocator` 1.5 GiB to make room for Unity's later reservations while keeping the application's 3.21 GiB pool. With the same alias limit, live regions in the opening campaign map reached +3.46 GiB. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)

The optional `ALLOC_BUCKET` matcher leaves Unity's bucket reservation intact because the name reference does not load `x1` directly.

## Shaders

The shader split found 24,873 stages. Unity assets supply 24,862, and `main` supplies 11. All compiled for Mac with zero unresolved binding slots on Xcode 27.2 (27B52), chain `9f5440deef3b`. The game selects NVN near depth zero. The prebuild made 12,373 pipeline bases in that mode and deferred 12 pairs to first use, with zero failures.

## Mac verification

The development host played the opening movies, loaded the main menu, and created and saved a new campaign through the first party prompt on the world map. The host loaded the registered plug-in, reported all three DLC licenses, and opened stereo output. The run exited cleanly with zero runtime `[RED]` diagnostics or missing shaders. Audio output logged underruns during startup and none in the following intervals.

For a Mac development run, use the command printed by the NSP script's `--platform mac` option and set `DM_METAL_HUD=1`. Choose **Campaign** → **New**, then create a campaign to reach the map. [NSP build script](../../../scripts/build_ipa_from_nsp.py)

## Frame rate

The profile defaults to **60 fps** through the shared Unity frame-rate support. The rewriter finds Unity's `Application.targetFrameRate` and `QualitySettings.vSyncCount` through the engine's internal-call table. The host changes the active quality level from two vblanks to one and applies the same target to NVN presentation. The 60 fps choice applies to the title and the engine fields are discovered from each executable. Select 30 fps in the launcher's **Frame rate** setting or use `DM_FPS_TARGET=0` on the Mac to restore stock pacing. [Unity frame-rate support](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

The offline matcher found both fields at different addresses in the supplied base and update executables. The original Mac bring-up measured 30.0 host fps on the opening campaign map at stock pacing.

On an Apple M6 Mac mini (macOS 27.2.1, 1280 × 720 drawable), both runs of **Tutorial → The Basics** reached the opening board and advanced the trainer dialogue. The 10-second samples covered the rendered board during the opening trainer prompts.

| Pacing | Host FPS | Median host frame time | 95th-percentile host frame time |
| --- | ---: | ---: | ---: |
| Stock | 30.0 | 33.34 ms | 33.91 ms |
| Profile default | 60.0 | 16.66 ms | 17.17 ms |

Both runs exited cleanly with zero runtime `[RED]` diagnostics. FPS counts host NVN frames. Metal supplied no on-screen presentation timestamps during the samples.

## Open

Combat beyond the opening tutorial board, later campaign play, save reload, multiplayer, the base package alone and iOS device behavior are unverified. The final Mac app and iOS IPA builds were skipped.
