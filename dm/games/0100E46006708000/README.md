# Terraria (`0100E46006708000`)

The [profile](game.tsv) covers Switch update 4.6.0 (`v1638400`) over the base game. Unity 2021.3.44f1 uses IL2CPP, FMOD and NVN with Nintendo SDK 18.3.5. The movie decoder is in `subsdk0`. The rewriter also collects `Plugins/GNS_Wrapper.nro` through the game's NRR.

## World creation

With a 4.375 GiB alias region, the loading tips kept cycling without a progress bar. Two thread samples showed `WorldGen.clearWorld` waiting in `MainThreadExecution.WaitOnMainThreadComplete` for `SetWorldSizeOnMainThread`, which allocates the tiles and map.

With the Mac's 64 GiB alias region, creating a medium world succeeded. Unity reserved 189.5 MiB at offset `0x10dc00000`, extending beyond `0x118000000`. The regions reached 4.42 GiB. The SDK's [StandardAllocator](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) reserved 3.14 GiB but mapped only 339 MiB.

The profile limits that reservation to 1 GiB with `stdalloc_cap`, keeping the full application pool. On the smaller layout, the same allocation started at `0x84800000`. A medium world generated, saved and opened. Reservations reached 3.33 GiB in gameplay. No game code patch is needed.

## Mac testing

Choose **Single Player**, name a character and select **Create**. On the world list, press **X** for a new world, keep Medium and Classic, press **X** to create it, then **A** on Play.

Unity selected near depth zero before drawing, so the profile uses `depth_mode zero` for pipeline preparation. All 4,185 Mac shaders compiled, including 11 from the executable.

On an Apple M4 Pro with macOS 27.2.1, audio and the Metal HUD enabled, the player stood at spawn in a new medium world at 1920×1080. Frames 4,201–4,800 averaged 59.9 fps rendered and 60.0 fps displayed. Median frame time was 16.67 ms and p95 was 16.73 ms. No frames were dropped in that sample.

The first run logged a thread suspension delay while the name keyboard was open. Input completed and the character save reloaded. The capped run reused that character and logged no red lines or audio underruns. Large worlds, multiplayer, extended play and iOS remain untested.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
