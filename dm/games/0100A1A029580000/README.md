# SONIC PICO PARK (`0100A1A029580000`)

The [profile](game.tsv) registers Switch update 1.0.1a (`v131072`) over the base game. The title screen shows 1.0.1. The game uses Unity 6.3 IL2CPP, FMOD, and NVN with Nintendo SDK 22.2.8. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.

## Profile and shaders

- The NPDM declares 16 MiB of system resources. Unity takes virtual address regions, reaching +1.04 GiB in the first 15 seconds of `nnMain` against the profile's 4.375 GiB alias region. The existing SDK-wide matcher applies the address-region node-area rule. [Unity 6 address regions](../../../docs/reference/memory.md#unity-6-takes-its-memory-with-no-standardallocator-and-no-heap)
- Unity selects near-zero NVN depth, so the offline pipeline bases use the matching vertex entry. The standard shader split found 832 programs. All 832 built on the Mac with chain `0097adfa5125`. Pipeline prebuild built 364 bases, deferred 13 pairs to the draws, and reported zero failures.

## Mac route

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the printed command with `DM_METAL_HUD=1`. At the title press **+**, confirm Local Play Mode and 2 Player Game, and use the left stick to select Yes. With two controllers connected, select both characters, press **+**, and confirm Yes again. Select World, the first world, and level 1-1. The smoke runs used the host's scripted controllers for the two-player session.

## Mac validation and frame rate

The title requests one vblank per frame (`vSyncCount = 1`). Before the host and rewriter pacing fixes, both Mac development boots on an Apple M6 Mac mini (macOS 27.2.1, DELL U2725QE 120 Hz VRR display, 1920 × 1080 game surface, 2560 × 1440 drawable) dropped to **49.2 displayed FPS** (16.67 ms median, 38.70 ms p95; 213/1,000 multi-tick frames) on the display link and **49.7 game FPS** (17.11 ms median, 33.87 ms p95) when covered. Unity's NVN vblank waiter (`main+0x600310`) waits for a fresh timestamp from its `vi::GetDisplayVsyncEvent` listener (`main+0x5e4250`) and then rejects any interval shorter than 15.0 ms (`0.9 / 60` s): VRR display-link callbacks dipped to 12.5–14.9 ms, and the host's non-display-link fallback timer used raw `nanosleep` with macOS timer slack (4.3–14.9 ms). [Unity's NVN device waits for its own vblank period](../../../docs/reference/frame-rate.md#unitys-nvn-device-waits-for-its-own-vblank-period)

With `vsync_sleep_until` in `hle_sdk16.c`, fresh-stamp verification for the relocated Unity NVN waiter in `unity_fps.py`, and automatic single-vblank threshold clearing at native `vSyncCount == 1` in `hle_fpslock.c` (no profile `fps_target` needed):
- Standing still in level 1-1 for 15 seconds with `DM_METAL_HUD=1` and audio on matched the display link 1:1 with **0/900** multi-tick frames and **0** empty display-link ticks (**61.66 displayed FPS / 61.58 game FPS** following the 120 Hz VRR display link, 16.63 ms median / 20.25 ms p95 game frame time, 16.67 ms median / 25.47 ms p95 display interval, 0 new pipelines, 0 `[RED]` lines, 0 audio underruns).
- Covered-window pacing held **60.0 game FPS** (16.67 ms median / 17.22–17.35 ms p95); probed under `DM_VSYNC_HZ=60`, Unity's vblank timestamp deltas tightened from 4.34–104.81 ms (27/148 rejected) to **16.38–17.06 ms** (p50 16.67 ms, p95 16.70 ms, **0/121 rejected**).
- `DM_FPS_TARGET=30` retains the two-vblank elapsed-time check (`p50 33.34 ms`).

## Found on this game

- [Unity's NVN device waits for its own vblank period](../../../docs/reference/frame-rate.md#unitys-nvn-device-waits-for-its-own-vblank-period): relocated Unity 6.3 NVN waiter fresh-stamp recognition (`unity_fps.py`), automatic single-vblank clearing at native `vSyncCount == 1` (`hle_fpslock.c`), and precise fallback `vi::GetDisplayVsyncEvent` pacing (`hle_sdk16.c`).

## Open

Later levels, other modes, physical multiplayer controllers, standalone `v0`, and iPhone and iPad remain untested. Final Mac and iOS packages were skipped.
