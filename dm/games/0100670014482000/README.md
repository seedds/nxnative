# Assassin’s Creed The Ezio Collection (`0100670014482000`)

Switch update 1.3 (`v196608`) includes four AArch64 programs. They share Nintendo SDK 11.4.3, NVN and the Ubisoft Scimitar engine. Program 0 starts the collection selector and relaunches itself with the launcher disabled for Assassin’s Creed II.

| Program | Contents | Game data |
|---|---|---|
| 0 | Collection selector and Assassin’s Creed II | The base and update RomFS |
| 1 | [Assassin’s Creed Brotherhood](../0100670014482001/README.md) | Add-on `0100670014483001` |
| 2 | [Assassin’s Creed Revelations](../0100670014482002/README.md) | Add-on `0100670014483002` |
| 3 | [The Lost Archive](../0100670014482003/README.md) | The same Revelations add-on |

The host uses the standard [program handover](../../../docs/reference/services.md#multi-program-applications-oeexecuteprogram). The selector mounts Revelations at DLC index 2 and the Lineage and Embers films at indices 4 and 5. The supplied dump lacked the Brotherhood add-on at index 1. Add-on indices count from the collection title ID. [Program add-on content](../../../docs/reference/packing.md#a-program-of-a-multi-program-game-mounts-the-wrong-dlc)

Each program declares zero system-resource memory. The standard 4 GiB layout fits the 3.14 GiB heap requested by AC II in its 3.25 GiB heap region. AC II reports NVN API 55.15 and sets depth near to zero. The shader splitter uses the game’s Oodle decoder to read Scimitar archives from both the base RomFS and available DLC. [Scimitar and Anvil forge archives](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives)

## Mac validation

The Mac development build used the shared rewriter and host. The split found 52,979 distinct shader keys for program 0 with the supplied DLC. The smoke tests use the libraries for the scenes exercised, built with chain `b1ae71a6f159`.

The selector rendered and relaunched program 0 into AC II. On a Mac mini with Apple M6 (`Mac18,5`), macOS 27.2.1 (`26B131`) and Xcode 27.2 (`27B52`), the HUD-enabled development host entered Story Mode and reached the playable Abstergo corridor. All 460 shaders in the test library compiled. The corridor retest had no shader misses, pipeline failures or audio underruns.

## Frame rate

All four programs default to 60 fps through the host’s [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode). The native window requests two display ticks per frame. The launcher’s **Frame rate** setting chooses 30 fps (two ticks) or 60 fps (one tick), and on the Mac also **120 fps** and **Uncapped**. The profiles use the same setting across builds; Brotherhood has the same keys, but its campaign is still untested.

120 fps does not go through the frame step: no engine limiter is raised here, so `fps_high()` would clamp `DM_FPS_TARGET=120` to 60 and log a red line. The choice sets `DM_PRESENT_HZ=120` with `present_interval display` and the display link off, and the host wakes each frame at a 120 fps deadline before its work and presents it at once ([an explicit present rate rounded every frame up to a refresh](../../../docs/reference/frame-rate.md#an-explicit-present-rate-rounded-every-frame-up-to-a-refresh)). On the 160 Hz panel the 8.33 ms period does not divide the 6.25 ms refresh, so frames alternate 6.25 and 12.5 ms and average 120, where holding each finished frame to its minimum duration measured 80 fps. 60 is paced at its own deadline the same way (57.9 fps with the minimum-duration hold). **Uncapped** turns the pacer off (`DM_PRESENT_HZ=0`), the switch the host documents as a profiling one: the game runs as fast as it can, and its frame-counted UI can drift.

In the Abstergo corridor at 1920 × 1080, AC II went from 29.8 fps on the original profile to 60.0 fps on the M6. The median displayed interval fell from 33.33 to 16.67 ms. Paired runs from the same save reached the same corridor view and dialogue on the same schedule. The steady corridor samples reported about 0.65 W of CPU power at 30 fps and 1.26 W at 60 fps. With chain `e817950f9e5c` and the profile defaults, the corridor presented at 59.95 fps over 10 seconds.

Frame-counted animations in some 2D-only scenes can advance faster at 60 fps. The **30 fps** setting restores the original presentation cadence. [FPSLocker’s AC II timing notes](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/0100670014482000/824B38A25986B2AB.yaml)

## Open

- Brotherhood gameplay requires add-on `0100670014483001`.
- Extended gameplay remains untested; 120 fps and Uncapped were validated on the Mac only, and the launcher offers them there alone.
- Full shader compilation, final macOS and iOS builds, and on-device testing were skipped.
