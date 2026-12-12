# visionOS UI harness (VisionShell)

This app compiles the production visionOS player sources (`dm/ios/Sources/Vision/*.swift` and `curve_geom.c`) with a stub engine, `Sources/VisionShellFront.m`, in place of `front_vision.m`. The stub draws a test picture into a `CAMetalLayer`, copies it to the curved screen when the mirror is on, and counts the pause and resume calls on screen and in the `guest.state` accessibility label. No game, keys or extracted files are needed, so it runs in the visionOS simulator, where the game itself cannot (the rewritten guest code and the device shader libraries are built for the device only: `dm/ios/tools/stage_resources.sh`).

- `Tests/PlayerModelTests.swift`: mode transitions and exact pause and resume counts, repeated round trips, close by any route, Settings before the game starts, persistence.
- `Tests/CurvedScreenTests.swift`: the curved mesh fits the window, stays on the window plane (centred, never at a room position) and within `PlayLayout.sceneDepth`, for every curvature and several window sizes; the texture queue is made only after a few scene updates.
- `Tests/VisionMirrorTests.swift`: the headset's frame (2560x1440 BGRA8Unorm) copies byte for byte into the sRGB queue format, another size is scaled rather than skipped, HDR passes through, and frames copied from another thread while the main thread keeps installing and dropping the queue are safe.
- `UITests/VisionShellUITests.swift`: taps Settings, the Settings window's Run, Settings again and Play, checking the guest state after each step; turns the curved screen on and checks frames reach it (the stub presents like the headset: 2560x1440, a shared event after the frame, the mirror called straight after the commit, and shows the mirror's count), and off, once and then 30 times in a row with frames flowing (the app must still be running). It also starts the app with the curve already on, four times, and checks frames reach the curve each time. The app launches with `--reset-settings`, which clears the saved dimming and curve, so a run that stopped half way does not change the next one.

XCUITest on the visionOS simulator delivers a tap aimed at an ornament to the window behind it, so the UI tests tap a copy of the tray that only this harness compiles (`VISION_SHELL`), in a strip under the picture, and check that the real ornament's buttons exist and show the current mode.

The simulator cannot check the gaze expansion (it has no eyes; the pointer hover is a stand-in) or how the curved screen looks from an angle. Check those on a headset.

From the repository root:

```sh
cd dm/ios/tests/vision
xcodegen generate --spec project.yml
xcodebuild test -project VisionShell.xcodeproj -scheme VisionShell \
  -destination 'platform=visionOS Simulator,name=Apple Vision Pro' \
  -parallel-testing-enabled NO CODE_SIGNING_ALLOWED=NO
```

The curve geometry itself is checked on the Mac by `python3 -m unittest dm/ios/tests/test_curve_geom.py`.
