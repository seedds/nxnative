# Graveyard Keeper (`0100B6800B5C8000`)

Switch update 1.0.0.4633 (`v393216`, shown as 1.310 in the main menu). Unity 2018.3.6f1 IL2CPP, Nintendo SDK 7.3.2, NVN and FMOD. The profile loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared rewriter and host.

## Profile

- The NPDM declares 16 MiB of system resource. The [existing SDK 7.3.2 address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) match this SDK build. The startup check observed no heap request and reached 3.21 GiB into the 4.375 GiB alias region with the hardware application pool.
- The game selects near-zero NVN depth. The profile uses `depth_mode zero` for the offline pipeline bases.
- The shader split found 2,251 stages in Unity serialized assets and bundles under `Data/` and in `main`. All compiled for macOS and iOS.

## Mac playtest

Apple M4 Pro, macOS 27.2.1, Xcode 27.2 (27B52), 1920 × 1080 guest output. Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. At the title, press A, wait for the menu, then choose **Play**. On a fresh save this starts the opening cutscene. Press A through the conversation in the fog to reach the first playable scene outside the house.

The main menu, opening conversation and first playable scene ran at about 30 fps at the game's own present interval. The host reported about 3.9 GB resident outside the house, with about 1.3 GB of Metal allocations. The run logged zero runtime errors, and the Mac audio device reported zero underruns in the sampled callbacks.

## Open

Later gameplay, save reload, and iPhone and iPad playtests remain open.
