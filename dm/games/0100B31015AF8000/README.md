# Death's Door (`0100B31015AF8000`)

The [profile](game.tsv) registers Switch update 1.1.6a (`v196608`) over the base NSP. It uses Unity 2019.4.29f1 IL2CPP, Wwise, Nintendo SDK 12.3.6 and NVN. `subsdk0` is NintendoSDK_movie. The shared rewriter matches the SDK's address-region node area and large-region alignment rules. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory and shaders

The NPDM declares 16 MiB of system resources. During the address-region check, Unity used a 3.14 GiB StandardAllocator reservation and the game's regions reached 3.80 GiB into the profile's 4.375 GiB alias region in the first 15 seconds. The windowed Mac run used the host's 64 GiB alias region and logged mapped addresses up to alias +4.02 GiB by the opening. Resident memory was about 1.8 GiB at the bus stop.

The shader split found 14,232 stages in Unity assets under `Data/` and 11 in `main`. All 14,243 compiled for the Mac using shader chain `b341aeaeeb85`. The game selects near-zero depth at NVN initialization. All 75 entries in the existing 1.1.5 prewarm list built successfully with the 1.1.6a shaders.

## Frame rate

The Switch build asks NVN for two vblanks per frame. The profile defaults to 60 fps through the shared Unity frame-rate support. The rewriter finds Unity's settings through its internal-call table, and the host sets `QualitySettings.vSyncCount` to one and presents at the selected rate. The launcher offers 30 fps. `DM_FPS_TARGET=0` restores the game's own pacing. [Unity frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On the Mac setup below, six-second samples counted 30.0 → 60.0 fps at the title and 30.0 → 59.5 fps standing at the bus stop, using frames taken by the display link. The median interval between bus-stop submissions fell from 33.32 to 16.65 ms. The 60 fps run had one 206 ms frame near the start of that sample. A 1.4-second left-stick hold from the same starting position ended beside the same steps at both rates, with the camera travel differing by about 2.5%.

## Mac verification

The development host reached the title screen, started a new game, advanced both bus driver lines and reached player control outside Reaping Commission Headquarters. It committed the save and exited cleanly, with no `[RED]` lines or reported audio underruns. To reproduce the opening, press A on **Start**, A on the new slot, A on **Start** under that slot, then A to advance each of Sharon's lines. J is Switch A on the default Mac keyboard map.

Measured on an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), with a 1920 × 1080 picture in a 1280 × 720 window, audio and Metal HUD enabled. The original bring-up sampled the game's stock pacing.

| Scene | Submitted frames | Submitted FPS | Frame time p50 / p95 |
|---|---:|---:|---:|
| Title screen | 300 in 10 s | 30.0 | 33.35 / 33.98 ms |
| Bus stop, standing still | 299 and 300 in two 10 s samples | 29.9–30.0 | 33.34–33.36 / 34.09–34.20 ms |

The transition into the opening compiled pipelines during two 64–75 ms frames. Across 43 seconds standing at the bus stop, three of 1,287 submissions took 72–130 ms between frames, with no pipeline compile in those frames. The second 10-second sample's longest frame was 35 ms.

The base version alone, later gameplay, save reload and iOS runtime are unverified. Final Mac app and iOS IPA builds were skipped.
