# Taiko no Tatsujin: Rhythm Festival (`01006B0016AD6000`)

The [profile](game.tsv) registers Switch update 7.0.0 (`v2162688`) over the base NSP. It uses Unity 2020.3.26f1 IL2CPP, CRIWARE, Nintendo SDK 13.3.2 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Memory and shaders

The NPDM declares 128 MiB of system resources. No process heap resize was observed during startup. The SDK's StandardAllocator reserved 3.12 GiB. In the first 15 seconds of `nnMain`, reservations extended to alias +4.10 GiB, within the 4.375 GiB profile alias region.

All 1,305 stages from `Data/` and `main` compiled for the Mac with chain `7752ec7001b4`. The game sets NVN's near plane to zero. The Mac pipeline prebuild built 607 bases, left 12 pairs for first draw and reported zero failures. It also prepared the 36 existing prewarm entries.

## Mac verification

The windowed development host reached the title and first-run agreement prompt from a fresh save on an M4 Pro MacBook Pro (macOS 27.2.1, Xcode 27.2 build 27B52) with `DM_ALIAS_SIZE=0x118000000`, the prebuilt pipeline archive, audio and the Metal HUD enabled. Press L+R (Q+E on the default Mac keyboard map) to start. Declining the first-run agreement returns to the title.

After accepting the agreement, press Plus (Return) to skip the Chapter 1 dialogue, confirm the Pro Controller preset and press Plus to leave the button tutorial. This starts **Donderful Everyday** on Easy. The chart ran to the results screen while idle. Live regions extended to alias +4.27 GiB at the results screen. Both runs exited cleanly with zero `[RED]` lines.

| Scene | Displayed frames | Sample | Displayed FPS | Display interval p95 / p99 |
| --- | ---: | ---: | ---: | ---: |
| Title screen | 360 | 6 s | 60.0 | 16.67 / 16.67 ms |
| Donderful Everyday, first foreground sample | 600 | 10 s | 60.0 | 16.67 / 16.67 ms |
| Donderful Everyday, later foreground sample | 1,777 | 30 s | 59.2 | 16.67 / 25.00 ms |

Samples count Metal presentation timestamps for a 1920 × 1080 game image in a 2560 × 1440 drawable.

## Audio

The song's stereo `AudioOut` (#2) opens at `main+0x17d9718`. The worker at `main+0x17d9000` submits two 320-frame buffers, waits for the release event at `main+0x17d91d0`, then takes and refills the released descriptors at `main+0x17d9238`. At 48 kHz, the Mac requests 240 frames at a time. The original run logged 394 underruns and 1,188.5 ms of zero padding across 30,000 callbacks. Of those, 300 underruns and 993.4 ms fell in callbacks 16,001–26,000.

In the contention trace, one release waited 16.05 ms for the host notifier. Signaling took 0.009 ms and the game reclaimed and refilled the buffer within 0.04 ms. The host kept partial descriptors one callback longer than necessary at the nominal 5 ms device cadence. Returning them as soon as the remaining PCM is copied gives the producer another callback to refill. [AudioOut refill deadlines](../../../docs/reference/audio.md#audioout-refill-misses-its-deadline-at-the-nominal-device-cadence)

In a matched pair of song runs, nine seconds of CPU contention with the host process deprioritized raised underruns in the affected 2,000 callbacks. The tail copy reduced them from 232 to 8 and zero padding from 1,055 to 35 ms in that pair. The other 8,000 callbacks in each run logged zero underruns.

The [release notifier](../../../docs/reference/audio.md#audioout-release-events-arrive-late-under-cpu-load) ran at priority 31 while the game thread waiting on it ran at 47. With the host at its normal priority and 14 interactive CPU workers busy for nine seconds, explicitly requesting interactive QoS brought the notifier to 47. These measurements cover 1,500 releases in callbacks 4,001–6,000 on the M4 Pro. Both runs used the tail copy, had zero song underruns across 10,000 callbacks and displayed 600 frames in the 10-second load window (60.0 FPS).

| Time from descriptor release | Before, p99 | After, p99 |
| --- | ---: | ---: |
| Notifier starts signaling | 7.445 ms | 0.038 ms |
| Refilled descriptor requeued | 7.463 ms | 0.069 ms |

The separate six-channel output (#0) was already playing silence when first-frame shader preparation parked guest clock readers. In one startup trace all 20 underruns (48.7 ms) occurred during the 100.7 ms clock hold after 46 blocks. The first nonzero PCM was in block 332 (zero-based). With background preparation the same boot logged zero underruns. Keep normal shader preparation enabled.

### Forced background priority

Running 12 interactive workers for nine seconds while applying `taskpolicy -b` to the game produced a different limit. macOS lowered the device callback, release notifier and refill thread to priority 4. In a separate paired test, both default and interactive notifiers ran at 4 under this policy. Even an experiment requesting real-time scheduling for the notifier and the guest wait showed the same cap. The longest observed release-to-refill interval was 233 ms. The game's two blocks hold 13.3 ms of PCM, plus any tail already copied by the host.

With both fixes and no inputs after the song opened, the uninstrumented host logged 60 song underruns (256.7 ms) in the affected 2,000 callbacks, and zero in the other 8,000. Output #0 also ran dry under this load. The forced-background counts vary between runs. The earlier 232-to-8 result describes one pair only.

## Open

- Forced background priority under CPU contention can still exhaust the audio queue. We should leave the OS policy and queue capacity alone. More buffering would add latency to rhythm play.
- Rhythm input-to-audio timing, DLC playback, online play and iOS runtime remain unverified. The final Mac app and iOS IPA builds were skipped.
