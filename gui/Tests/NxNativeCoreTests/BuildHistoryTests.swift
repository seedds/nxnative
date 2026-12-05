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

    func testAConfigSavedBeforeAFieldExistedStillLoads() throws {
        let data = try JSONSerialization.data(withJSONObject: ["inputPath": "/x/Game.nup", "platform": "mac-app"])
        defaults.set(data, forKey: BuildHistory.keyPrefix + "0100000000000000")
        let loaded = BuildHistory(defaults: defaults).load(titleID: "0100000000000000")
        XCTAssertEqual(loaded?.inputPath, "/x/Game.nup")
        XCTAssertEqual(loaded?.buildRoot, "")
        XCTAssertEqual(loaded?.prebakePipelines, BuildJobConfig().prebakePipelines)
    }
}
