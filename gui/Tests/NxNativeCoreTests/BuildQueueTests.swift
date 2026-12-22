import Foundation
import XCTest
@testable import NxNativeCore

final class BuildQueueTests: XCTestCase {
    private func builder(_ input: String, out: String = "", appName: String = "", platform: BuildPlatform = .macApp) -> QueuedBuild {
        var config = BuildJobConfig()
        config.inputPath = input
        config.outputPath = out
        config.appName = appName
        config.platform = platform
        return .fromBuilder(config)
    }

    private func rebuild(_ app: String) -> QueuedBuild {
        var config = BuildJobConfig()
        config.inputPath = "/Volumes/One/\(app).nup"
        config.outputPath = "/Volumes/Two/Apps/\(app).app"
        return QueuedBuild(title: app, config: config, remember: BuildJobConfig(), appPath: "/Volumes/Two/Apps/\(app).app")
    }

    func testFirstInFirstOut() {
        var queue = BuildQueue()
        let a = builder("/Volumes/One/Star Fox.nup"), b = rebuild("Donkey Kong Bananza"), c = builder("/Volumes/One/Kirby")
        XCTAssertTrue(queue.enqueue(a)); XCTAssertTrue(queue.enqueue(b)); XCTAssertTrue(queue.enqueue(c))
        XCTAssertEqual(queue.popNext(), a)
        XCTAssertEqual(queue.popNext(), b)
        XCTAssertEqual(queue.popNext(), c)
        XCTAssertNil(queue.popNext())
        XCTAssertTrue(queue.isEmpty)
    }

    func testTheSameWorkIsQueuedOnce() {
        var queue = BuildQueue()
        let running = rebuild("Star Fox")
        XCTAssertTrue(queue.containsSameWork(as: rebuild("Star Fox"), running: running))
        XCTAssertFalse(queue.enqueue(rebuild("Star Fox"), running: running))   // already building
        XCTAssertTrue(queue.enqueue(rebuild("Mario Kart World"), running: running))
        XCTAssertTrue(queue.containsSameWork(as: rebuild("Mario Kart World"), running: running))
        XCTAssertFalse(queue.enqueue(rebuild("Mario Kart World"), running: running))   // already waiting
        XCTAssertTrue(queue.hasRebuild(of: "/Volumes/Two/Apps/Mario Kart World.app"))
        XCTAssertFalse(queue.hasRebuild(of: "/Volumes/Two/Apps/Star Fox.app"))
        // the same input to another place is other work; to the same place, the same (even with stray whitespace)
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/a/Game.app")))
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/b/Game.app")))
        XCTAssertFalse(queue.enqueue(builder(" /Volumes/One/Game.nup ", out: " /a/Game.app ")))
        XCTAssertEqual(queue.pending.count, 3)
    }

    func testRemoveAndClear() {
        var queue = BuildQueue()
        let a = builder("/x/A.nup"), b = builder("/x/B.nup")
        queue.enqueue(a); queue.enqueue(b)
        queue.remove(id: a.id)
        XCTAssertEqual(queue.pending, [b])
        queue.clear()
        XCTAssertTrue(queue.isEmpty)
    }

    func testABuilderJobIsNamedAfterItsInput() {
        XCTAssertEqual(builder("/Volumes/One/Donkey Kong Bananza.nup").title, "Donkey Kong Bananza")
        XCTAssertEqual(builder("/Volumes/One/Star Fox").title, "Star Fox")   // an NSP folder
        XCTAssertEqual(builder("/Volumes/One/Super Mario Bros. Wonder").title, "Super Mario Bros. Wonder")
        XCTAssertEqual(builder("/Volumes/One/Game v1.0.1").title, "Game v1.0.1")
        XCTAssertEqual(builder("   ").title, "Build")
        XCTAssertNil(builder("/x/A.nup").appPath)
    }

    func testAJobKeepsTheSettingsItWasQueuedWith() {
        var config = BuildJobConfig()
        config.inputPath = "/x/A.nup"
        let job = QueuedBuild.fromBuilder(config)
        config.inputPath = "/x/B.nup"   // the builder's form edited afterwards
        XCTAssertEqual(job.config.inputPath, "/x/A.nup")
    }

    func testImplicitMacBuildsDistinguishAndNormalizeProductNames() throws {
        var queue = BuildQueue()
        let running = builder("/Volumes/One/Game.nup", out: "", appName: "First Edition")

        // Distinct implicit product names enqueue alongside the running job.
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "Second Edition"), running: running))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "First Edition"), running: running))

        // Names normalizing to the same mac_app_name filename coalesce.
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/Volumes/Two/Apps/", appName: "Hero: Deluxe")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/Volumes/Two/Apps/", appName: "Hero / Deluxe")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/Volumes/Two/Apps/", appName: ".. Hero - Deluxe --")))

        // Existing directory path without trailing slash also uses implicit product naming.
        let outDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-queue-outdir-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: outDir) }

        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: outDir.path, appName: "Alpha")))
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: outDir.path, appName: "Beta")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: outDir.path, appName: "Alpha")))

        // Empty/whitespace appName keeps default-name identity separate from explicit "nxnative" (or punctuation-only).
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "   ")))
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "nxnative")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: ":::")))
    }

    func testExplicitMacOutputRebuildAndIOSIgnoreAppNameInQueueKey() {
        var queue = BuildQueue()

        // Explicit .app destination (with or without trailing slash) coalesces regardless of appName.
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/a/Game.app", appName: "First")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/a/Game.app", appName: "Second")))
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/a/Other.app/", appName: "First")))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "/a/Other.app/", appName: "Second")))

        // iOS IPA output filename comes from the profile, not --app-name, so distinct appNames still coalesce.
        XCTAssertTrue(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "First", platform: .ios)))
        XCTAssertFalse(queue.enqueue(builder("/Volumes/One/Game.nup", out: "", appName: "Second", platform: .ios)))

        // In-place rebuilds still key only on appPath.
        let r1 = rebuild("Star Fox")
        var c2 = r1.config
        c2.appName = "Renamed Star Fox"
        let r2 = QueuedBuild(title: "Star Fox", config: c2, remember: BuildJobConfig(), appPath: r1.appPath)
        XCTAssertTrue(queue.enqueue(r1))
        XCTAssertFalse(queue.enqueue(r2))
    }

    func testBuilderQueueDistinguishesProgramIndex() {
        var queue = BuildQueue()
        var autoCfg = BuildJobConfig()
        autoCfg.inputPath = "/Volumes/One/Edition.nup"
        var p0Cfg = autoCfg
        p0Cfg.program = 0
        var p1Cfg = autoCfg
        p1Cfg.program = 1

        XCTAssertTrue(queue.enqueue(.fromBuilder(autoCfg)))
        XCTAssertTrue(queue.enqueue(.fromBuilder(p0Cfg)))
        XCTAssertTrue(queue.enqueue(.fromBuilder(p1Cfg)))
        XCTAssertFalse(queue.enqueue(.fromBuilder(p0Cfg)))
        XCTAssertEqual(queue.pending.count, 3)
    }

    func testRunningAppGuardCoversRebuildExplicitBuilderAndLateDetectedOutput() {
        let running: Set<String> = ["/Volumes/Two/Apps/Star Fox.app"]

        // 1. In-place Rebuild job matches before start.
        let r = rebuild("Star Fox")
        XCTAssertEqual(r.targetAppPath, "/Volumes/Two/Apps/Star Fox.app")
        XCTAssertEqual(r.targetsRunningApp(runningPaths: running), "/Volumes/Two/Apps/Star Fox.app")

        // 2. Builder job with explicit .app output (even with trailing slash / whitespace / relative segments) matches before start.
        let explicitBuilder = builder("/Volumes/One/Star Fox.nup", out: " /Volumes/Two/Apps/sub/../Star Fox.app/ ")
        XCTAssertEqual(explicitBuilder.targetAppPath, "/Volumes/Two/Apps/Star Fox.app")
        XCTAssertEqual(explicitBuilder.targetsRunningApp(runningPaths: running), "/Volumes/Two/Apps/Star Fox.app")

        // 3. Builder job with directory or blank output has no upfront targetAppPath, but matches once `.game` reports `outPath`.
        let implicitBuilder = builder("/Volumes/One/Star Fox.nup", out: "/Volumes/Two/Apps")
        XCTAssertNil(implicitBuilder.targetAppPath)
        XCTAssertNil(implicitBuilder.targetsRunningApp(runningPaths: running))
        XCTAssertEqual(
            implicitBuilder.targetsRunningApp(runningPaths: running, detectedOutPath: "/Volumes/Two/Apps/Star Fox.app"),
            "/Volumes/Two/Apps/Star Fox.app"
        )
        XCTAssertNil(
            implicitBuilder.targetsRunningApp(runningPaths: running, detectedOutPath: "/Volumes/Two/Apps/Other.app")
        )

        // 4. iOS builds never conflict with running macOS apps.
        let iosBuild = builder("/Volumes/One/Star Fox.nup", out: "/Volumes/Two/Apps/Star Fox.app", platform: .ios)
        XCTAssertNil(iosBuild.targetAppPath)
        XCTAssertNil(iosBuild.targetsRunningApp(runningPaths: running, detectedOutPath: "/Volumes/Two/Apps/Star Fox.app"))
    }
}
