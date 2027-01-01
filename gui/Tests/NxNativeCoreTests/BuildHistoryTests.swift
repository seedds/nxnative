import Foundation
import XCTest
@testable import NxNativeCore

final class BuildHistoryTests: XCTestCase {
    private var defaults: UserDefaults!
    private var suite: String!

    override func setUp() {
        suite = "nxnative.tests.history.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suite)
    }

    func testDefaultFoldersFillOnlyWhatTheBuildLeavesEmpty() {
        var config = BuildJobConfig()
        config.inputPath = "/Volumes/One/Game.nup"
        let filled = config.applyingDefaultFolders(appsFolder: "/Volumes/Two/Apps", buildsFolder: "/Volumes/Two/OoT/Games")
        XCTAssertEqual(filled.outputPath, "/Volumes/Two/Apps/")   // a folder to the script: the app keeps its own name
        XCTAssertEqual(filled.buildRoot, "/Volumes/Two/OoT/Games")
        let args = filled.buildArguments(scriptPath: "s.py")
        XCTAssertTrue(args.joined(separator: " ").contains("--out /Volumes/Two/Apps/"))
        XCTAssertTrue(args.joined(separator: " ").contains("--build-root /Volumes/Two/OoT/Games"))

        config.outputPath = "/tmp/Mine.app"
        config.workDir = "/tmp/work"
        let kept = config.applyingDefaultFolders(appsFolder: "/Volumes/Two/Apps", buildsFolder: "/Volumes/Two/OoT/Games")
        XCTAssertEqual(kept.outputPath, "/tmp/Mine.app")
        XCTAssertEqual(kept.buildRoot, "")
        XCTAssertFalse(kept.buildArguments(scriptPath: "s.py").contains("--build-root"))

        let none = BuildJobConfig().applyingDefaultFolders(appsFolder: "", buildsFolder: "  ")
        XCTAssertEqual(none, BuildJobConfig())
    }

    func testSavedSettingsRebuildTheAppInPlace() {
        let history = BuildHistory(defaults: defaults)
        var config = BuildJobConfig()
        config.inputPath = "/Volumes/One/Game.nup"
        config.language = "fr"
        history.save(config, titleID: "0400f2c0115b6001")

        XCTAssertEqual(history.load(titleID: "0400F2C0115B6001"), config)
        let app = URL(fileURLWithPath: "/Volumes/Two/Moved/Game.app")
        let rebuild = history.rebuildConfig(titleID: "0400F2C0115B6001", appURL: app)
        XCTAssertEqual(rebuild?.outputPath, app.path)
        XCTAssertEqual(rebuild?.platform, .macApp)
        XCTAssertEqual(rebuild?.inputPath, config.inputPath)
        XCTAssertEqual(rebuild?.language, "fr")
        XCTAssertNil(history.rebuildConfig(titleID: "0100000000000000", appURL: app))
    }

    func testOnlyABuildFolderTheScriptNamedIsCleaned() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-clean-\(UUID().uuidString)")
        defer { try? fm.removeItem(at: root) }
        let build = root.appendingPathComponent("Game/040074A01BF12000_build")
        try fm.createDirectory(at: build.appendingPathComponent("extract/v0"), withIntermediateDirectories: true)
        try Data(count: 4096).write(to: build.appendingPathComponent("extract/v0/RomFS.img"))
        let handNamed = root.appendingPathComponent("MyBuilds")
        try fm.createDirectory(at: handNamed, withIntermediateDirectories: true)

        let history = BuildHistory(defaults: defaults)
        XCTAssertNil(history.cleanableBuildFolder(titleID: "040074A01BF12000"))   // never built from the GUI
        history.saveBuildFolder(build.path, titleID: "040074a01bf12000")
        XCTAssertEqual(history.cleanableBuildFolder(titleID: "040074A01BF12000")?.path, build.path)
        history.clearBuildFolder(titleID: "040074a01bf12000")
        XCTAssertNil(history.cleanableBuildFolder(titleID: "040074A01BF12000"))
        history.saveBuildFolder(build.path, titleID: "040074a01bf12000")
        history.saveBuildFolder(handNamed.path, titleID: "0100000000000000")
        XCTAssertNil(history.cleanableBuildFolder(titleID: "0100000000000000"))   // a Work Dir named by hand: never deleted from here

        XCTAssertThrowsError(try BuildFolderCleaner.delete(handNamed))
        XCTAssertTrue(fm.fileExists(atPath: handNamed.path))
        try BuildFolderCleaner.delete(build)
        XCTAssertFalse(fm.fileExists(atPath: build.path))
        XCTAssertTrue(fm.fileExists(atPath: build.deletingLastPathComponent().path))   // only the build folder goes
        XCTAssertNil(history.cleanableBuildFolder(titleID: "040074A01BF12000"))   // gone: nothing to clean until the next build
    }

    func testBuildFolderNames() {
        XCTAssertTrue(BuildFolderCleaner.isBuildFolderName("0400F2C0115B6001_build"))
        XCTAssertTrue(BuildFolderCleaner.isBuildFolderName("0400f2c0115b6001_build"))
        XCTAssertFalse(BuildFolderCleaner.isBuildFolderName("0400F2C0115B6001-work"))
        XCTAssertFalse(BuildFolderCleaner.isBuildFolderName("Games"))
        XCTAssertFalse(BuildFolderCleaner.isBuildFolderName("x0400F2C0115B6001_build"))
    }

    func testCleanAfterBuildIsNotAScriptOption() {
        var config = BuildJobConfig()
        config.inputPath = "/x/Game.nup"
        config.cleanAfterBuild = true
        XCTAssertFalse(config.buildArguments(scriptPath: "s.py").contains { $0.contains("clean") })
    }

    func testAConfigSavedBeforeAFieldExistedStillLoads() throws {
        let data = try JSONSerialization.data(withJSONObject: ["inputPath": "/x/Game.nup", "platform": "mac-app"])
        defaults.set(data, forKey: BuildHistory.keyPrefix + "0100000000000000")
        let loaded = BuildHistory(defaults: defaults).load(titleID: "0100000000000000")
        XCTAssertEqual(loaded?.inputPath, "/x/Game.nup")
        XCTAssertEqual(loaded?.buildRoot, "")
        XCTAssertEqual(loaded?.prebakePipelines, BuildJobConfig().prebakePipelines)
    }

    func testSharedLastBuildFileIsReadAcrossDomainsAndPreservesBuildFolder() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-shared-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let appSupport = root.appendingPathComponent("AppSupport", isDirectory: true)
        let buildDir = root.appendingPathComponent("01002CD00A51C000_build", isDirectory: true)
        try fm.createDirectory(at: buildDir, withIntermediateDirectories: true)

        // Simulate scripts/build_ipa_from_nsp.py writing last_build.json outside UserDefaults
        let tid = "01002CD00A51C000"
        let jsonDir = appSupport.appendingPathComponent(tid, isDirectory: true)
        try fm.createDirectory(at: jsonDir, withIntermediateDirectories: true)
        let cliPayload: [String: Any] = [
            "inputPath": "/Volumes/Games/Baba",
            "keysPath": "/Users/test/.switch/prod.keys",
            "platform": "mac-app",
            "language": "ja",
            "buildFolder": buildDir.path
        ]
        let cliData = try JSONSerialization.data(withJSONObject: cliPayload)
        try cliData.write(to: jsonDir.appendingPathComponent(BuildHistory.fileName))

        let history = BuildHistory(defaults: defaults, appSupportRoot: appSupport)
        let loaded = history.load(titleID: tid.lowercased())
        XCTAssertEqual(loaded?.inputPath, "/Volumes/Games/Baba")
        XCTAssertEqual(loaded?.keysPath, "/Users/test/.switch/prod.keys")
        XCTAssertEqual(loaded?.language, "ja")
        XCTAssertEqual(history.cleanableBuildFolder(titleID: tid)?.path, buildDir.path)

        // Saving from the GUI updates last_build.json and preserves buildFolder, visible to another defaults domain
        var updated = BuildJobConfig()
        updated.inputPath = "/Volumes/Games/BabaNew"
        updated.seenShadersOnly = true
        history.save(updated, titleID: tid)

        let otherSuite = "nxnative.tests.history.other.\(UUID().uuidString)"
        let otherDefaults = UserDefaults(suiteName: otherSuite)!
        defer { otherDefaults.removePersistentDomain(forName: otherSuite) }
        let otherHistory = BuildHistory(defaults: otherDefaults, appSupportRoot: appSupport)
        XCTAssertEqual(otherHistory.load(titleID: tid)?.inputPath, "/Volumes/Games/BabaNew")
        XCTAssertEqual(otherHistory.load(titleID: tid)?.seenShadersOnly, true)
        XCTAssertEqual(otherHistory.cleanableBuildFolder(titleID: tid)?.path, buildDir.path)

        // Clearing build folder removes it from last_build.json too
        history.clearBuildFolder(titleID: tid)
        XCTAssertNil(otherHistory.cleanableBuildFolder(titleID: tid))
    }

    func testRebuildConfigFillsFallbackKeysOnlyWhenNeeded() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-keys-fallback-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let nspFolder = root.appendingPathComponent("Baba", isDirectory: true)
        try fm.createDirectory(at: nspFolder, withIntermediateDirectories: true)
        try Data().write(to: nspFolder.appendingPathComponent("base.nsp"))

        let history = BuildHistory(defaults: defaults)
        var sw1 = BuildJobConfig()
        sw1.inputPath = nspFolder.path
        history.save(sw1, titleID: "01002CD00A51C000")

        let app = root.appendingPathComponent("Baba Is You.app")
        let rebuilt = history.rebuildConfig(titleID: "01002CD00A51C000", appURL: app, fallbackKeysPath: "/tmp/prod.keys")
        XCTAssertEqual(rebuilt?.keysPath, "/tmp/prod.keys")

        var sw2 = BuildJobConfig()
        sw2.inputPath = "/Volumes/Games/Game.nup"
        history.save(sw2, titleID: "040074A01BF12000")
        let rebuiltSW2 = history.rebuildConfig(titleID: "040074A01BF12000", appURL: app, fallbackKeysPath: "/tmp/prod.keys")
        XCTAssertEqual(rebuiltSW2?.keysPath, "")
    }

    func testRebuildBatchReportNoticeAndMessages() {
        let allGood = RebuildBatchReport(outdatedOnly: true, queued: ["Baba Is You", "Mario Wonder"])
        XCTAssertFalse(allGood.needsUserNotice)

        let partial = RebuildBatchReport(
            outdatedOnly: false,
            queued: ["Mario Wonder"],
            skippedNoSettings: ["Baba Is You"],
            skippedMissingInput: ["Zelda"],
            skippedRunning: ["Hades"]
        )
        XCTAssertTrue(partial.needsUserNotice)
        XCTAssertEqual(partial.alertTitle, "Queued 1 Rebuild")
        XCTAssertTrue(partial.alertMessage.contains("Baba Is You"))
        XCTAssertTrue(partial.alertMessage.contains("Zelda"))
        XCTAssertTrue(partial.alertMessage.contains("Hades"))

        let upToDate = RebuildBatchReport(outdatedOnly: true)
        XCTAssertTrue(upToDate.needsUserNotice)
        XCTAssertEqual(upToDate.alertTitle, "Nothing to Rebuild")
    }

    func testBuildFolderCleanerProtectsCLISavesXcodeSeparateRomFSAndOutputs() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-protect-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let tid = "01002CD00A51C000"
        let build = root.appendingPathComponent("\(tid)_build", isDirectory: true)
        try fm.createDirectory(at: build, withIntermediateDirectories: true)

        // Ordinary standalone Mac build: cleanable
        var normal = BuildJobConfig()
        normal.inputPath = root.appendingPathComponent("Game").path
        normal.platform = .macApp
        XCTAssertTrue(BuildFolderCleaner.isCleanable(build, savedConfig: normal))

        // Saved-mode protections (for older records whose producer still emitted buildFolder)
        var xcodeCfg = normal
        xcodeCfg.platform = .ios
        xcodeCfg.prepareXcode = true
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: xcodeCfg))
        XCTAssertThrowsError(try BuildFolderCleaner.delete(build, savedConfig: xcodeCfg))
        XCTAssertTrue(fm.fileExists(atPath: build.path))

        var separateCfg = normal
        separateCfg.platform = .ios
        separateCfg.romfsMode = .separate
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: separateCfg))
        XCTAssertThrowsError(try BuildFolderCleaner.delete(build, savedConfig: separateCfg))
        XCTAssertTrue(fm.fileExists(atPath: build.path))

        var inputInside = normal
        inputInside.inputPath = build.path
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: inputInside))

        var outputInside = normal
        outputInside.outputPath = build.appendingPathComponent("Game.app").path
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: outputInside))

        var explicitWork = normal
        explicitWork.workDir = build.path
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: explicitWork))

        // Live workspace protections: xcode/DmIOS.xcodeproj and run/save
        let xcodeProj = build.appendingPathComponent("xcode/DmIOS.xcodeproj", isDirectory: true)
        try fm.createDirectory(at: xcodeProj, withIntermediateDirectories: true)
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: normal))
        XCTAssertThrowsError(try BuildFolderCleaner.delete(build, savedConfig: normal))
        XCTAssertTrue(fm.fileExists(atPath: xcodeProj.path))
        try fm.removeItem(at: build.appendingPathComponent("xcode"))

        let cliSave = build.appendingPathComponent("run/save", isDirectory: true)
        try fm.createDirectory(at: cliSave, withIntermediateDirectories: true)
        try Data("save".utf8).write(to: cliSave.appendingPathComponent("slot1.bin"))
        XCTAssertFalse(BuildFolderCleaner.isCleanable(build, savedConfig: normal))
        XCTAssertThrowsError(try BuildFolderCleaner.delete(build, savedConfig: normal))
        XCTAssertTrue(fm.fileExists(atPath: cliSave.appendingPathComponent("slot1.bin").path))
        try fm.removeItem(at: build.appendingPathComponent("run"))

        // Once protected entries are absent and config is standalone, deletion succeeds
        try BuildFolderCleaner.delete(build, savedConfig: normal)
        XCTAssertFalse(fm.fileExists(atPath: build.path))
    }

    func testSharedRecordWithoutBuildFolderOverridesLegacyDefaultsAndDoesNotResurrectOnSave() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-a2-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let appSupport = root.appendingPathComponent("AppSupport", isDirectory: true)
        let tid = "01002CD00A51C000"
        let buildDir = root.appendingPathComponent("\(tid)_build", isDirectory: true)
        try fm.createDirectory(at: buildDir, withIntermediateDirectories: true)

        let history = BuildHistory(defaults: defaults, appSupportRoot: appSupport)

        // 1. Legacy UserDefaults-only installation (no last_build.json yet) still loads its cleanable folder.
        var legacyCfg = BuildJobConfig()
        legacyCfg.inputPath = root.appendingPathComponent("NSPs").path
        let legacyData = try JSONEncoder().encode(legacyCfg)
        defaults.set(legacyData, forKey: BuildHistory.keyPrefix + tid)
        defaults.set(buildDir.path, forKey: BuildHistory.folderPrefix + tid)
        XCTAssertEqual(history.cleanableBuildFolder(titleID: tid)?.path, buildDir.path)

        // 2. CLI writes last_build.json using buildDir as input, intentionally omitting buildFolder.
        let jsonDir = appSupport.appendingPathComponent(tid, isDirectory: true)
        try fm.createDirectory(at: jsonDir, withIntermediateDirectories: true)
        let cliPayload: [String: Any] = [
            "inputPath": buildDir.path,
            "platform": "mac-app"
        ]
        try JSONSerialization.data(withJSONObject: cliPayload)
            .write(to: jsonDir.appendingPathComponent(BuildHistory.fileName))

        // Lookup must honor the current shared record (no cleanable folder), ignoring stale UserDefaults.
        XCTAssertNil(history.cleanableBuildFolder(titleID: tid))

        // 3. Even if the shared record uses a separate input path, omitting buildFolder still means not cleanable,
        // and a subsequent GUI save must NOT copy the stale UserDefaults buildFolder back into last_build.json.
        let cliNoClean: [String: Any] = [
            "inputPath": root.appendingPathComponent("OtherNSPs").path,
            "platform": "mac-app"
        ]
        try JSONSerialization.data(withJSONObject: cliNoClean)
            .write(to: jsonDir.appendingPathComponent(BuildHistory.fileName))
        XCTAssertNil(history.cleanableBuildFolder(titleID: tid))

        var guiUpdated = BuildJobConfig()
        guiUpdated.inputPath = root.appendingPathComponent("OtherNSPs").path
        guiUpdated.seenShadersOnly = true
        history.save(guiUpdated, titleID: tid)
        XCTAssertNil(history.cleanableBuildFolder(titleID: tid))

        let savedRaw = try Data(contentsOf: jsonDir.appendingPathComponent(BuildHistory.fileName))
        let savedDict = try XCTUnwrap(JSONSerialization.jsonObject(with: savedRaw) as? [String: Any])
        XCTAssertNil(savedDict["buildFolder"])
    }

    func testProgramZeroRoundTripsAndMacSettingsSurviveIOSBuilds() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-ios-sep-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let appSupport = root.appendingPathComponent("AppSupport", isDirectory: true)
        let tid = "0100F00000010000"
        let buildDir = root.appendingPathComponent("\(tid)_build", isDirectory: true)
        try fm.createDirectory(at: buildDir, withIntermediateDirectories: true)

        let history = BuildHistory(defaults: defaults, appSupportRoot: appSupport)

        // 1. Mac build with explicit program 0 and cleanAfterBuild=false
        var macCfg = BuildJobConfig()
        macCfg.inputPath = root.appendingPathComponent("Edition.nup").path
        macCfg.platform = .macApp
        macCfg.language = "en-US"
        macCfg.program = 0
        macCfg.cleanAfterBuild = false
        history.recordCompletedBuild(macCfg, buildFolder: buildDir.path, titleID: tid)

        let loadedMac = try XCTUnwrap(history.load(titleID: tid))
        XCTAssertEqual(loadedMac.program, 0)
        XCTAssertEqual(loadedMac.language, "en-US")
        XCTAssertFalse(loadedMac.cleanAfterBuild)
        let rebuildCfg = BuildHistory.rebuildConfig(from: loadedMac, appURL: root.appendingPathComponent("Game.app"))
        XCTAssertEqual(rebuildCfg.program, 0)
        XCTAssertEqual(history.cleanableBuildTarget(titleID: tid)?.folder.path, buildDir.path)

        // 2. Subsequent iOS build (different language, cleanAfterBuild=true, bundled RomFS) leaves Mac recipe intact
        //    while pairing cleanup eligibility with the iOS config.
        var iosBundled = BuildJobConfig()
        iosBundled.inputPath = root.appendingPathComponent("Edition.nup").path
        iosBundled.platform = .ios
        iosBundled.language = "fr"
        iosBundled.cleanAfterBuild = true
        iosBundled.romfsMode = .bundle
        history.recordCompletedBuild(iosBundled, buildFolder: buildDir.path, titleID: tid)

        let macAfterIOS = try XCTUnwrap(history.load(titleID: tid))
        XCTAssertEqual(macAfterIOS.language, "en-US")
        XCTAssertEqual(macAfterIOS.program, 0)
        XCTAssertFalse(macAfterIOS.cleanAfterBuild)
        let targetAfterIOS = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        XCTAssertEqual(targetAfterIOS.folder.path, buildDir.path)
        XCTAssertEqual(targetAfterIOS.config?.platform, .ios)
        XCTAssertEqual(targetAfterIOS.config?.language, "fr")

        // 3. iOS separate-RomFS build (omitting buildFolder, or even if buildFolder were supplied) protects cleanup
        //    and STILL keeps the Mac recipe untouched.
        var iosSeparate = iosBundled
        iosSeparate.romfsMode = .separate
        history.recordCompletedBuild(iosSeparate, buildFolder: buildDir.path, titleID: tid)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
        XCTAssertEqual(history.load(titleID: tid)?.language, "en-US")

        history.recordCompletedBuild(iosSeparate, buildFolder: nil, titleID: tid)
        XCTAssertNil(history.cleanableBuildFolder(titleID: tid))
        XCTAssertEqual(history.load(titleID: tid)?.program, 0)

        // 4. iOS-only title and legacy top-level iOS records have no Mac rebuild recipe.
        let iosOnlyTID = "0400F00000010001"
        let iosOnlyBuild = root.appendingPathComponent("\(iosOnlyTID)_build", isDirectory: true)
        try fm.createDirectory(at: iosOnlyBuild, withIntermediateDirectories: true)
        history.recordCompletedBuild(iosBundled, buildFolder: iosOnlyBuild.path, titleID: iosOnlyTID)
        XCTAssertNil(history.load(titleID: iosOnlyTID))
        XCTAssertEqual(history.cleanableBuildFolder(titleID: iosOnlyTID)?.path, iosOnlyBuild.path)

        let legacyIOSTID = "0400F00000010002"
        let legacyBuild = root.appendingPathComponent("\(legacyIOSTID)_build", isDirectory: true)
        try fm.createDirectory(at: legacyBuild, withIntermediateDirectories: true)
        let legacyDir = appSupport.appendingPathComponent(legacyIOSTID, isDirectory: true)
        try fm.createDirectory(at: legacyDir, withIntermediateDirectories: true)
        let legacyIOSPayload: [String: Any] = [
            "inputPath": root.appendingPathComponent("Game.nup").path,
            "platform": "ios",
            "prepareXcode": true,
            "buildFolder": legacyBuild.path
        ]
        try JSONSerialization.data(withJSONObject: legacyIOSPayload)
            .write(to: legacyDir.appendingPathComponent(BuildHistory.fileName))
        XCTAssertNil(history.load(titleID: legacyIOSTID))
        XCTAssertNil(history.cleanableBuildFolder(titleID: legacyIOSTID))
    }

    func testConfirmedCleanupCancelsWhenTargetChangesIsReplacedOrBecomesIneligible() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-confirm-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let appSupport = root.appendingPathComponent("AppSupport", isDirectory: true)
        let tid = "01002CD00A51C000"
        let folderA = root.appendingPathComponent("LocA/\(tid)_build", isDirectory: true)
        let folderB = root.appendingPathComponent("LocB/\(tid)_build", isDirectory: true)
        try fm.createDirectory(at: folderA, withIntermediateDirectories: true)
        try fm.createDirectory(at: folderB, withIntermediateDirectories: true)

        let history = BuildHistory(defaults: defaults, appSupportRoot: appSupport)

        // 1. GUI caches folder A for confirmation.
        var macCfg = BuildJobConfig()
        macCfg.inputPath = root.appendingPathComponent("Game.nup").path
        macCfg.platform = .macApp
        history.recordCompletedBuild(macCfg, buildFolder: folderA.path, titleID: tid)
        let confirmedA = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        XCTAssertEqual(confirmedA.folder.path, folderA.path)
        XCTAssertNotNil(confirmedA.identity)

        // 2. CLI build finishes in folder B and updates last_build.json before user confirms A.
        let jsonURL = try XCTUnwrap(history.lastBuildURL(titleID: tid))
        let cliPayload: [String: Any] = [
            "inputPath": root.appendingPathComponent("Game.nup").path,
            "platform": "mac-app",
            "buildFolder": folderB.path
        ]
        try JSONSerialization.data(withJSONObject: cliPayload).write(to: jsonURL)

        // Executing the stale confirmation for A must cancel and leave BOTH A and B intact.
        let mismatch = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: confirmedA.folder,
            expectedIdentity: confirmedA.identity
        )
        if case .cancelled = mismatch {
            // expected
        } else {
            XCTFail("Expected cancellation when target changed from A to B, got \(mismatch)")
        }
        XCTAssertTrue(fm.fileExists(atPath: folderA.path))
        XCTAssertTrue(fm.fileExists(atPath: folderB.path))

        // 3. Reconfirming B, then making B ineligible (run/save appears), cancels without deleting B.
        let confirmedB = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        XCTAssertEqual(confirmedB.folder.path, folderB.path)
        let runSave = folderB.appendingPathComponent("run/save", isDirectory: true)
        try fm.createDirectory(at: runSave, withIntermediateDirectories: true)
        let ineligible = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: confirmedB.folder,
            expectedIdentity: confirmedB.identity
        )
        if case .cancelled = ineligible {
            // expected
        } else {
            XCTFail("Expected cancellation when folder became ineligible, got \(ineligible)")
        }
        XCTAssertTrue(fm.fileExists(atPath: folderB.path))
        try fm.removeItem(at: folderB.appendingPathComponent("run"))

        // 4. Replacing folder B in-place with a new directory (different inode) cancels confirmation of old B.
        let movedAside = root.appendingPathComponent("LocB/old_build", isDirectory: true)
        try fm.moveItem(at: folderB, to: movedAside)
        try fm.createDirectory(at: folderB, withIntermediateDirectories: true)
        let replaced = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: confirmedB.folder,
            expectedIdentity: confirmedB.identity
        )
        if case .cancelled = replaced {
            // expected
        } else {
            XCTFail("Expected cancellation when folder identity changed in-place, got \(replaced)")
        }
        XCTAssertTrue(fm.fileExists(atPath: folderB.path))

        // 5. Replacing folder B with a symlink is rejected everywhere and never deletes the symlink or its target.
        let symlinkTarget = root.appendingPathComponent("RealData", isDirectory: true)
        try fm.createDirectory(at: symlinkTarget, withIntermediateDirectories: true)
        try fm.removeItem(at: folderB)
        try fm.createSymbolicLink(at: folderB, withDestinationURL: symlinkTarget)
        XCTAssertFalse(BuildFolderCleaner.isCleanable(folderB, savedConfig: macCfg))
        XCTAssertThrowsError(try BuildFolderCleaner.delete(folderB, savedConfig: macCfg))
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
        let symlinkResult = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: folderB,
            expectedIdentity: nil
        )
        if case .cancelled = symlinkResult {
            // expected
        } else {
            XCTFail("Expected cancellation for symlink build folder, got \(symlinkResult)")
        }
        XCTAssertTrue(fm.fileExists(atPath: symlinkTarget.path))
        try fm.removeItem(at: folderB)

        // 6. Fresh confirmation of an unchanged, eligible real directory deletes it cleanly.
        try fm.createDirectory(at: folderB, withIntermediateDirectories: true)
        let freshB = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        let deleted = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: freshB.folder,
            expectedIdentity: freshB.identity
        )
        XCTAssertEqual(deleted, .deleted(freshB.folder))
        XCTAssertFalse(fm.fileExists(atPath: folderB.path))
    }

    func testMalformedOrUnreadableSharedHistoryDisablesCleanupWhileLegacyWithoutFileStillWorks() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("nxgui-malformed-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        let appSupport = root.appendingPathComponent("AppSupport", isDirectory: true)
        let tid = "01002CD00A51C001"
        let legacyBuild = root.appendingPathComponent("\(tid)_build", isDirectory: true)
        try fm.createDirectory(at: legacyBuild, withIntermediateDirectories: true)

        let history = BuildHistory(defaults: defaults, appSupportRoot: appSupport)

        // 1. Legitimate legacy installation without last_build.json still resolves and can clean from UserDefaults.
        var legacyCfg = BuildJobConfig()
        legacyCfg.inputPath = root.appendingPathComponent("LegacyNSPs").path
        legacyCfg.platform = .macApp
        defaults.set(try JSONEncoder().encode(legacyCfg), forKey: BuildHistory.keyPrefix + tid)
        defaults.set(legacyBuild.path, forKey: BuildHistory.folderPrefix + tid)

        let legacyTarget = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        XCTAssertEqual(legacyTarget.folder.path, legacyBuild.path)

        let jsonURL = try XCTUnwrap(history.lastBuildURL(titleID: tid))
        try fm.createDirectory(at: jsonURL.deletingLastPathComponent(), withIntermediateDirectories: true)

        // 2. Malformed JSON at last_build.json disables cleanup instead of falling back to UserDefaults.
        try Data("{corrupt json".utf8).write(to: jsonURL)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
        let malformedResult = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: legacyTarget.folder,
            expectedIdentity: legacyTarget.identity
        )
        if case .cancelled = malformedResult {
            // expected
        } else {
            XCTFail("Expected cancellation when shared history is malformed, got \(malformedResult)")
        }
        XCTAssertTrue(fm.fileExists(atPath: legacyBuild.path))

        // 3. Non-object JSON disables cleanup.
        try Data("[1, 2, 3]".utf8).write(to: jsonURL)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))

        // 4. Undecodable config / buildFolderConfig fails closed instead of running with savedConfig == nil.
        let badTopConfig: [String: Any] = [
            "buildFolder": legacyBuild.path,
            "platform": "unknown-platform"
        ]
        try JSONSerialization.data(withJSONObject: badTopConfig).write(to: jsonURL)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))

        let badNestedConfig: [String: Any] = [
            "inputPath": legacyCfg.inputPath,
            "platform": "mac-app",
            "buildFolder": legacyBuild.path,
            "buildFolderConfig": ["platform": "ios", "romfsMode": "future-mode"]
        ]
        try JSONSerialization.data(withJSONObject: badNestedConfig).write(to: jsonURL)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))

        // 5. Unreadable existing last_build.json disables cleanup instead of falling back to UserDefaults.
        if geteuid() != 0 {
            try fm.setAttributes([.posixPermissions: 0o000], ofItemAtPath: jsonURL.path)
            defer { try? fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: jsonURL.path) }
            XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
            try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: jsonURL.path)
        }

        // 6. Broken symlink at last_build.json is treated as an existing unreadable record, not absent.
        try fm.removeItem(at: jsonURL)
        try fm.createSymbolicLink(
            at: jsonURL,
            withDestinationURL: root.appendingPathComponent("does_not_exist.json")
        )
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
        try fm.removeItem(at: jsonURL)

        // 7. Saving a Mac recipe over a malformed last_build.json does NOT resurrect stale UserDefaults buildFolder.
        try Data("{corrupt json".utf8).write(to: jsonURL)
        var updatedMac = legacyCfg
        updatedMac.seenShadersOnly = true
        history.save(updatedMac, titleID: tid)
        XCTAssertNil(history.cleanableBuildTarget(titleID: tid))
        let rewritten = try XCTUnwrap(JSONSerialization.jsonObject(with: try Data(contentsOf: jsonURL)) as? [String: Any])
        XCTAssertNil(rewritten["buildFolder"])

        // 8. Removing last_build.json restores legitimate legacy UserDefaults behavior and allows cleanup.
        try fm.removeItem(at: jsonURL)
        let restoredLegacy = try XCTUnwrap(history.cleanableBuildTarget(titleID: tid))
        let cleanedLegacy = try history.cleanConfirmedBuildFolder(
            titleID: tid,
            expectedFolder: restoredLegacy.folder,
            expectedIdentity: restoredLegacy.identity
        )
        XCTAssertEqual(cleanedLegacy, .deleted(restoredLegacy.folder))
        XCTAssertFalse(fm.fileExists(atPath: legacyBuild.path))
    }
}
