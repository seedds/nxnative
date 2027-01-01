# New Pokémon Snap (`0100F4300BF2C000`)

The [profile](game.tsv) covers update v262144 (2.0.1), Bandai Namco's engine with Wwise, Nintendo SDK 10.8.2 and NVN. It loads `main` and `sdk` without game patches.

## What it needs

The game's virtual memory regions reached 4.46 GiB into the alias space during the boot check and 4.504 GiB in the first camera lesson. Both exceed the provisional 4.375 GiB layout. The profile reserves 5 GiB for aliases and keeps the original heap and stack sizes. That holds past the first course since the SDK takes the lowest hole that fits on small alias regions ([After the first course with 5 GiB](#after-the-first-course-with-5-gib)). The game sets near depth to zero at boot.

## Found on this game

- [Shader databases in little-endian DRP packs](../../../docs/reference/shaders.md#shader-databases-in-little-endian-drp-packs) (resolved). The initial split found just eight stages in main. The 2,626 shader databases in `nx/Pack/Resident/master/Resident.drp` and `resource/nx/resource.drp` added 3,482 unique stages, covering all 66 missing keys from the early boot log. All 3,490 stages built for Mac.
- [A pipeline lookup aborts after its archive file was removed](../../../docs/reference/rendering.md#a-pipeline-lookup-aborts-after-its-archive-file-was-removed) (resolved). The second start compacted the first one's 20 small archive files and aborted about 7 s later, at the first draw that wanted a base from one of them.
- [Highest-fit placement fragments a small alias region](../../../docs/reference/memory.md#highest-fit-placement-fragments-a-small-alias-region) (resolved): [the 5 GiB region had no hole for a 192 MB request](#after-the-first-course-with-5-gib) after the first course, with 3 GiB free. On small alias regions, the SDK now takes the lowest hole that fits, with no guard between regions (`alias_only`, restored at 64 GB on Mac).

## Mac testing

On a fresh save, press A at the autosave notice, choose the text and voice languages and appearance, then select Yes. Advance the camp and lab conversations with A until Rita asks you to line up the camera with Pikachu.

The Mac development host ran with a 5 GiB alias region (`DM_ALIAS_SIZE=0x140000000`), the Metal HUD and a 60 Hz display on an Apple M4 Pro, macOS 27.2.1, Xcode 27.2 (27B52). Captures were 1920×1080. The opening camp sequence averaged 59.4 FPS over 33.6 seconds and the stationary Pikachu camera lesson averaged 59.7 FPS over 15.1 seconds, from positive `@presented_ms` intervals. The run logged no `[RED]` lines. A repeat split with the checked-in profile reproduced the tested shader packages and tables byte for byte.

### The first course

This profile's build played from an empty save through the whole first course (Florio Nature Park, day), headless on an Apple M2 Max (32 GB) with macOS 26.6 and Xcode 27.2 (27B52), with `DM_ALIAS_SIZE=0x140000000`.

- The run covered the name entry, the opening, the camera tutorial, aiming, zooming and taking photos, photo selection, scoring, the Photodex, the album, Re-snap and **Save to System**, which wrote a 1280×720 PNG to the album folder. It logged no `[RED]` lines up to the crash below.
- Over 165 s of the course the game ran at 59.6 FPS. The frame time was 16.7 ms at p50, 17.3 ms at p95 and 17.9 ms at p99, with one frame of 115 ms. The GPU time was 2.2 ms at p50 and 3.2 ms at p95.
- The save survives a restart: the game goes on at the camp after the first course, and a second course is scored against the saved Photodex.

### After the first course with 5 GiB

Resolved. Before the [placement rule](../../../docs/reference/memory.md#highest-fit-placement-fragments-a-small-alias-region), the game crashed with the 5 GiB region in both sessions that went on past the first course: at **Return to Camp**, and, after a restart from that save, while it loaded the second expedition. Both are `CRASH sig=11 addr=0 pc=sdk+0x5372d0 lr=main+0x99c88c`, on the same backtrace.

- The game asks for one address region of 192 MB (the first crash) or 224 MB (the second), gets none, and clears the null block (`main+0x99c87c` calls `memset` with address 0).
- The region is fragmented, not full. In the last `DM_REGIONS` table before each crash, about 760 regions held 2.4 GiB and 2.6 GiB was free, but the largest hole was 168 MB and 196 MB.
- More than 600 of the regions are exactly 2 MB. With the SDK's guard after each region and its 2 MB alignment, each takes a 4 MB slot. The alignment cuts for this `sdk` are already applied.
- With the placement rule (main's SDK rules, plus `place`, and the build's own host; M2 Max, macOS 26.6, 2026-12-15), the same save and scripted input played five course cycles: course, photo hand-in and scoring, camp, and the next expedition. The run had no crash and no red line. The last region table held 770 regions (642 of them 2 MB) in 2.4 GiB, all below 2.73 GiB, with one hole of 2.3 GB above them. Main's rules without `place` crashed at the first return to camp in two runs, with 3.0 GiB free and no hole over 92 MB.
- With the Mac's default 64 GB region, the same save played through both places, finished a second course and started a third without a red line. The high-water mark reached 13.25 GB, which is [not the room the game needs](../../../docs/reference/memory.md#an-alias-high-water-mark-near-the-top-is-not-exhaustion).

### Scripted input

- Headless, set `DM_KBD=<name>`. Without it the name entry counts as cancelled and asks again without end.
- **Are you ready to start?** has **No** selected, so press Up before A.
- The camera tutorial goes on only once the pointer is on Pikachu: `LLeft~0.3`, then `LDown~0.23` after the "Try lining up" prompt. For the zoom lesson hold `ZL~5` and press A.
- After a course, Minus picks photos automatically and Plus hands them in. On the album page A switches between **Save** and **Cancel Save**; B twice leaves it.

## Open

- With the placement rule the 5 GiB region lasted five course cycles. Longer play and iOS are not tested with it.
- Not tested: the other courses, motion controls, online features, the base version without the update, and iOS. All tests used the Mac development host.
