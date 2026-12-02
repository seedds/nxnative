# Bluey's Quest For The Gold Pen (`0100EF802631A000`)

Switch update 1.0.4 (`v196608`) was tested with the base XCI and update NSP. It uses Unity 6000.0.62f1 IL2CPP, FMOD, Nintendo SDK 20.5.29 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares a 16 MiB system resource. Unity reserves and maps its own memory in the alias region. The existing SDK-wide rule matches `AddressRegionManager` at `sdk+0x145d0c` and `sdk+0x145d78`. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- The game selects near-zero depth. `depth_mode zero` makes the prebuilt pipelines use the corresponding vertex entry point.
- The splitter found 2,479 shaders, including 11 in `main`. All 2,479 compiled for the Mac with zero unresolved binding slots or kinds. Pipeline prebuild made 1,185 bases, leaving 13 pairs to be built on demand, with zero failures.

## Mac playtest

On an Apple M6 Mac mini with macOS 27.2.1, Xcode 27.2 (27B52) and shader chain `038a6eab5c4a`, the development host rendered the title, opening cutscene and standing gameplay in **The Meadow**. It wrote a save in the first slot and loaded it back into The Meadow with the profile's 4.375 GiB alias region. The highest reserved address on that run was alias +1.34 GiB. The last 300-frame sample had a median frame time of 16.67 ms and p95 of 16.74 ms. Stereo AudioOut reported underruns during startup only, and both runs had zero `[RED]` lines.

Build with `scripts/build_ipa_from_nsp.py <game folder> -k <prod.keys> --platform mac` and use the command it prints with `DM_METAL_HUD=1`. After the first-run privacy screen, press J (Switch A) to choose **Play** and a save slot. Hold J to skip the opening cutscene, then press J on the map to enter The Meadow.

## Open

- The game's `NintendoStorageManager.SaveThread` consumed about 0.98 CPU-seconds per second at the title and in The Meadow. The IL2CPP method table and metadata place `<SaveThread>d__10.MoveNext` at `main+0x3260780`, with the sampled path repeatedly returning from the monitor release to the queue check (`main+0x3261604` to `main+0x32609f0`). The thread made seven SVCs in 46.8 seconds of gameplay. The save was written and reloaded successfully. CPU use on a Switch and the device impact on iOS are unmeasured.
- Later areas, the standalone base build and iOS gameplay remain untested. Final Mac app packaging and the iOS build were skipped.
