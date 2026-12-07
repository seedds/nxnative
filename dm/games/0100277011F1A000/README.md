# Super Mario Bros. 35 (`0100277011F1A000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`) over the base NSP. The game uses NintendoWare Bezel Engine 1.48.0, Nintendo SDK 9.6.0 and NVN. It loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`.

## Profile and shaders

- The NPDM declares zero system resource memory. Startup requests a 3.14 GiB heap in a 3.25 GiB heap region. The game sets NVN near depth to zero, which the profile selects for offline pipeline prebuild.
- The standard [Bezel Engine archive reader](../../../docs/reference/shaders.md#bnsh-in-bezel-engine-archives) handles the `.bea` files. All 2,017 shaders built on chain `cb83384d4e4b` with Metal `32023.922`. The build generates the shader tables from the game files.

## Offline Course Practice

Nintendo ended the online service on March 31, 2021. **35-Player Battle** and **Special Battle** depend on that service. [Nintendo's service notice](https://www.nintendo.com/en-gb/News/2021/March/Important-information-regarding-the-end-of-Super-Mario-Bros-35th-Anniversary-1931798.html)

- On the unmodified 1.0.2 build, choosing 1-1 in **Course Practice** loaded the course archive and returned to the menu. The practice manager entered state 1 at `main+0xf254`. Its `nn::nifm::IsNetworkAvailable` check returned false, and `main+0xf2f0` took the menu-return path. The [rewriter patch](patches.py) selects the existing local gameplay state 4 after the initializer has set up the course. The store still clears the step and the following instruction clears the timer.
- On a fresh save, the picker showed only 1-1 as open. Its single call at `main+0x56b2c` reads the practice unlock bit at `main+0x9c2f0`. Original unlocks depended on reaching courses in 35-Player Battle. The patch returns true for that picker query and preserves the game's saved progress. The [bros35 practice implementation](https://github.com/gminustwo/bros35/blob/main/runtime/hle/practice.c) corroborates the practice states and course flags.
- The rewriter requires both functions to match on unregistered builds. Both matched on a copy of 1.0.2 with a different build ID. The base release matched only the picker query, so it receives neither change.

## Mac development playtest

Use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` with the update present. Add `DM_METAL_HUD=1` to its run command. Dismiss the Daily Challenges panel with B, select **Course Practice** and choose a course with the D-pad and A.

On Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development host rendered 1-1 and 1-2 with the current clock and the network offline. A fresh save showed all 32 courses in the picker. The last 300 sampled frames of the 1-2 run had a 16.67 ms median and 16.75 ms p95. The run exited cleanly with no runtime `[RED]` messages. One startup audio sample reported 95 ms of zero-padding. Both later samples reported zero.

Gameplay was checked briefly in 1-1 and 1-2. The final Mac app and iOS builds were skipped. The base release and iOS gameplay remain untested.
