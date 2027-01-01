import Foundation
import XCTest
@testable import NxNativeCore

final class AppUpdaterTests: XCTestCase {
    func testMakeReleasesRequestDisablesLocalCache() {
        let req = AppUpdater.makeReleasesRequest()
        XCTAssertEqual(req.url, AppUpdater.defaultReleasesURL)
        XCTAssertEqual(req.cachePolicy, .reloadIgnoringLocalCacheData)
        XCTAssertEqual(req.value(forHTTPHeaderField: "Accept"), "application/vnd.github+json")
        XCTAssertEqual(req.value(forHTTPHeaderField: "User-Agent"), "NxNativeGUI")
    }

    func testParseBuildNumber() {
        XCTAssertEqual(AppUpdater.parseBuildNumber(from: "202612071002"), 202612071002)
        XCTAssertEqual(AppUpdater.parseBuildNumber(from: "1.0.202612071002"), 202612071002)
        XCTAssertEqual(AppUpdater.parseBuildNumber(from: "gui-v1.0.202612071002"), 202612071002)
        XCTAssertNil(AppUpdater.parseBuildNumber(from: ""))
        XCTAssertNil(AppUpdater.parseBuildNumber(from: "dev"))
        XCTAssertNil(AppUpdater.parseBuildNumber(from: "v1.0"))
    }

    func testExtractSHA256FromDigestAndReleaseBody() {
        let shaA = String(repeating: "a", count: 64)
        let shaB = String(repeating: "b", count: 64)
        XCTAssertEqual(AppUpdater.extractSHA256(digest: "sha256:\(shaA.uppercased())", body: "- **SHA-256:** `\(shaB)`"), shaA)
        XCTAssertEqual(AppUpdater.extractSHA256(digest: nil, body: "- **SHA-256:** `\(shaB)`\n"), shaB)
        XCTAssertNil(AppUpdater.extractSHA256(digest: "sha256:short", body: "no checksum here"))
    }

    func testSelectLatestReleaseFiltersAndComparesBuildNumbers() throws {
        let sha = String(repeating: "c", count: 64)
        let releases: [[String: Any]] = [
            [
                "tag_name": "gui-v1.0.202612071000",
                "draft": false,
                "prerelease": false,
                "html_url": "https://github.com/seedds/nxnative/releases/tag/gui-v1.0.202612071000",
                "body": "Older release",
                "assets": [
                    ["name": "NxNative-1.0.202612071000.dmg", "browser_download_url": "https://github.com/seedds/nxnative/releases/download/gui-v1.0.202612071000/NxNative-1.0.202612071000.dmg", "size": 1000]
                ]
            ],
            [
                "tag_name": "gui-v1.0.202612071010",
                "draft": true,
                "prerelease": false,
                "assets": [
                    ["name": "NxNative-1.0.202612071010.dmg", "browser_download_url": "https://github.com/seedds/nxnative/releases/download/draft/x.dmg"]
                ]
            ],
            [
                "tag_name": "other-v9.9.999999999999",
                "draft": false,
                "prerelease": false,
                "assets": [
                    ["name": "other.dmg", "browser_download_url": "https://github.com/seedds/nxnative/releases/download/other/other.dmg"]
                ]
            ],
            [
                "tag_name": "gui-v1.0.202612071005",
                "draft": false,
                "prerelease": false,
                "html_url": "https://github.com/seedds/nxnative/releases/tag/gui-v1.0.202612071005",
                "body": "- **SHA-256:** `\(sha)`",
                "assets": [
                    ["name": "NxNative-1.0.202612071005.dmg", "browser_download_url": "https://github.com/seedds/nxnative/releases/download/gui-v1.0.202612071005/NxNative-1.0.202612071005.dmg", "size": 2048]
                ]
            ],
            [
                "tag_name": "gui-v1.0.202612071009",
                "draft": false,
                "prerelease": false,
                "assets": [
                    ["name": "insecure.dmg", "browser_download_url": "http://example.com/insecure.dmg"]
                ]
            ]
        ]
        let data = try JSONSerialization.data(withJSONObject: releases)

        let older = try AppUpdater.selectLatestRelease(from: data, currentBuildNumber: 202612071002)
        XCTAssertTrue(older.isNewer)
        XCTAssertEqual(older.latest?.version, "1.0.202612071005")
        XCTAssertEqual(older.latest?.buildNumber, 202612071005)
        XCTAssertEqual(older.latest?.expectedSHA256, sha)
        XCTAssertEqual(older.latest?.sizeBytes, 2048)

        let same = try AppUpdater.selectLatestRelease(from: data, currentBuildNumber: 202612071005)
        XCTAssertFalse(same.isNewer)
        XCTAssertEqual(same.latest?.buildNumber, 202612071005)

        let ahead = try AppUpdater.selectLatestRelease(from: data, currentBuildNumber: 202612071006)
        XCTAssertFalse(ahead.isNewer)

        let dev = try AppUpdater.selectLatestRelease(from: data, currentBuildNumber: nil)
        XCTAssertTrue(dev.isNewer)
    }

    func testSHA256HexMatchesKnownDigest() throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("nxupdater-sha-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmp) }
        try Data("hello nxnative".utf8).write(to: tmp)
        // echo -n "hello nxnative" | shasum -a 256
        let digest = try AppUpdater.sha256Hex(ofFileAt: tmp)
        XCTAssertEqual(digest, "1d0122e62e04596a095d2ce961f40d1f5ad2507c6eb6a1757683d8dfdd6afc84")
    }

    func testParseMountPointFromHdiutilPlist() throws {
        let plistObj: [String: Any] = [
            "system-entities": [
                ["dev-entry": "/dev/disk9"],
                ["dev-entry": "/dev/disk9s1", "mount-point": "/Volumes/nxnative 1.0.202612071005"]
            ]
        ]
        let data = try PropertyListSerialization.data(fromPropertyList: plistObj, format: .xml, options: 0)
        XCTAssertEqual(AppUpdater.parseMountPoint(fromHdiutilPlist: data)?.path, "/Volumes/nxnative 1.0.202612071005")
        XCTAssertNil(AppUpdater.parseMountPoint(fromHdiutilPlist: Data("not a plist".utf8)))
    }

    func testValidateAppBundleAndCanReplaceInPlace() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxupdater-app-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }

        let app = root.appendingPathComponent("NxNative.app", isDirectory: true)
        let macOS = app.appendingPathComponent("Contents/MacOS", isDirectory: true)
        try fm.createDirectory(at: macOS, withIntermediateDirectories: true)
        let exec = macOS.appendingPathComponent("NxNative")
        try Data("#!/bin/sh\n".utf8).write(to: exec)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: exec.path)

        let plist: [String: Any] = [
            "CFBundleIdentifier": AppUpdater.expectedBundleID,
            "CFBundleExecutable": "NxNative",
            "CFBundleVersion": "202612071005",
            "CFBundleShortVersionString": "1.0.202612071005"
        ]
        let plistData = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        try plistData.write(to: app.appendingPathComponent("Contents/Info.plist"))

        XCTAssertNoThrow(try AppUpdater.validateAppBundle(at: app, expectedBuildNumber: 202612071005))
        XCTAssertThrowsError(try AppUpdater.validateAppBundle(at: app, expectedBuildNumber: 202612071006))
        XCTAssertTrue(AppUpdater.canReplaceInPlace(appURL: app).ok)

        // Non-.app path (e.g. swift run binary) cannot be replaced in place
        XCTAssertFalse(AppUpdater.canReplaceInPlace(appURL: exec).ok)

        // App Translocation path cannot be replaced in place
        let translocated = URL(fileURLWithPath: "/private/var/folders/xx/AppTranslocation/1234/d/NxNative.app")
        XCTAssertFalse(AppUpdater.canReplaceInPlace(appURL: translocated).ok)

        // Wrong bundle ID fails validation
        let wrongPlist: [String: Any] = [
            "CFBundleIdentifier": "com.example.other",
            "CFBundleExecutable": "NxNative",
            "CFBundleVersion": "202612071005"
        ]
        let wrongData = try PropertyListSerialization.data(fromPropertyList: wrongPlist, format: .xml, options: 0)
        try wrongData.write(to: app.appendingPathComponent("Contents/Info.plist"))
        XCTAssertThrowsError(try AppUpdater.validateAppBundle(at: app))
        XCTAssertFalse(AppUpdater.canReplaceInPlace(appURL: app).ok)
    }

    func testSwapHelperWaitsForProcessExitAndReplacesBundle() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxupdater-swap-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        try fm.createDirectory(at: root, withIntermediateDirectories: true)

        let target = root.appendingPathComponent("NxNative.app", isDirectory: true)
        let staged = root.appendingPathComponent(".NxNative-update-test.app", isDirectory: true)
        try fm.createDirectory(at: target, withIntermediateDirectories: true)
        try fm.createDirectory(at: staged, withIntermediateDirectories: true)
        try Data("old".utf8).write(to: target.appendingPathComponent("marker.txt"))
        try Data("new".utf8).write(to: staged.appendingPathComponent("marker.txt"))

        let dummy = Process()
        dummy.executableURL = URL(fileURLWithPath: "/bin/sleep")
        dummy.arguments = ["0.2"]
        try dummy.run()

        try AppUpdater.launchSwapAndRelaunchHelper(
            targetAppURL: target,
            stagedAppURL: staged,
            currentPID: dummy.processIdentifier,
            relaunch: false
        )
        dummy.waitUntilExit()

        // The helper runs on its own and deletes the backup only after the new app is in place, so wait for both
        let deadline = Date().addingTimeInterval(5)
        var swapped = false
        var leftovers: [String] = []
        while Date() < deadline {
            swapped = (try? String(contentsOf: target.appendingPathComponent("marker.txt"), encoding: .utf8)) == "new"
                && !fm.fileExists(atPath: staged.path)
            leftovers = try fm.contentsOfDirectory(atPath: root.path).filter { $0.hasPrefix(".NxNative-backup-") }
            if swapped && leftovers.isEmpty { break }
            Thread.sleep(forTimeInterval: 0.05)
        }
        XCTAssertTrue(swapped, "Swap helper should atomically replace target app after PID exits")
        XCTAssertEqual(leftovers, [], "Swap helper should clean up backup bundle")
    }
}
