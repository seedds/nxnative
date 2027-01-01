import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import XCTest
@testable import NxNativeCore

final class AppIconUpdaterTests: XCTestCase {
    private func makeTempDir(_ label: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-icon-tests-\(label)-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func makeMinimalNxNativeApp(
        in parent: URL,
        name: String = "TestGame.app",
        titleID: String = "010015100B514000",
        includeIconKey: Bool = false,
        sign: Bool = true
    ) throws -> URL {
        let fm = FileManager.default
        let appURL = parent.appendingPathComponent(name, isDirectory: true)
        let macOSDir = appURL.appendingPathComponent("Contents/MacOS", isDirectory: true)
        let resDir = appURL.appendingPathComponent("Contents/Resources", isDirectory: true)
        try fm.createDirectory(at: macOSDir, withIntermediateDirectories: true)
        try fm.createDirectory(at: resDir, withIntermediateDirectories: true)

        let exeURL = macOSDir.appendingPathComponent("nxnative")
        try "#!/bin/sh\nexit 0\n".write(to: exeURL, atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: exeURL.path)

        var plist: [String: Any] = [
            "CFBundleName": "TestGame",
            "CFBundleDisplayName": "TestGame",
            "CFBundleIdentifier": "org.nxnative.\(titleID.lowercased())",
            "CFBundleVersion": "1.0",
            "CFBundleShortVersionString": "1.0",
            "CFBundlePackageType": "APPL",
            "CFBundleExecutable": "nxnative",
            "CFBundleInfoDictionaryVersion": "6.0",
            "DMTitleID": titleID,
        ]
        if includeIconKey {
            plist["CFBundleIconFile"] = "AppIcon"
        }
        let plistData = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        try plistData.write(to: appURL.appendingPathComponent("Contents/Info.plist"), options: .atomic)

        if sign {
            XCTAssertEqual(run("/usr/bin/codesign", ["--force", "--sign", "-", appURL.path]), 0)
        }
        return appURL
    }

    /// Writes a PNG with `width x height` where left/right margins are red and the center square is blue.
    private func makeTestPNG(at url: URL, width: Int, height: Int, centerColor: (UInt8, UInt8, UInt8) = (0, 0, 255)) throws {
        let cs = CGColorSpace(name: CGColorSpace.sRGB)!
        guard let ctx = CGContext(
            data: nil,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            XCTFail("Could not create CGContext")
            return
        }
        ctx.setFillColor(red: 1, green: 0, blue: 0, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))

        let side = min(width, height)
        ctx.setFillColor(
            red: CGFloat(centerColor.0) / 255.0,
            green: CGFloat(centerColor.1) / 255.0,
            blue: CGFloat(centerColor.2) / 255.0,
            alpha: 1
        )
        ctx.fill(CGRect(x: (width - side) / 2, y: (height - side) / 2, width: side, height: side))

        guard let image = ctx.makeImage(),
              let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil) else {
            XCTFail("Could not create PNG")
            return
        }
        CGImageDestinationAddImage(dest, image, nil)
        XCTAssertTrue(CGImageDestinationFinalize(dest))
    }

    private func samplePixel(at url: URL, x: Int, y: Int) -> (r: UInt8, g: UInt8, b: UInt8)? {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
        var pixel = [UInt8](repeating: 0, count: 4)
        let cs = CGColorSpace(name: CGColorSpace.sRGB)!
        guard let ctx = CGContext(
            data: &pixel,
            width: 1,
            height: 1,
            bitsPerComponent: 8,
            bytesPerRow: 4,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return nil }
        ctx.draw(img, in: CGRect(x: -x, y: -(img.height - 1 - y), width: img.width, height: img.height))
        return (pixel[0], pixel[1], pixel[2])
    }

    @discardableResult
    private func run(_ exe: String, _ args: [String]) -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe)
        p.arguments = args
        p.standardOutput = Pipe()
        p.standardError = Pipe()
        try? p.run()
        p.waitUntilExit()
        return p.terminationStatus
    }

    func testReplaceIconAddsIconCropsNonSquareSignsAndPersistsPNG() throws {
        let tmp = try makeTempDir("replace")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let appURL = try makeMinimalNxNativeApp(in: tmp, includeIconKey: false, sign: true)
        XCTAssertNil(GameBundle.inspect(appURL: appURL)?.iconURL)

        // Simulate a stale Finder custom icon file that would otherwise override AppIcon.icns and break codesign.
        let finderIconURL = appURL.appendingPathComponent("Icon\r")
        try Data().write(to: finderIconURL)

        let wideImageURL = tmp.appendingPathComponent("cover.png")
        try makeTestPNG(at: wideImageURL, width: 400, height: 200, centerColor: (0, 64, 255))
        let persistedPNGURL = tmp.appendingPathComponent("AppSupport/010015100B514000/custom_icon.png")

        let result = try AppIconUpdater.replaceIcon(
            of: appURL,
            with: wideImageURL,
            persistPNGTo: persistedPNGURL,
            refreshLaunchServices: false
        )

        XCTAssertEqual(result.signingIdentity, "-")
        XCTAssertTrue(FileManager.default.fileExists(atPath: result.iconURL.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: finderIconURL.path))
        XCTAssertEqual(result.persistedPNGURL, persistedPNGURL.standardizedFileURL)

        // Verify Info.plist now names AppIcon and GameBundle discovers it with an mtime.
        let plistData = try Data(contentsOf: appURL.appendingPathComponent("Contents/Info.plist"))
        let plist = try XCTUnwrap(PropertyListSerialization.propertyList(from: plistData, format: nil) as? [String: Any])
        XCTAssertEqual(plist["CFBundleIconFile"] as? String, "AppIcon")

        let inspected = try XCTUnwrap(GameBundle.inspect(appURL: appURL))
        XCTAssertEqual(inspected.iconURL?.standardizedFileURL, result.iconURL.standardizedFileURL)
        XCTAssertNotNil(inspected.iconModificationDate)

        // Verify the signature is valid.
        XCTAssertEqual(run("/usr/bin/codesign", ["--verify", "--strict", appURL.path]), 0)

        // Verify the persisted square PNG is 1024x1024 and was center-cropped (corners are blue, not red margins).
        let pngSrc = try XCTUnwrap(CGImageSourceCreateWithURL(persistedPNGURL as CFURL, nil))
        let pngImg = try XCTUnwrap(CGImageSourceCreateImageAtIndex(pngSrc, 0, nil))
        XCTAssertEqual(pngImg.width, 1024)
        XCTAssertEqual(pngImg.height, 1024)
        let corner = try XCTUnwrap(samplePixel(at: persistedPNGURL, x: 10, y: 10))
        XCTAssertLessThan(corner.r, 20)
        XCTAssertGreaterThan(corner.b, 200)
    }

    func testReplaceIconPreservesNestedSignedDataBundle() throws {
        let tmp = try makeTempDir("nested")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let appURL = try makeMinimalNxNativeApp(in: tmp, includeIconKey: false, sign: false)
        let dataBundle = appURL.appendingPathComponent("Contents/PlugIns/GameData.bundle", isDirectory: true)
        let dataRes = dataBundle.appendingPathComponent("Contents/Resources", isDirectory: true)
        try FileManager.default.createDirectory(at: dataRes, withIntermediateDirectories: true)
        let dataPlist: [String: Any] = [
            "CFBundleIdentifier": "org.nxnative.010015100b514000.gamedata",
            "CFBundleName": "GameData",
            "CFBundlePackageType": "BNDL",
            "CFBundleInfoDictionaryVersion": "6.0",
        ]
        try PropertyListSerialization.data(fromPropertyList: dataPlist, format: .xml, options: 0)
            .write(to: dataBundle.appendingPathComponent("Contents/Info.plist"))
        let payload = dataRes.appendingPathComponent("romfs.img")
        try Data("fake-romfs".utf8).write(to: payload)

        XCTAssertEqual(run("/usr/bin/codesign", ["--force", "--sign", "-", dataBundle.path]), 0)
        XCTAssertEqual(run("/usr/bin/codesign", ["--force", "--sign", "-", appURL.path]), 0)

        let iconURL = tmp.appendingPathComponent("icon.png")
        try makeTestPNG(at: iconURL, width: 256, height: 256, centerColor: (20, 200, 80))

        _ = try AppIconUpdater.replaceIcon(of: appURL, with: iconURL, refreshLaunchServices: false)

        XCTAssertEqual(run("/usr/bin/codesign", ["--verify", "--deep", "--strict", appURL.path]), 0)
        XCTAssertEqual(try Data(contentsOf: payload), Data("fake-romfs".utf8))
    }

    func testReplaceIconRejectsNonNxNativeBundleAndBadImage() throws {
        let tmp = try makeTempDir("reject")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let foreignApp = tmp.appendingPathComponent("Other.app", isDirectory: true)
        try FileManager.default.createDirectory(
            at: foreignApp.appendingPathComponent("Contents", isDirectory: true),
            withIntermediateDirectories: true
        )
        let foreignPlist: [String: Any] = ["CFBundleIdentifier": "com.example.other", "CFBundleName": "Other"]
        try PropertyListSerialization.data(fromPropertyList: foreignPlist, format: .xml, options: 0)
            .write(to: foreignApp.appendingPathComponent("Contents/Info.plist"))

        let goodPNG = tmp.appendingPathComponent("good.png")
        try makeTestPNG(at: goodPNG, width: 128, height: 128)

        XCTAssertThrowsError(try AppIconUpdater.replaceIcon(of: foreignApp, with: goodPNG, refreshLaunchServices: false)) { err in
            guard case AppIconUpdater.Error.notNxNativeApp = err else {
                return XCTFail("Expected notNxNativeApp, got \(err)")
            }
        }

        let validApp = try makeMinimalNxNativeApp(in: tmp, includeIconKey: false, sign: true)
        let originalPlist = try Data(contentsOf: validApp.appendingPathComponent("Contents/Info.plist"))
        let badImage = tmp.appendingPathComponent("empty.png")
        try Data().write(to: badImage)

        XCTAssertThrowsError(try AppIconUpdater.replaceIcon(of: validApp, with: badImage, refreshLaunchServices: false)) { err in
            guard case AppIconUpdater.Error.unreadableImage = err else {
                return XCTFail("Expected unreadableImage, got \(err)")
            }
        }
        XCTAssertEqual(try Data(contentsOf: validApp.appendingPathComponent("Contents/Info.plist")), originalPlist)
        XCTAssertFalse(FileManager.default.fileExists(atPath: validApp.appendingPathComponent("Contents/Resources/AppIcon.icns").path))
    }

    func testReplaceIconRollsBackBundleWhenCodesignFails() throws {
        let tmp = try makeTempDir("rollback")
        defer { try? FileManager.default.removeItem(at: tmp) }

        // Case 1: app without an existing icon.
        let appWithoutIcon = try makeMinimalNxNativeApp(in: tmp, name: "NoIcon.app", includeIconKey: false, sign: true)
        let origPlist1 = try Data(contentsOf: appWithoutIcon.appendingPathComponent("Contents/Info.plist"))
        let newImage = tmp.appendingPathComponent("new.png")
        try makeTestPNG(at: newImage, width: 256, height: 256)
        let persistedPNG = tmp.appendingPathComponent("AppSupport/custom_icon.png")

        XCTAssertThrowsError(try AppIconUpdater.replaceIcon(
            of: appWithoutIcon,
            with: newImage,
            persistPNGTo: persistedPNG,
            signIdentity: "-",
            codesignExecutable: "/usr/bin/false",
            refreshLaunchServices: false
        )) { err in
            guard case AppIconUpdater.Error.codesignFailed = err else {
                return XCTFail("Expected codesignFailed, got \(err)")
            }
        }

        XCTAssertEqual(try Data(contentsOf: appWithoutIcon.appendingPathComponent("Contents/Info.plist")), origPlist1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: appWithoutIcon.appendingPathComponent("Contents/Resources/AppIcon.icns").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: persistedPNG.path))
        XCTAssertEqual(run("/usr/bin/codesign", ["--verify", "--strict", appWithoutIcon.path]), 0)

        // Case 2: app with an existing icon preserves exact prior bytes and signature.
        let appWithIcon = try makeMinimalNxNativeApp(in: tmp, name: "WithIcon.app", includeIconKey: false, sign: true)
        let oldImage = tmp.appendingPathComponent("old.png")
        try makeTestPNG(at: oldImage, width: 256, height: 256, centerColor: (200, 100, 0))
        _ = try AppIconUpdater.replaceIcon(of: appWithIcon, with: oldImage, refreshLaunchServices: false)
        let oldIcnsData = try Data(contentsOf: appWithIcon.appendingPathComponent("Contents/Resources/AppIcon.icns"))

        XCTAssertThrowsError(try AppIconUpdater.replaceIcon(
            of: appWithIcon,
            with: newImage,
            signIdentity: "-",
            codesignExecutable: "/usr/bin/false",
            refreshLaunchServices: false
        ))
        XCTAssertEqual(try Data(contentsOf: appWithIcon.appendingPathComponent("Contents/Resources/AppIcon.icns")), oldIcnsData)
        XCTAssertEqual(run("/usr/bin/codesign", ["--verify", "--strict", appWithIcon.path]), 0)
    }

    func testParseSigningIdentity() {
        let adhoc = """
        Executable=/tmp/Game.app/Contents/MacOS/nxnative
        Identifier=org.nxnative.010015100b514000
        Signature=adhoc
        """
        XCTAssertEqual(AppIconUpdater.parseSigningIdentity(from: adhoc), "-")

        let cert = """
        Executable=/tmp/Game.app/Contents/MacOS/nxnative
        Authority=Apple Development: Jane Doe (ABCDE12345)
        Authority=Apple Worldwide Developer Relations Certification Authority
        Authority=Apple Root CA
        """
        XCTAssertEqual(AppIconUpdater.parseSigningIdentity(from: cert), "Apple Development: Jane Doe (ABCDE12345)")

        XCTAssertEqual(AppIconUpdater.parseSigningIdentity(from: "code object is not signed at all"), "-")
    }

    func testBuildHistoryUpdateSavedIconPathAndMissingManagedIconFallback() throws {
        let tmp = try makeTempDir("history")
        defer { try? FileManager.default.removeItem(at: tmp) }
        let suite = "nxnative.icon.history.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let history = BuildHistory(defaults: defaults, appSupportRoot: tmp)
        let tid = "010015100B514000"
        let buildFolder = tmp.appendingPathComponent("010015100B514000_build", isDirectory: true)
        try FileManager.default.createDirectory(at: buildFolder, withIntermediateDirectories: true)

        // Updating iconPath when no saved build exists is a no-op.
        let managedIcon = tmp.appendingPathComponent("\(tid)/custom_icon.png")
        history.updateSavedIconPath(managedIcon.path, titleID: tid)
        XCTAssertNil(history.load(titleID: tid))

        // Record a Mac build with a cleanable build folder, then update its icon path.
        var config = BuildJobConfig()
        config.inputPath = "/games/Wonder"
        config.platform = .macApp
        history.recordCompletedBuild(config, buildFolder: buildFolder.path, titleID: tid)
        history.updateSavedIconPath(managedIcon.path, titleID: tid)

        let loaded = try XCTUnwrap(history.load(titleID: tid))
        XCTAssertEqual(loaded.iconPath, managedIcon.path)
        XCTAssertEqual(loaded.inputPath, "/games/Wonder")
        XCTAssertEqual(history.cleanableBuildFolder(titleID: tid)?.standardizedFileURL, buildFolder.standardizedFileURL)

        // When managed custom_icon.png is missing on disk, rebuildConfig drops it instead of failing --icon.
        let appURL = tmp.appendingPathComponent("Wonder.app", isDirectory: true)
        let missingDerived = BuildHistory.rebuildConfig(from: loaded, appURL: appURL, managedCustomIconURL: managedIcon)
        XCTAssertEqual(missingDerived.iconPath, "")

        // When managed custom_icon.png exists on disk, rebuildConfig preserves it.
        try FileManager.default.createDirectory(at: managedIcon.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("png".utf8).write(to: managedIcon)
        let presentDerived = BuildHistory.rebuildConfig(from: loaded, appURL: appURL, managedCustomIconURL: managedIcon)
        XCTAssertEqual(presentDerived.iconPath, managedIcon.path)
    }
}
