# NINJA GAIDEN: Ragebound (`0100781020710000`)

Switch update 1.0.7 (`v458752`) uses Unity 2022.3.62f3 IL2CPP, Nintendo SDK 19.3.15 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000` | The NPDM declares 16 MiB of system resource. The profile gives the game a 5 GiB reservation with a 4.375 GiB alias region. |
| `stdalloc_cap 0x40000000` | Startup requests 3.14 GiB for StandardAllocator. Before the cap, the heap check saw the game use 4.25 GiB of its 4.375 GiB alias region in the first few seconds. With the 1 GiB cap, the 15-second address check reached 2.94 GiB. The Switch application pool stays at 3.21 GiB. This uses the [shared allocator gate](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) to leave room for Unity's regions within the iOS address layout. |
| `depth_mode zero` | The game sets near depth to zero, which selects the vertex entry point for prebuilt Metal pipelines. |
| `romfs_marker Data/sharedassets0.assets.resS` | Unity's shared asset file identifies the bundled RomFS. |

The existing shader splitter found 1,657 shaders in Unity assets and bundles, and 11 in `main`. All 1,668 compiled for Mac.

## Mac verification

The HUD-enabled development host reached the title screen, opening cutscene and standing gameplay on the dock on an Apple M6 Mac running macOS 27.2.1 (Xcode 27.2). The pause menu responded, and a relaunch loaded the test save through **Continue**. With the profile's 4.375 GiB alias region, mapped addresses reached about 3.25 GiB into the region in the opening stage.

Use J for Switch A, K for Switch B and Return for Plus on the Mac keyboard. Choose **New Game** or **Continue**. Return skips the opening cutscene and opens the pause menu during play.

At the dock, the foreground run held about 60 fps (16.67 ms median frame time, about 16.76 ms p95). In the covered-window run, the same scene had about 52 fps and a p95 of about 50 ms after the host [switched to its covered-window pacing path](../../../docs/reference/frame-rate.md#a-covered-windows-presents-follow-the-hosts-clock).

One launch logged 18 audio underruns (87 ms of silence) in its first reporting window. The foreground retest logged zero underruns and one 140 ms Metal residency commit during startup. Neither symptom recurred during the brief dock check.

## Open

- Later stages and iOS remain unverified. This bring-up used the Mac development host. The final Mac app and iOS IPA builds were skipped.
