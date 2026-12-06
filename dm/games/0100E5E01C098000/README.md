# Darkest Dungeon II (`0100E5E01C098000`)

Switch update 1.1.0 (`v655360`) over the base game. It uses Unity 2022.3.62f2 IL2CPP, FMOD, Nintendo SDK 19.3.14 and NVN. All four supplied DLC RomFS images mounted at startup. [Game profile](game.tsv)

## What it needs

- The NPDM declares 16 MiB of system resource. The uncapped boot reached +4.26 GiB in a 4.375 GiB alias region. The existing `stdalloc_cap` limits Nintendo SDK StandardAllocator's reservation to 1 GiB while retaining the 3.21 GiB application pool. The capped startup reached +2.45 GiB in the first 15 seconds of `nnMain`, and the opening stagecoach run on the Mac reserved up to +2.90 GiB. The cap leaves space for Unity's own regions in a small alias layout. [StandardAllocator and the application pool](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)
- `subsdk0` is NintendoSDK_movie. The existing SDK-wide matcher applies the address-region node-area rule to the shared SDK build `871fb219…`, also used by Cult of the Lamb. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The game sets NVN depth to near zero. The profile uses that depth mode for offline pipeline bases. The standard shader split found 5,281 shaders, including 133 compute shaders. All 5,281 compiled for the Mac development run.

## Mac controls

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. On the Mac keyboard, J is A. Confirm the opening notice, choose **Confessions** and **New Confession**, then hold A to skip the movie. Select **Prologue** and press A again to sign and start the stagecoach sequence.

## Frame rate

The game asks NVN for two display ticks per frame in the menu and prologue, and one during the opening movie. The profile uses `present_interval display` and `fps_target 60` so the host paces gameplay at one tick of a 60 Hz display. The settings apply to the game profile across builds and use the shared host present cap. [Frame-rate settings](../../../docs/settings.md#frame-rate)

On an Apple M6 Mac mini, with a 1920 × 1080 game picture and a 2560 × 1440 drawable, a 15-second stationary stagecoach sample went from **29.8 to 59.9 displayed fps**. The median and 95th-percentile display intervals went from 33.33 to 16.67 ms. From the same saved prologue, a three-second forward input brought the coach to the same stretch of road at both rates, judged by the scenery in the captures.

## Mac validation

December 5–6, 2026, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), shader chain `de489f269296`. The development build reached the title, played the opening movies, wrote a save and entered the playable stagecoach scene. The host opened stereo audio and reported no underruns or runtime errors in the smoke run.

## Open

Final Mac and iOS builds were skipped. The standalone base version, later gameplay, DLC play and iOS remain unverified.
