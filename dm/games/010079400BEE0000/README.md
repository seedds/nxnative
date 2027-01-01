# The Room (`010079400BEE0000`)

Switch update 1.1 (`v65536`), Unity 2017.2.1p3 IL2CPP with FMOD, Nintendo SDK 4.4.1 and NVN 53.313. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- Handheld mode gives the game the touch screen. TV mode expects a Joy-Con pointer. The touch layout leaves the picture available for gestures on iOS.
- The NPDM declares no system resource. Unity requested a 3.14 GiB heap in the standard 3.25 GiB heap region. The Mac test used the profile's 256 MiB alias region. No game-specific code patch is needed.
- Unity sets near = 0, so the profile selects zero depth for pipeline prebuilds. The split found 3,969 stages in Unity assets and four in `main`. All 3,973 compiled for Mac, and all 71 render pipelines from the existing 1.1 prewarm list loaded.

## Found on this game

- [Pinching with the Mac mouse](../../../docs/reference/services.md#pinching-with-the-mac-mouse), and with a two-finger trackpad pinch: on a MacBook trackpad the right-drag could not be done.

## Mac testing

On Apple M6, macOS 27.3 (26C62), Xcode 27.3 (27C47), the development host started from an empty save, committed the new game and reached the tutorial. Click the mode screen, then **Continue** and **New Game**. Click to begin, drag down to see the top of the safe, double-click the envelope, drag out the letter and collect the brass key.

The test opened the round box, collected and wore the eyepiece, and read the riddle. At **PINCH to Zoom Out**, right-drag from the edge toward the centre. Synthetic AppKit events exercised the game view's left and right mouse handlers. The pinch returned to the safe and advanced the tutorial.

On an Apple M1 Pro MacBook, macOS 27.2 (26B123), Xcode 27.2 (27B52), a Mac app built with the trackpad pinch (the PR author's run): at **PINCH to Zoom Out**, a two-finger trackpad pinch zoomed out and play went on past the step. The right-drag could not be done on that trackpad. Frame times and later puzzles were not recorded.

The host averaged **59.5 fps** over tutorial frames 2,401–10,400 with the Metal HUD and screenshots enabled. Median frame time was 16.67 ms and p95 was 17.00 ms. The longest frame (114 ms) coincided with a screenshot and a slow display-link callback. Resident memory stayed between 1,304 and 1,317 MB in the tutorial samples. The run had no red diagnostics or missing shaders.

The first launch captured non-silent stereo audio. The first 2,000 device callbacks included 2.82 seconds of zero padding. Later intervals were clean, including all 36,000 reported callbacks on the tutorial repeat without PCM capture. The initial underrun's cause is unknown.

## Open

Later puzzles, save reload, physical mouse and Joy-Con input, and iOS remain untested. A pinch outward (zoom in) on the trackpad and a Magic Trackpad were not tried. No IPA was built.
