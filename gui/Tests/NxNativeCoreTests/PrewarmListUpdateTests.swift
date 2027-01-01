import CoreFoundation
import Foundation
import XCTest
@testable import NxNativeCore

final class PrewarmListUpdateTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("nxgui-prewarm-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    /// A Mac app whose launcher is a script that prints `answer` and records its arguments.
    private func makeApp(
        name: String = "Game.app",
        bundleID: String = "org.nxnative.test",
        commands: [String]?,
        uploadURL: String? = "https://script.google.com/macros/s/x/exec",
        dmFiles: [String] = ["c1_full.tsv", "shader_map.tsv"],
        mslEntries: [String] = [],
        usePlugInMSL: Bool = false,
        answer: String = #"{"result":"updated"}"#
    ) throws -> GameBundle {
        let app = root.appendingPathComponent(name)
        let macos = app.appendingPathComponent("Contents/MacOS")
        let dm = app.appendingPathComponent("Contents/Resources/dm")
        let msl = app.appendingPathComponent(usePlugInMSL ? "Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl" : "Contents/Resources/msl")
        try FileManager.default.createDirectory(at: macos, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: dm, withIntermediateDirectories: true)
        if !mslEntries.isEmpty {
            try FileManager.default.createDirectory(at: msl, withIntermediateDirectories: true)
            for entry in mslEntries {
                try Data().write(to: msl.appendingPathComponent(entry))
            }
        }
        for file in dmFiles {
            try Data().write(to: dm.appendingPathComponent(file))
        }
        var plist: [String: Any] = ["DMTitleID": "040074A01BF12000", "CFBundleExecutable": "nxnative",
                                    "CFBundleIdentifier": bundleID]
        if let uploadURL { plist["DMPrewarmUploadURL"] = uploadURL }
        if let commands { plist["DMLauncherCommands"] = commands }
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: app.appendingPathComponent("Contents/Info.plist"))
        let launcher = macos.appendingPathComponent("nxnative")
        try "#!/bin/sh\necho \"$@\" > \"\(root.path)/args\"\necho '\(answer)'\n".write(to: launcher, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: launcher.path)
        return try XCTUnwrap(GameBundle.inspect(appURL: app))
    }

    func testTheLaunchersAnswers() {
        XCTAssertEqual(PrewarmListUpdate.parse(#"{"pipelines":30452,"result":"updated"}"#), .updated(pipelines: 30452))
        XCTAssertEqual(PrewarmListUpdate.parse("noise\n" + #"{"pipelines":7,"result":"up_to_date"}"# + "\n"), .upToDate(pipelines: 7))
        XCTAssertEqual(PrewarmListUpdate.parse(#"{"result":"not_found"}"#), .notFound)
        XCTAssertEqual(PrewarmListUpdate.parse(#"{"result":"unavailable"}"#), .unavailable)
        XCTAssertEqual(PrewarmListUpdate.parse(#"{"message":"offline","result":"failed"}"#), .failed("offline"))
        if case .failed = PrewarmListUpdate.parse("") {} else { XCTFail("no answer is a failure") }
    }

    func testAnAppThatListsTheCommandRunsIt() throws {
        let game = try makeApp(commands: ["update-prewarm"], answer: #"{"pipelines":5,"result":"updated"}"#)
        XCTAssertTrue(game.canUpdatePrewarm)
        XCTAssertTrue(game.supportsPrewarmManifest)
        XCTAssertTrue(game.supportsPrewarmUpload)
        XCTAssertNotNil(game.prewarmUploadURL)
        XCTAssertEqual(PrewarmListUpdate.run(game), .updated(pipelines: 5))
        XCTAssertEqual(try String(contentsOf: root.appendingPathComponent("args"), encoding: .utf8), "--update-prewarm\n")
    }

    func testAnOlderAppIsNeverStarted() throws {
        // its launcher ignores the argument and would start the game
        let game = try makeApp(commands: nil, answer: #"{"result":"updated"}"#)
        XCTAssertFalse(game.canUpdatePrewarm)
        XCTAssertTrue(game.supportsPrewarmManifest)
        if case .failed = PrewarmListUpdate.run(game) {} else { XCTFail("an app without DMLauncherCommands must not be run") }
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.appendingPathComponent("args").path))
    }

    func testPrewarmEligibilityExcludesNonNVNAndMultiProgramApps() throws {
        let nvnChainOnly = try makeApp(name: "NVNChain.app", commands: ["update-prewarm"], uploadURL: nil, dmFiles: [], mslEntries: ["b-0123456789ab.img"])
        XCTAssertTrue(nvnChainOnly.supportsPrewarmManifest)
        XCTAssertFalse(nvnChainOnly.supportsPrewarmUpload)

        let nvnPlugInBundle = try makeApp(name: "NVNPlugIn.app", commands: ["update-prewarm"], uploadURL: nil, dmFiles: [], mslEntries: ["b-0123456789ab.img"], usePlugInMSL: true)
        XCTAssertTrue(nvnPlugInBundle.supportsPrewarmManifest)
        XCTAssertFalse(nvnPlugInBundle.supportsPrewarmUpload)

        let vulkan = try makeApp(name: "Vulkan.app", commands: ["update-prewarm"], uploadURL: nil, dmFiles: [], mslEntries: ["vk"])
        XCTAssertFalse(vulkan.supportsPrewarmManifest)
        XCTAssertFalse(vulkan.supportsPrewarmUpload)

        let multiProgram = try makeApp(name: "Multi.app", commands: ["update-prewarm"], dmFiles: ["c1_full.tsv", "shader_map.tsv", "programs.tsv"])
        XCTAssertFalse(multiProgram.supportsPrewarmManifest)
        XCTAssertFalse(multiProgram.supportsPrewarmUpload)
    }

    func testPrewarmUploadPreferenceAndInstalledSummary() throws {
        let domain = "org.nxnative.test.prewarm.\(UUID().uuidString)"
        let cfDomain = domain as CFString
        defer {
            CFPreferencesSetAppValue("prewarm.upload" as CFString, nil, cfDomain)
            CFPreferencesSetAppValue("prewarm.manifest.rows" as CFString, nil, cfDomain)
            CFPreferencesAppSynchronize(cfDomain)
        }
        let game = try makeApp(name: "Prefs.app", bundleID: domain, commands: ["update-prewarm"])
        XCTAssertTrue(game.preferences.prewarmUpload)
        game.preferences.prewarmUpload = false
        XCTAssertFalse(game.preferences.prewarmUpload)
        game.preferences.prewarmUpload = true
        XCTAssertTrue(game.preferences.prewarmUpload)

        let saveDir = root.appendingPathComponent("support/save")
        try FileManager.default.createDirectory(at: saveDir, withIntermediateDirectories: true)
        let overrides = ["DM_SAVE": saveDir.path]
        XCTAssertNil(PrewarmListUpdate.installedSummary(for: game, envOverrides: overrides))

        let manifest = saveDir.deletingLastPathComponent().appendingPathComponent("pso_manifest.tsv.gz")
        try Data([0x1f, 0x8b]).write(to: manifest)
        XCTAssertEqual(PrewarmListUpdate.installedSummary(for: game, envOverrides: overrides), "Downloaded prewarm list active.")

        CFPreferencesSetAppValue("prewarm.manifest.rows" as CFString, 30452 as CFNumber, cfDomain)
        CFPreferencesAppSynchronize(cfDomain)
        XCTAssertEqual(PrewarmListUpdate.installedSummary(for: game, envOverrides: overrides),
                       "Downloaded list active (\(30452.formatted()) pipelines).")
    }

    func testManifestURLAnchorsRelativeSaveToApplicationSupport() throws {
        let domain = "org.nxnative.test.prewarm.rel.\(UUID().uuidString)"
        let game = try makeApp(name: "RelSave.app", bundleID: domain, commands: ["update-prewarm"])
        let sup = game.applicationSupportURL.standardizedFileURL

        // Default (no override) resolves to Application Support/pso_manifest.tsv.gz
        XCTAssertEqual(
            PrewarmListUpdate.manifestURL(for: game, envOverrides: [:], environment: [:]),
            sup.appendingPathComponent("pso_manifest.tsv.gz")
        )
        // Relative DM_SAVE in envOverrides anchors to game.applicationSupportURL (not current working directory)
        XCTAssertEqual(
            PrewarmListUpdate.manifestURL(for: game, envOverrides: ["DM_SAVE": "slot"], environment: [:]),
            sup.appendingPathComponent("pso_manifest.tsv.gz")
        )
        XCTAssertEqual(
            PrewarmListUpdate.manifestURL(for: game, envOverrides: ["DM_SAVE": "nested/slot"], environment: [:]),
            sup.appendingPathComponent("nested/pso_manifest.tsv.gz")
        )
        // Launch environment DM_SAVE takes precedence over envOverrides
        XCTAssertEqual(
            PrewarmListUpdate.manifestURL(for: game, envOverrides: ["DM_SAVE": "other/slot"], environment: ["DM_SAVE": "nested/slot"]),
            sup.appendingPathComponent("nested/pso_manifest.tsv.gz")
        )
        // Absolute DM_SAVE resolves beside that absolute path
        let absSave = root.appendingPathComponent("custom/save")
        XCTAssertEqual(
            PrewarmListUpdate.manifestURL(for: game, envOverrides: ["DM_SAVE": absSave.path], environment: [:]),
            root.appendingPathComponent("custom/pso_manifest.tsv.gz").standardizedFileURL
        )
    }
}
