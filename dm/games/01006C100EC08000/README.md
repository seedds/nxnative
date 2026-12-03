# Minecraft Dungeons (`01006C100EC08000`)

Update 1.17.0.0 (`v1769472`), Unreal Engine 4.22, Nintendo SDK 7.7.0 and NVN 53.311. The executable contains the `++UE4+Release-4.22` marker. The host loads `main`, `subsdk0` (`NintendoSDK_movie`) and `sdk`.

## Memory

The [profile](game.tsv) uses the 5 GiB layout with a 4.375 GiB alias region. The existing Unreal allocator matcher finds the slot-17 `FMallocBinned3` constructor at `main+0x16eca50`, called at `main+0x185a628`. The host installs its malloc zone. The boot's address-region check measured a reach of 0.44 GiB in the first 15 seconds of `nnMain`. [Unreal's FMallocBinned3 replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

The rewriter warns that it cannot match an Unreal engine reservation in `nninitStartup`. The call at `main+0x185a354` passes a stack slot for the output and requests 32 MiB, as confirmed by the region trace. It fits the profile without a size adjustment. [Earlier address-region report](../../../docs/reference/memory.md#a-mac-only-pack-failed-its-address-region-step)

## Shaders and DLC

The two version 1 shared shader archives held 14,287 game and 1,309 global records. The split yielded 14,903 unique shaders with the supplied DLC. The Mac shader build processed all 14,903 with zero failed shaders or undecoded binding slots. One layer-only geometry shader uses the paired vertex shader's layer entry points, which the Mac run exercised. The game sets the NVN near plane to zero. [Short version 8 Unreal paks and version 1 shader archives](../../../docs/reference/shaders.md#unreal-engine-short-version-8-paks-and-version-1-shader-archives)

The host reported and mounted all seven supplied add-on entries in the compact boot. The add-on NSPs are licenses for content in the game files.

## Frame rate

The profile targets 60 fps through the shared Unreal limiter. The rewriter finds `t.MaxFPS` and `rhi.SyncInterval` by their registered names. The Mac run changed both copies of `rhi.SyncInterval` from two refreshes per frame to one. Set `DM_FPS_TARGET=0` in a direct host run to restore stock timing. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

On Apple M6 with macOS 27.2.1, 10-second standing samples in Squid Coast showed 30.0 fps at stock and 60.0 fps after the 60 fps run settled. Median render time fell from 33.33 ms to 16.69 ms. After the same 0.65-second stick hold from the dock, the barrel moved 233 pixels down the 1080p frame at stock and 232 pixels in the steady 60 fps repeat. Both runs advanced the movement tutorial.

The 60 fps runs also had intermittent stalls, and the first logged three audio underruns. Other games were running on the Mac during the repeat. The cause of the stalls is unconfirmed. The repeat reached steady 60 fps and had zero audio underruns. Later gameplay and iOS at 60 fps remain untested.

## Mac verification

On Apple M6 with macOS 27.2.1 and Xcode 27.2, the development host ran in a window with the Metal HUD and the profile's 4.375 GiB alias region. A fresh save passed the title screen and setup, skipped Microsoft sign-in, and entered Squid Coast through **Offline Game**. The opening rendered and the host started stereo audio. The run had zero red lines, crashes or audio underruns and exited cleanly.

At the stock 30 fps target, the last sampled 300 standing frames had a median frame time of 33.36 ms and a p95 of 34.58 ms. Live regions reached 1.885 GiB into the alias region. The largest logged footprint was 2,269 MiB, with 830 MiB of Metal allocations at that sample.

The first run had intermittent stalls during character setup, with a frame-time p95 of 116–140 ms across several 300-frame samples. The saved-hero recheck showed the skin grid fully rendered with a 34.43–34.58 ms p95 after it loaded. The cause of the first run's stalls is unconfirmed.

Later missions, DLC gameplay, multiplayer and iOS remain untested.
