# Eternal Palace Sakura (`0100BC402704C000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base NSP. The game uses Unity 6000.0.75f1 IL2CPP, Wwise, Nintendo SDK 21.4.7 and NVN. The `subsdk0` module is NintendoSDK_movie.

## Memory and rendering

The NPDM declares 16 MiB of system resources. Unity reserves memory through SDK address regions. The shared [SDK node area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched this SDK. The first 15 seconds of the Mac boot check reached alias +1.91 GiB.

The rewriter flags `ALLOC_BUCKET` at `main+0xa0c564`. Unity passes the name in `x0` to a settings wrapper at `main+0xa0f150`, which forwards it in `x1` to the allocator. The optional matcher expects the direct call. The game has no bucket overrides in `Data/boot.config` and keeps its original reservation.

The shader split found 67,192 stages under `Data/` and 11 in `main`. All 67,203 built for Mac with chain `8c76fb9e5c5b`. The profile uses `depth_mode zero` for pipeline preparation because the game sets near-zero depth at NVN initialization. Of 33,325 pairs, the prebuild compiled 33,312 bases, left 13 for first use and reported zero failures.

## Mac verification

On a fresh save, press A on **Start Game**, dismiss the welcome panel and choose **Enter Eternal Palace Sakura**. Select two starting arts with A. The test used Savage Tiger Claw and Moonbow and reached the Movement tutorial with the character, room, destination marker and HUD visible. The title screen reads `Ver. 0.2.2`. The Switch package reports `1.0.1`.

With the profile's alias and stack sizes enforced, the highest live reservation ended at alias +2.64 GiB of 4.375 GiB in the tutorial. The run exited cleanly with no `[RED]` lines or reported audio underruns. Combat, later rooms, save reload, the standalone base game and iOS remain untested.

## Frame rate

The windowed Mac development host ran on an Apple M6 with 16 GB, macOS 27.3 (26C62), Xcode 27.3 (27C47), audio and Metal HUD enabled. The game used its own present interval of 1 at 60 Hz, with a 1920 × 1080 image and a 1280 × 720 drawable.

| Scene | Game frames in 10 s | Game FPS | Frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 598 | 59.8 | 16.67 / 16.88 ms |
| Movement tutorial, standing still | 598 | 59.8 | 16.67 / 16.79 ms |

Both samples count frames by `DM_NVN_TSV` time (`@t_s`), excluding loads and screenshots. Every sampled frame had a distinct display-link target. Metal returned [no positive drawable timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time), so actual on-screen FPS is unknown.
