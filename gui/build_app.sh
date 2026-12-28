#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_NAME="NxNative"
DIST_DIR="$SCRIPT_DIR/dist"
APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
BUILD_NUMBER="${BUILD_NUMBER:-$(date -u +%Y%m%d%H%M)}"
APP_VERSION="${APP_VERSION:-1.0.${BUILD_NUMBER}}"
MAKE_DMG="${MAKE_DMG:-0}"
BUNDLE_REPO="${BUNDLE_REPO:-1}"

SWIFT_ARGS=()
for arg in "$@"; do
    if [[ "$arg" == "--dmg" ]]; then
        MAKE_DMG=1
    else
        SWIFT_ARGS+=("$arg")
    fi
done

# Xcode 27's default swiftbuild backend links with LC_BUILD_VERSION sdk=15.0 even when
# compiling against MacOSX27.x.sdk, forcing SwiftUI on macOS 27 into the legacy
# NSButtonAppearanceBasedVisualProvider compatibility bridge whose _NSWidgetContentStyle
# re-dirties needsUpdateConstraints during _layoutViewTree (#4167). Stamp the active SDK
# version explicitly while keeping the macOS 15.0 deployment target.
SDK_VERSION="$(xcrun --show-sdk-version)"
SWIFT_BUILD_ARGS=(
    --package-path "$SCRIPT_DIR"
    -c release
    -Xlinker -platform_version -Xlinker macos -Xlinker 15.0 -Xlinker "$SDK_VERSION"
)

echo "Building NxNativeGUI (release, version ${APP_VERSION}, build ${BUILD_NUMBER}, sdk ${SDK_VERSION})..."
swift build "${SWIFT_BUILD_ARGS[@]}" ${SWIFT_ARGS[@]+"${SWIFT_ARGS[@]}"}

BIN_DIR="$(swift build "${SWIFT_BUILD_ARGS[@]}" ${SWIFT_ARGS[@]+"${SWIFT_ARGS[@]}"} --show-bin-path)"
EXECUTABLE="$BIN_DIR/NxNativeGUI"
if [[ ! -x "$EXECUTABLE" ]]; then
    echo "Error: expected executable at $EXECUTABLE" >&2
    exit 1
fi

rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$EXECUTABLE" "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
chmod +x "$APP_BUNDLE/Contents/MacOS/$APP_NAME"

# Build AppIcon.icns directly via make_icon.swift
swift "$REPO_ROOT/dm/mac/make_icon.swift" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

# Bundle the build-required repository files as a single compressed archive so users
# do not need a separate GitHub clone and ad-hoc codesign never modifies native tools.
if [[ "$BUNDLE_REPO" == "1" ]]; then
    python3 "$SCRIPT_DIR/bundle_repo.py" \
        "$REPO_ROOT" \
        "$APP_BUNDLE/Contents/Resources/nxnative-repo.tar.gz" \
        "$APP_BUNDLE/Contents/Resources/nxnative-repo.stamp"
fi

# The privacy usage strings a packed game app carries (dm/mac/pack_app.py info_plist; NSMicrophoneUsageDescription when the game takes audio input).
# A game started from here runs as this app's child, so macOS holds this app responsible for its Bluetooth (DM_SW2), microphone (DM_MIC) and
# local network (DM_NETWORK=lan) requests and reads the strings from this Info.plist, not the game's: without the Bluetooth or microphone
# string, macOS ends the game at its first request for it (docs/frontends.md, Privacy permissions on Mac; dm/tools/tests/test_gui_app.py).
# Not a game: keep a non-game category and LSSupportsGameMode false so gamepolicyd does not enable Game Mode while the GUI is frontmost
# and throttle background apps' audio (docs/reference/frame-rate.md, macOS Game Mode on the Mac GUI makes other apps' audio crackle).
cat > "$APP_BUNDLE/Contents/Info.plist" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>nxnative</string>
    <key>CFBundleDisplayName</key>
    <string>nxnative</string>
    <key>CFBundleIdentifier</key>
    <string>org.nxnative.gui</string>
    <key>CFBundleVersion</key>
    <string>${BUILD_NUMBER}</string>
    <key>CFBundleShortVersionString</key>
    <string>${APP_VERSION}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>NxNative</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>
    <string>15.0</string>
    <key>LSApplicationCategoryType</key>
    <string>public.app-category.developer-tools</string>
    <key>LSSupportsGameMode</key>
    <false/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSBluetoothAlwaysUsageDescription</key>
    <string>Games started from nxnative connect Switch 2 Joy-Con and Pro Controllers over Bluetooth.</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Games started from nxnative use the microphone for in-game audio input.</string>
    <key>NSLocalNetworkUsageDescription</key>
    <string>Games started from nxnative find other players on this Wi-Fi for local play.</string>
    <key>NSBonjourServices</key>
    <array>
        <string>_http._tcp</string>
    </array>
</dict>
</plist>
EOF

# Ad-hoc sign so macOS Gatekeeper / launch services accept the bundle locally.
codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null 2>&1 || true
touch "$APP_BUNDLE"

echo "Packaged app: $APP_BUNDLE"

if [[ "$MAKE_DMG" == "1" ]]; then
    DMG_NAME="${APP_NAME}-${APP_VERSION}.dmg"
    DMG_PATH="$DIST_DIR/$DMG_NAME"
    STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/nxnative-dmg.XXXXXX")"
    trap 'rm -rf "$STAGE_DIR"' EXIT

    cp -R "$APP_BUNDLE" "$STAGE_DIR/$APP_NAME.app"
    ln -s /Applications "$STAGE_DIR/Applications"

    rm -f "$DMG_PATH"
    hdiutil create \
        -volname "nxnative ${APP_VERSION}" \
        -srcfolder "$STAGE_DIR" \
        -ov \
        -format UDZO \
        "$DMG_PATH" >/dev/null

    echo "Packaged DMG: $DMG_PATH"
fi

echo "Run with: open \"$APP_BUNDLE\""
