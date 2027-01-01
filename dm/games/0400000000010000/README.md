# Super Mario Odyssey (Switch 2, `0400000000010000`)

The NUP carries 1.4.1 as its base package (`v0`, filename `v393216`). The [original Switch release](../0100000000010000/README.md) has the same display version and a different title ID, executable and SDK. This build uses Nintendo EPD’s sead / agl engine with NintendoWare 3.5.1, SDK 20.5.4 (Ounce) and NVN2 (device API 231.30).

## What it needs

- Load `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The latter two match [Animal Crossing: New Horizons – Nintendo Switch 2 Edition](../04006F8002326000/README.md). [`patches.py`](patches.py) serializes `InitSystem` before the fresh-save opening scene's `InitializeThread` (`HakoniwaStateDemoOpening::exeStart`, structurally matched).
- The NPDM declares no system resource. The game requested a 4.22 GiB heap in the 9 GiB Switch 2 heap region.
- Keep the default docked mode and the game’s own present interval. The full touch layout matches the original profile and includes the right stick for the camera tutorial.

## Mac verification

The development build compiled all 66,057 shaders (26,893 vertex, 39,048 pixel, 113 compute and 3 geometry) with no undecoded bindings. The pipeline prebuild completed all 39,577 pairs and all 2,708 entries in the existing prewarm list without failures.

Tested on an Apple M6 running macOS 27.2.1 with sound and the Metal HUD enabled. The game presented at 3840×2160 in a 2560×1440 drawable.

1. From a fresh save, `DM_KEYS=f1000:A` starts the opening and reaches the “Look Around” tutorial in Cap Kingdom. The game saved there. Holding the right stick left at frame 8200 did not clear the tutorial on this run.
2. Reloading that save with `DM_KEYS=f1000:A,f1300:A,f1850:RDown~2,f2000:RUp~2,f2150:RRight~9,f2800:LUp~4,f3250:A,f3500:LUp~2` cleared the camera prompt, reached the gameplay HUD and autosave, and took Mario across the fog to Cappy’s first conversation.

The opening averaged **60.0 fps** over frames 2101–3600. Cap Kingdom averaged **59.8 fps** over 1,120 frames (median 16.67 ms, p95 16.78 ms). The gameplay sample uses frames 2751–2990, 3051–3440 and 3501–3990 of the reload, excluding screenshot stalls and the period when the window was covered from frame 4015.

Both runs exited cleanly with no `[RED]` lines. The logs showed occasional hitches while loading scenes and audio underruns in the first 2,000 device callbacks of each run. Subsequent callback reports showed no underruns.

Later kingdoms, the packaged Mac app and iOS remain untested.

## Found on this game

- **Resolved: intermittent cold-launch crash without a save ([issue #4368](https://github.com/seedds/nxnative/issues/4368)).** On an empty save folder, `HakoniwaStateDemoOpening::exeStart` (`main+0x4a3a6c`) starts `al::InitializeThread` (`main+0x4a3af4` → `0x972230`, priority 47, core 0) and immediately starts `InitSystem` (`main+0x4a3afc` → `0x9ab2d0`, priority 47, core 0), whereas the with-save state `HakoniwaStateBootLoadData` (`main+0x4a234c`) waits for `InitSystem->isDone()` before starting `InitializeThread`. On Horizon, equal-priority threads pinned to core 0 never execute concurrently; on the host they ran in parallel and corrupted the unlocked `StationedResourceHeap` (`enableLock = false` at `main+0x4aa154`) and `al::ResourceSystem` tables (`main+0x948a80` / `0x948c00` / `0x949000`), crashing in 8 of 62 cold launches (~4–5 s after start). Fixed via [`patches.py`](patches.py) (`smo_opening_init_order` in [`dm/tools/engine_patches.py`](../../tools/engine_patches.py), `MATCH_STUBS`, `game` / `structural`, shared with [Switch 1 Odyssey](../0100000000010000/README.md)): start `InitSystem` on `isFirstStep` when `mSequence->mIsInitSystemDone` (`+0x1f8` on 1.4.1, `+0x1e8` on Switch 1 1.0.0) is 0 and defer `FirstSequenceScene` creation / `createSceneAsync` until `InitSystem->isDone()` returns 1 (matching `HakoniwaStateBootLoadData`, with no timeout or hook on later scene loads). Verified offline across Switch 2 1.4.1 (`dfc5bb2d…`), Switch 1 1.4.1 (`b424be15…`), and Switch 1 1.0.0 (`3ca12dfa…`) with zero false positives across 40 unrelated mains, synthetic locator tests (`test_smo_opening_init_order_locator`), and live Mac fresh-save boots on Apple M6 (`DM_PROBE=main:49fc7c,main:49fdac,main:9ab5e0` confirmed `InitSystem` completed at 6.350 s / frame 82 before `InitializeThread` entered at 6.361 s / frame 83, vs 1.5 ms overlap unpatched; 6/6 fresh-save and 1/1 existing-save boots clean with 0 `[RED]` lines). Note: `WorldResourceLoader` (`main+0x4a853c`, priority 50, core 0) also loads via `al::findOrCreateResource` with unlocked frame heaps (no failure observed).
- **Resolved: crash opening the Action Guide before travelling to the Sand Kingdom ([issue #4365](https://github.com/seedds/nxnative/issues/4365)).** `main+0x8cbe90` calls Switch 2 SDK's `nn::web::ShowOfflineHtmlPageGen0` (same ABI and SDK body as `ShowOfflineHtmlPage`, targeting Switch 1 offline web applet ID `0x01000017`), which was not hooked and crashed in `nn::applet::StartLibraryAppletImmediately`. Fixed generally in [System applets opened by `Show…` calls](../../../docs/reference/services.md#system-applets-opened-by-show-calls) (`hle_web.c`). Verified with `t_web_stack` and a Mac host build; live confirmation on a pre-Sand Kingdom save remains pending.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
