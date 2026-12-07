# NEEDY STREAMER OVERLOAD (`0100918018510000`)

Switch update 1.4.0 (`v393216`), Unity 2022.3.22f1 IL2CPP, Nintendo SDK 17.5.8, NVN 55.15 and FMOD. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` through the shared rewriter and host.

## Memory and shaders

- The NPDM declares 16 MiB of system resource. The SDK build matches the existing function-based node area and region alignment rules. [SDK address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)
- In the uncapped startup check with the iPhone-sized 4.375 GiB alias region, Unity reported `Could not allocate memory: System out of memory!` as use reached alias +4.26 GiB. The SDK's `memset` faulted at `sdk+0x50d69c` on its first store through `x0 = 0`, confirmed in the SDK with Ghidra 12.2. Unity's caller at `main+0xc05dd8` tried to clear the newly added bytes after growing the buffer.
- `stdalloc_cap 0x40000000` gives StandardAllocator 1 GiB of address space while the guest still sees the Switch application pool. The capped region check reached alias +2.88 GiB through the first 15 seconds of `nnMain`. [StandardAllocator address-space cap](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)
- The split found 2,717 shader stages in the Unity assets and bundles under `Data/` and in `main`. All compiled for Mac and iOS. The guest selects near-zero depth, which the profile also uses for offline pipeline bases.

## Mac test

On Apple M6, macOS 27.2.1 and Xcode 27.2 (27B52), the Mac host reached the Windose 20 setup dialog with the iPhone-sized alias region. The packaged Mac app loaded its bundled pipeline archive and reached the Day 1 desktop with the webcam and task manager visible, also with an isolated save and the iPhone-sized alias region. Alias use reached +3.55 GiB. The Day 1 desktop ran at 60 fps at the game's own present interval (median frame time 16.67 ms), with about 2.5 GB resident and 2.0 GB of Metal allocations. The runs logged no red diagnostics and the sampled audio callbacks logged no underruns.

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac-app` for the Finder app, or use `--platform mac` and run the command it prints. The left stick moves the on-screen cursor.

## Open

Later gameplay, save reload and iPhone and iPad playtests remain open.
