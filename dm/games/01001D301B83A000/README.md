# Neva (`01001D301B83A000`)

Switch update 1.3.4 (`v589824`), Unity 2022.3.50f1 IL2CPP, Wwise, Nintendo SDK 18.3.2 and NVN. The [profile](game.tsv) loads `main`, the Nintendo movie decoder in `subsdk0`, and `sdk`.

## What it needs

Neva selects near = 0 before drawing, so the offline pipeline archive uses `depth_mode zero`. The Mac build compiled all 766 shaders, 755 from Unity data and 11 embedded in the player. The game controls its own frame rate.

## First scene allocation

The initial 15-second check reached +3.86 GiB in the 4.375 GiB alias region. Loading the first scene after skipping the movie failed twice with that layout. In the first run, Unity's `ALLOC_CACHEOBJECTS_THREAD` allocation at `main+0xad2020` returned null. The store at `main+0xad2030` attempted to clear the last 32 bytes of a presumed 4 MiB block at `0x3fffe0`. The SDK's [region alignment fix](../../../docs/reference/memory.md#size-class-alignment-doubles-unitys-regions) was already active.

With a 64 GiB address window and the same SDK alignment rules, the load succeeded and the regions reached +4.63 GiB. The SDK's StandardAllocator had reserved 3.14 GiB at startup but mapped only 0.19 GiB by then. The profile uses the existing `stdalloc_cap` setting to give it 1 GiB, leaving space for Unity's separate regions without changing the application pool. No game code patch is needed.

## Mac testing

From a fresh save, press A (J) to enter the menu, select **Start Main Story**, choose **Adventure Mode**, and confirm the brightness. Hold A to skip the opening movie.

With `DM_ALIAS_SIZE=0x118000000`, two fresh starts reached the forest. The live regions reached +2.49 GiB during the opening. On an Apple M4 Pro running macOS 27.2.1, the 1920×1080 scene at **Press X to wake up Neva** ran at 59.8 fps standing still (778 frames over seconds 86–99, median 16.67 ms, p99 16.81 ms). The window became covered at 99.23 seconds, so the sample ends before the host changed pacing. Plus opened the pause menu.

The camera move before that prompt had one 356 ms frame on the first run. The same ten seconds averaged 57.4 fps on that run and 59.7 fps on the repeat, with no repeat of the long stall.

## Open

Later gameplay, DLC content, the base-only version and iPhone runtime are untested. Testing used the Mac development host only.
