# SHINOBI: Art of Vengeance (`010046701B488000`)

The [game profile](game.tsv) registers Switch update 1.21 (`v262144`) over the base package. It uses Unity 2021.3.45f2 IL2CPP and Wwise on NVN with Nintendo SDK 18.3.5. The shared host and rewriter load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resource memory. The initial heap check reached 4.27 GiB into the 4.375 GiB alias region without calling `SetHeapSize`. The [shared StandardAllocator cap](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) gives its 3.14 GiB startup request 1 GiB of address space and keeps the Switch application pool size. With the cap, the 15-second region check reached 2.26 GiB. The SDK's existing function-matched node-area and alignment cuts apply to the smaller address layout.
- The game sets NVN near depth to zero. The profile selects that mode for prebuilt pipelines.
- The shared shader readers found 5,663 shaders in the updated RomFS, 28 in the supplied DLC and 11 in `main`. All 5,702 compiled on chain `8f4a2cba9d0c` with Metal `32023.922`. All binding slots decoded and every driver-bank read was supported. Mac pipeline prebuild made 2,780 bases, deferred 13 pairs to draw time and reported zero failures.

## On the Mac

The HUD-enabled development host reached the title, created a save, played the opening VP8 movie and reached standing gameplay in Oboro Village on an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). The host reported all four supplied add-ons and mounted the data for index 2. It exited cleanly after four minutes with no runtime `[RED]` lines or logged audio underruns.

The smoke test used the profile's 4.375 GiB alias region. It reached 2.75 GiB into that region. The final 300-frame sample had a 16.67 ms median and 16.72 ms p95 frame time.

For a development run, use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and add `DM_METAL_HUD=1` to the launch command. Press J (Switch A) at the title, then choose **Play**, a **New Game** slot, **Normal Mode** and **Start Game**. Confirm the **Oboro Village** briefing to play the opening movie.

## Open

- The rewriter did not recognize the layout of Unity's `vSyncCount` getter or the instruction sequence that passes `ALLOC_BUCKET` to the allocator. The profile uses the game's own pacing and bucket reservation.
- Invalid texture-object messages appeared in the initial uncapped heap check. They were absent in the region check and gameplay smoke with the cap. The origin of those messages is unknown.
- The final Mac app and iOS IPA were skipped. The base package alone, save reload, later levels, DLC gameplay and iOS remain untested.
