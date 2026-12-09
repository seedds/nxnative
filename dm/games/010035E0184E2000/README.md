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

On an Apple M6 Mac mini (macOS 27.2.1, build 26B131) with a 1280 × 720 drawable, the host averaged **30.0 fps** in both the main menu and on the opening campaign map over 300 frames each. The 95th-percentile host frame time was 33.56 ms in the menu and 33.50 ms on the map. FPS counts host NVN frames. Metal did not supply on-screen presentation timestamps for those samples. The profile uses the game's own two-refresh present interval.

For a Mac development run, use the command printed by the NSP script's `--platform mac` option and set `DM_METAL_HUD=1`. Choose **Campaign** → **New**, then create a campaign to reach the map. [NSP build script](../../../scripts/build_ipa_from_nsp.py)

## Open

Tactical battles, later campaign play, save reload, multiplayer, the base package alone and iOS device behavior are unverified. The final Mac app and iOS IPA builds were skipped.
