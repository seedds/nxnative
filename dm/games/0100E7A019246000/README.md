# Library Of Ruina (`0100E7A019246000`)

Switch update 1.03 (`v262144`) over the base cartridge uses Unity 2021.3.19f1 IL2CPP with FMOD, Nintendo SDK 15.3.2 and NVN API 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The [profile](game.tsv) uses the Switch application pool and the NPDM's 16 MB of system resource. Startup sets no heap. The first 15 seconds in `nnMain` reserved through 3.87 GiB of the profile's 4.375 GiB alias region.
- The game sets the NVN depth mode to near = 0 during startup. The profile uses the same mode for pipeline prebuild.
- The existing Unity shader reader extracts the programs in `Data/`, including UnityFS bundles with the `.pres` extension. The split found 16,841 shaders, including 11 GLSLC programs in `main`. Xcode 27.2's locked Metal compiler built all of them for the Mac. Pipeline prebuild made 8,355 bases, deferred 12 pairs to their first draw and reported zero failures.
- The rewriter matches `EntryScene.GoToTitle_Controller` and the game manager's option code. The controller uses the initialized game options if its local copy has yet to be set by the splash callback. Both options take the game's original language check and scene load path.

## Opening stalls on the closing logo

On a fast startup, `GlobalGameManager` finishes loading data and invokes the title setup before Unity finishes its splash. `EntryScene.GoToTitle_Controller` sets `_nowLoading` and reads `EntryScene._option` at `main+0x211028c` in 1.03. The option field was null at frame 480 and the coroutine threw there. `EntryScene.OnPlayEnd`, which assigns the field after the splash, only ran at frame 511. A slower unmodified boot loaded `Stage_Hod_New` before the intro and reached the title screen.

Without the scene load, `GameSceneManager` and `UISoundManager` are absent. Unity's `VideoPlayer` finishes, but `GameOpeningController.Update` requires the sound manager before it can call `StopOpening`. A diagnostic that bypassed this guard released the movie, then the opening callback threw because the scene manager was also missing. The [title controller fix](patches.py) uses the options that `GlobalGameManager` has already loaded, so the game's loading fade starts the scene. The movie and the scene callback then follow their original paths.

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then use the printed launch command with `DM_METAL_HUD=1`.

The rewritten 1.03 build used the game manager's options at frame 479, while the local field was still null. The splash callback ran at frame 510, the scene and sound managers initialized, and the full intro ended at 127 seconds. New Game reached Canard, Scene 1. A advanced to the first dialogue and R ran the dialogue on autoplay. The development host reported no red lines through the sample.

### Frame rate

Apple M6 Mac mini, macOS 27.2.1, 1920×1080 game output. The first interactive dialogue in Canard, Scene 1, showed 1,200 frames on screen in 20 seconds at 60.0 fps, with a 16.67 ms p95 present interval and zero discarded presents. The unmodified boot that stalled could not reach this scene for comparison. The opening movie also presented at about 60 fps, with about 30 pictures per second in the clip itself.

## Open

- The movie submits 3,232 AVC pictures and acquires 3,231. The decoder holds the last picture in its [H.264 reorder queue](../../../docs/reference/movies.md#h264-output-without-end-of-stream). Delivering that picture and end-of-stream on both native tracks did not advance the stuck title. This did not prevent startup after the title scene loaded.
- The base cartridge does not match the 1.03 title controller fingerprint. The rewriter leaves it untouched and reports the mismatch. The base cartridge, combat and iOS device behavior remain unverified. Final Mac and iOS app builds were skipped.
