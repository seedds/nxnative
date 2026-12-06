#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="NxNative"
DIST_DIR="$SCRIPT_DIR/dist"
APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
BUILD_NUMBER="${BUILD_NUMBER:-$(date -u +%Y%m%d%H%M)}"
APP_VERSION="${APP_VERSION:-1.0.${BUILD_NUMBER}}"
MAKE_DMG="${MAKE_DMG:-0}"

SWIFT_ARGS=()
for arg in "$@"; do
    if [[ "$arg" == "--dmg" ]]; then
        MAKE_DMG=1
    else
        SWIFT_ARGS+=("$arg")
    fi
done

echo "Building NxNativeGUI (release, version ${APP_VERSION}, build ${BUILD_NUMBER})..."
swift build --package-path "$SCRIPT_DIR" -c release ${SWIFT_ARGS[@]+"${SWIFT_ARGS[@]}"}

BIN_DIR="$(swift build --package-path "$SCRIPT_DIR" -c release ${SWIFT_ARGS[@]+"${SWIFT_ARGS[@]}"} --show-bin-path)"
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
swift "$SCRIPT_DIR/make_icon.swift" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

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
    <string>public.app-category.games</string>
    <key>NSHighResolutionCapable</key>
    <true/>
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
