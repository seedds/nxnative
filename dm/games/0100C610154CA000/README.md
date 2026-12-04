# Shadowrun: Hong Kong - Extended Edition (`0100C610154CA000`)

The Switch update `v196608` displays version 1.3.0. It uses Unity 2020.3.25f1 IL2CPP, FMOD, Nintendo SDK 13.3.2 and NVN 55.15. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The module rewriter matched the SDK's existing [62 MiB address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) and [2 MiB large-region alignment](../../../docs/reference/memory.md#1-gb-alignment-of-regions-of-1-gb-and-more) rules. The game module needs no cuts.
- The NPDM declares 16 MiB of system resource for virtual address memory. The heap check saw `StandardAllocator` reserve 3.14 GiB and the alias region reach 4.25 GiB of its 4.375 GiB limit. The existing [`stdalloc_cap` mechanism](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics) limits that reservation to 1 GiB, leaving space for Unity's regions and preserving the Switch application pool. With the cap, the address-region check reached 2.63 GiB in the first 15 seconds of `nnMain`.
- The game sets NVN depth to near zero. `depth_mode zero` uses the same convention to prebuild pipelines. The shader split found 5,064 stages in `Data/` and 11 in `main`. All 5,075 compiled for the Mac.

## Mac testing

Tested on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), using a visible 1920×1080 window with the Metal HUD and the profile's 4.375 GiB alias limit. The game requested a two-refresh present interval on the 60 Hz display. The title averaged **30.0 FPS** over 37 seconds (1,110 frames, p95 display interval 33.42 ms). The opening cinematic averaged **30.0 FPS** over 20 seconds (600 frames, p95 33.58 ms).

The initial port run covered campaign selection, character creation and the opening cinematic. It finished without red host diagnostics. Audio output opened and startup underruns stopped once playback settled. The final Mac and iOS packages were skipped.

## Frame rate

The profile defaults to **60 FPS**. The existing [Unity frame-rate matcher](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table) finds `QualitySettings.vSyncCount` and `Application.targetFrameRate` through their registered names in both the base game and update 1.3.0. The host changes the quality level from two refreshes to one per frame and applies the corresponding NVN present cap. `DM_FPS_TARGET=0` restores the game's original pacing in a direct Mac host run.

On the same Mac at 1920×1080, the rebuilt host measured **30.0 → 60.0 FPS** at the title screen and during the opening dock dialogue in **Hard Landing**. Five-second dock samples from copies of the same autosave logged 150 → 300 frames, with p95 display intervals of 33.56 → 16.82 ms. The full nine-second dock sample at the new default averaged 59.9 FPS. The game wrote and reloaded the autosave without red host diagnostics. Base-game runtime, combat, later maps, the bonus campaign and iOS remain unverified.

## Running on the Mac

Pass the game's NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Add `DM_METAL_HUD=1` to its launch command to show the Metal HUD. Choose **New Game** and the main campaign, create and name a character, then choose **Continue** at the **Hard Landing** introduction to reach the docks.
