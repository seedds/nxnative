# Mini Motorways (`01000D3015088000`)

Switch update 1.22 (`v1703936`) uses Unity 2022.3.62f2 IL2CPP, FMOD, Nintendo SDK 19.3.14 and NVN 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The existing NRO loader also loaded both registered plug-ins, `decompressAudio.nro` and `dpcPlatform.nro`.

## What it needs

- The [profile](game.tsv) uses the 16 MiB system resource declared in the NPDM. The SDK takes the same [address-region node area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) as [Bluey: The Videogame](../01008C2019598000/README.md), which ships the same SDK build.
- The compact 4.375 GiB alias region reached +4.26 GiB during the initial heap check. `stdalloc_cap 0x40000000` gives the Nintendo SDK's `StandardAllocator` a 1 GiB address region and leaves the reported 3.21 GiB application pool intact. With the cap, the opening tutorial's live reservations reached +2.54 GiB in the compact layout.
- `depth_mode zero` matches the game's `nvnDeviceSetDepthMode` call for offline pipeline prebuild. The Unity shader split found 2,843 stages under `Data/` and 11 in `main`. All 2,854 built for the Mac with Xcode 27.2. Pipeline prebuild handled 1,403 pairs with 1,390 compiled bases and 13 deferred to draws, with zero failures.

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints with `DM_METAL_HUD=1`. On a fresh save, press J (Switch A) twice through the welcome prompts to reach the road-building tutorial. The tutorial prompts the player to hold A and move the left stick to draw a road.

An Apple M6 Mac mini running macOS 27.2.1 rendered the opening tutorial at 1920×1080. With the normal Mac layout and `DM_WINDOW_TOP=1` keeping the window visible, the 20-second standing sample showed 1,200 frames at 60.0 fps, with a 16.72 ms p95 frame time and zero dropped frames. The 46-second run exited cleanly with zero `[RED]` lines or audio underruns.

The compact-layout run reached 59.9 fps (16.78 ms p95) over 20 seconds. Both plug-ins loaded and the game drew without missing shaders. Later in that run, critical system memory pressure coincided with display and audio callback stalls, and shutdown exceeded the diagnostic runner's timeout. A 115-second repeat with the normal Mac layout exited cleanly with zero `[RED]` lines. Its display callbacks ran at 30 Hz before the window became covered, after which the game loop ran at 60 fps on the host clock. The frame rate measurements used the game's requested present interval of 1.

## Open

- Road placement and later cities were outside the standing smoke test. The base game was not run separately. Final Mac and iOS app builds and iOS device testing were skipped.
