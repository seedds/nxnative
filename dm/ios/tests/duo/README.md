# iOS layout and input harness (Duo harness)

This XCTest app compiles the production iOS gamepad, layout and hosting-controller code and the vibration output (`haptics_apple.m`, `hle_haptics.c`) with inert stubs for the rest of the host runtime. Its fixture `game_profile.h` supplies no game data, so the harness does not generate or require a game profile or extracted files.

The Simulator unit tests cover portrait and landscape layout, safe areas, valid and invalid division regions, 16:9 fitting, touch hit ownership (the menu button against − / +), menu button modes (Dimmed, Auto-hide, Off), dragging, control-overlap rejection, snap-to-top-centre and persistence, touch-control customization (A/B and X/Y swap, Left stick / D-pad / Right stick / L3 / R3 toggles, solo D-pad expansion to left-stick size, Size, per-color Opacity, Reset, validation and `DM_SAVED_CHOICES=0`), multitouch and video coordinates, pose-change input release, the in-game menu's Tap toggle and its live settings (console mode, rumble, frame-rate counter) on the production root view controller, the drawable's pixel cap, the Rotation setting's orientation masks and live in-game switch (the harness's app delegate answers as the production one, `main.m`), sound and vibration through audio session interruptions with and without an end, controller-to-player slots, stale controller callbacks, and preservation of a seeded controller-motion sample across layout changes. The optional virtual-controller case runs when Simulator exposes one. They use synthetic touches, controller snapshots, hinge statuses and division callbacks; they do not exercise UIKit's own hit-testing of real touches, the menu's presentation or system touch cancellation.

The software keyboard's tests also compile the production `hle_swkbd.c`: they run from the game's `ShowKeyboard` arguments to the text it reads back.

The harness uses synthetic host state and does not validate an installed game, physical hinge sensors or device motion.

From the repository root:

```sh
cd dm/ios/tests/duo
xcodegen generate --spec project.yml
xcodebuild test -project DuoHarness.xcodeproj -scheme DuoHarness \
  -destination 'platform=iOS Simulator,id=<simulator-udid>' \
  -parallel-testing-enabled NO CODE_SIGNING_ALLOWED=NO
```

To build and install the harness app for a simulator:

```sh
DERIVED_DATA="$(mktemp -d "${TMPDIR:-/tmp}/duo-harness.XXXXXX")"
xcodebuild build-for-testing -project DuoHarness.xcodeproj -scheme DuoHarness \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath "$DERIVED_DATA" \
  CODE_SIGNING_ALLOWED=NO
DEVICE=<simulator-udid>
APP="$DERIVED_DATA/Build/Products/Debug-iphonesimulator/DuoHarness.app"
xcrun simctl install "$DEVICE" "$APP"
xcrun simctl launch "$DEVICE" org.nxnative.DuoHarness
```
