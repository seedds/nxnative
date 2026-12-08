# Bluey: The Videogame (`01008C2019598000`)

Switch update 1.0.13 (`v851968`) uses Unity 2022.3.62f2 IL2CPP, FMOD, Nintendo SDK 19.3.14 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| 5 GiB guest reservation, 4.375 GiB alias region, 16 MiB system resource | The NPDM declares the system resource. The game reaches `nnMain` without setting an SVC heap. |
| `stdalloc_cap 0x50000000` | Limits the SDK's StandardAllocator reservation to 1.25 GiB so Unity's regions fit during the opening scene. The reported application pool remains 3.21 GiB. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near depth zero. The offline pipeline archive uses the matching vertex entry point. |
| `romfs_marker Data/sharedassets6.assets.resS` | This Unity asset stream identifies the bundled RomFS. |

The shared SDK rewriter matches the address-region node area rule. This SDK already aligns large regions to 2 MiB. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

The splitter found 4,470 shaders (2,193 vertex, 2,197 pixel, 79 compute and one geometry), with 11 from the Unity player in `main`. All 4,470 compiled for Mac and iOS with zero unresolved bindings.

## Opening scene allocation crash

Selecting **Start** with the default allocator reservation and the 4.375 GiB alias region crashed at `main+0x6d8c1c`. Unity's `ALLOC_CACHEOBJECTS_THREAD` allocator received a null block from its allocation call and wrote its trailer at `0x3fffe0`. The last region table before the crash reached alias +4.373 GiB. The SDK's StandardAllocator reserved 3.14 GiB of address space and had mapped about 83 MiB of it.

With a 64 GiB alias region and the same allocator size, **Start** reached the opening cutscene. The opening used regions up to alias +5.84 GiB and mapped up to 2.52 GiB overall. The profile caps the SDK reservation at 1.25 GiB to fit that workload inside the iPhone layout. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the registered profile rendered the title, the opening cutscene and standing gameplay in the house in the **Holidays!** episode. The 150-second run with `DM_ALIAS_SIZE=0x118000000` reached alias +4.01 GiB. The final 300-frame gameplay sample had a median frame time of 16.67 ms and p95 of 16.74 ms. Stereo AudioOut reported zero underruns and the run had zero `[RED]` lines.

Press J (Switch A) at the title screen and through the first-run update notices, then select **Start**. The cutscene leads into the house tutorial. `DM_METAL_HUD=1` enables the performance overlay for a Mac host run.

The Mac app passed signature and resource checks. It rendered 600 frames through the packaged launcher with the bundled pipeline archive. The unsigned iOS IPA passed archive and resource checks.

## Open

- Later episodes, multiplayer, save reload and iPhone and iPad gameplay still need validation. The base Switch build was surveyed separately from the tested update.
