# FINAL FANTASY VII REMAKE INTERGRADE (`040093D0233B0000`)

Switch 2 version 1.0.1 (`v0`), Nintendo SDK 20.5.15 (Ounce), NVN2 231.30 and `NintendoSDK_movie`. The middleware tag in `main` identifies Unreal Engine 4.18.3. The allocator shares the slot layout that the rewriter calls UE 4.24.

## Mac verification

On an Apple M5 Max running macOS 27.2.1, two fullscreen launches through **Play Game** reached the title screen. In Chapter 1 on Normal, a new game reached the platform, cleared two fights and saved in slot 01 at the Ticket Gates. **Continue** restored the level 7 party after relaunch and the next fight by the stairs played through to victory. The first and third fights averaged 29.9 and 29.7 fps, with an occasional longer frame when new pipelines compiled. Audio played through the Mac speakers. Later chapters, INTERmission and iOS remain untested.

Choose **Play Game** in the launcher. Press A at the title screen, select **New Game** and confirm the camera and difficulty choices. To skip the opening movie, press Plus, then Down and A. Use the left stick to move along the platform. Dismiss tutorials with Plus, attack with Y, guard with R, dodge with B and press A for commands. Open the main menu with Plus and press X to save.

## Memory

The Mac reserves a 128 GiB alias region. Unreal requests 62 GiB at startup. The shared allocator matcher finds `FMallocBinned3` at the call from `main+0x2b2b718` to `main+0x2a34bcc`. The guest publishes the object at `main+0x2a417cc`, then calls slot 18 of its vtable at `main+0x2a41838`. The original callback at `main+0x2a1dc1c` returns immediately. Copying only slots 0–17 left a null target and crashed before the title screen.

## Frame rate

The game passes the same interval to NVN and to the display service at `main+0x64beac` and `main+0x64beb8`. The latter call requests that many ticks at 120 Hz. Four ticks mean 33.33 ms per frame. Counting them at 60 Hz doubled the hold to 66.67 ms. The profile leaves the game's own frame limit in place.

## Graphics

The Mac build compiled all 11,659 shaders. The game sets NVN depth to near = 0. The provisional archive used near = −w and the host rejected it. The profile specifies `depth_mode zero` to build the matching `main0_z` pipelines.

## Found on this game

- [The optional allocator initialization callback after the slot-17 name getter](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)
- [Switch 2 extended swap intervals at 120 Hz](../../../docs/reference/frame-rate.md#fixed-swap-intervals-counted-at-120-hz)
- [Offline pipeline archive and profile depth disagree](../../../docs/reference/shaders.md#offline-pipeline-archive-and-profile-depth-disagree)
