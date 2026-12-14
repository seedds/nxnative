# New Pokémon Snap (`0100F4300BF2C000`)

The [profile](game.tsv) covers update v262144 (2.0.1), Bandai Namco's engine with Wwise, Nintendo SDK 10.8.2 and NVN. It loads `main` and `sdk` without game patches.

## What it needs

The game's virtual memory regions reached 4.46 GiB into the alias space during the boot check and 4.504 GiB in the first camera lesson. Both exceed the provisional 4.375 GiB layout. The profile reserves 5 GiB for aliases and keeps the original heap and stack sizes. The game sets near depth to zero at boot.

## Found on this game

- [Shader databases in little-endian DRP packs](../../../docs/reference/shaders.md#shader-databases-in-little-endian-drp-packs) (resolved). The initial split found just eight stages in main. The 2,626 shader databases in `nx/Pack/Resident/master/Resident.drp` and `resource/nx/resource.drp` added 3,482 unique stages, covering all 66 missing keys from the early boot log. All 3,490 stages built for Mac.

## Mac testing

On a fresh save, press A at the autosave notice, choose the text and voice languages and appearance, then select Yes. Advance the camp and lab conversations with A until Rita asks you to line up the camera with Pikachu.

The Mac development host ran with a 5 GiB alias region (`DM_ALIAS_SIZE=0x140000000`), the Metal HUD and a 60 Hz display on an Apple M4 Pro, macOS 27.2.1, Xcode 27.2 (27B52). Captures were 1920×1080. The opening camp sequence averaged 59.4 FPS over 33.6 seconds and the stationary Pikachu camera lesson averaged 59.7 FPS over 15.1 seconds, from positive `@presented_ms` intervals. The run logged no `[RED]` lines. A repeat split with the checked-in profile reproduced the tested shader packages and tables byte for byte.

### The first course

A separate local build of 2.0.1 played from an empty save through the whole first course (Florio Nature Park, day), headless on an Apple M2 Max (32 GB) with macOS 26.6 and Xcode 27.2 (27B52). It used its own DRP reader, which also finds 3,490 stages, and its own profile with the provisional 4.375 GiB alias region. The course has not been replayed with this profile.

- The run covered the name entry, the opening, the camera tutorial, aiming, zooming and taking photos, photo selection, scoring, the Photodex, saving to the album, Re-snap and **Save to System**. It logged no `[RED]` lines and did not crash.
- The save survives a restart: the game continues after the first course.
- Over 37 windows of 300 frames, the median frame time averaged 16.7 ms (60 FPS) and the highest p95 was 19.1 ms. The median GPU time averaged 2.3 ms and the highest p95 was 4.5 ms. The residency set peaked at 1,212 MB.
- A 63 s recording of the sound output had no gaps or clipping. It was measured, not listened to.

### Scripted input

- Headless, set `DM_KBD=<name>`. Without it the name entry counts as cancelled and asks again without end.
- **Are you ready to start?** has **No** selected, so press Up before A.
- The camera tutorial goes on only once the pointer is on Pikachu: `LLeft~0.3`, then `LDown~0.23`, then small corrections.
- After a course, Minus picks photos automatically and Plus hands them in. On the album page A switches between **Save** and **Cancel Save**.

## Open

- The first course finished with a 4.375 GiB alias region and no red line, although the boot check and the first camera lesson above went past that size. The difference is not explained; keep the 5 GiB region.
- The first load after a restart stayed on its loading screen for more than 10 s once. Three timed loads of the same save took 2–3 s. The cause is unknown.
- Not tested: this profile past the stationary camera lesson, the later courses, motion controls, online features, the base version without the update, and iOS. All tests used the Mac development host.
