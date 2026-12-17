# Life is Strange 2 (`0100FD101186C000`)

The [profile](game.tsv) targets version 1.1.0 (update `v65536` over `v0`). It uses Unreal Engine 4.26, Wwise, CRIWARE, Nintendo SDK 13.3.0 and NVN. The movie module is `subsdk0`.

## What it needs

- The game asks for a 514 MiB heap at startup. The provisional 128 MiB heap failed with `SetHeapSize OOM: req 0x20200000`. Setting `mem_alias` to `0xf8000000` leaves 640 MiB for the heap and passed the second check. The NPDM declares 80 MiB of system resource. The shared Unreal matchers handle the allocator and engine region.
- The global and LIS2 LZ4 archives contain 1,777 and 41,673 shader entries. The full Mac build reported all 40,214 unique stages ready. Pipeline prebuild uses the near-zero depth mode the game selects at startup.

## Startup watchdog

**Workaround.** The startup screens run at 30 FPS for about 29 seconds before the switch to the 1920×1080 swap chain. While the game thread is submitting graphics work for the transition, Unreal's `FHeartBeatThread` reports that thread (ID `0x52`) as overdue. Its check at `main+0xb70eac` compares elapsed time with the thread's deadline. The failure path at `main+0xb70d88` records the thread ID and deliberately writes `0xe0000001` to address 3 at `main+0xb70d94`.

The default run stopped near frame 875. Setting `DM_FPS_TARGET=60` changed `t.MaxFPS` but left the opening at 30 FPS and hit the same abort near frame 883. Both runs with Unreal's `-nothreadtimeout` and the game's own frame rate reached the title. The engine reads the flag in `main+0xb717d0`. It disables the engine's watchdog for the whole run, so a later genuine hang could go unreported by Unreal. The profile confines this to Life is Strange 2. No fixed addresses are patched.

## Running on the Mac

Run [the NSP script](../../../scripts/build_ipa_from_nsp.py) with the NSP folder and `--platform mac`. Add `DM_METAL_HUD=1` to the printed command for the HUD. Press **A** at the title, select a new slot, answer the Season 1 questions, confirm gamma and choose **New Game**. First launch asks the player to agree to the privacy policy before continuing.

## Frame rate

The profile targets 60 FPS. The Switch device profile in `BaseSwitchDeviceProfiles.ini` sets `t.MaxFPS=30.0` and `rhi.syncinterval=0`. The [shared Unreal limiter](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) finds `t.MaxFPS` by name and updates both the game and render threads. Only the choice of target belongs to this game. The startup screens still run at 30 FPS. Set `DM_FPS_TARGET=30` to restore the original cap.

On the M6, the Episode 1 opening averaged **59.42 FPS** over 9,000 frames and the bus-stop conversation **59.82 FPS** over 2,100 frames with `DM_FPS_TARGET=60`. Between the same two scene changes in the opening, identified by draw counts, the original run took 87.6 seconds for 2,547 frames and the 60 FPS run took 87.2 seconds for 5,166 frames. Playback stayed at normal speed. The second run reused pipelines from the first and still had a 558 ms hitch.

With `DM_FPS_TARGET` unset, the rebuilt host logged the profile changing both copies of `t.MaxFPS` from 30 to 60. **Continue** loaded a copy of the Episode 1 save. The patrol-car sequence averaged **59.73 FPS** over 1,500 frames at 1920×1080. All rates use host frame intervals.

## Original 30 FPS Mac test

Tested on an Apple M6 with macOS 27.3 and Xcode 27.3 (27C47), in a visible window with audio and the Metal HUD. The development host received `-- -nothreadtimeout` on the command line. The profile supplies the same argument by default. Rates below use elapsed host frame time from `DM_NVN_TSV` because Metal did not report usable on-screen timestamps.

| Scene | Sample | Average FPS |
|---|---|---|
| Title | 10 seconds | 29.94 |
| Episode 1 opening, from the patrol car to the school bus | 4,500 frames, 153 seconds | 29.48 |
| Conversation after the bus arrives | 1,200 frames, 40 seconds | 29.92 |

The Episode 1 run started with an empty pipeline archive and 171 prewarm entries from the title test. The median opening frame took 33.4 ms. Some first-use pipeline compilations caused visible hitches, including a 641 ms frame. The longest interval in the sample was 936 ms during a scene transition with no new pipelines. Both runs exited cleanly without red diagnostics or logged audio underruns.

Verified the opening through Sean and Lyla walking home, subtitles and creation of the slot and settings files. Free movement, later scenes, the base game alone and iOS remain unverified. Final Mac and iOS packages were skipped.
