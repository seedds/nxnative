import Foundation
import XCTest
@testable import NxNativeCore

final class BuildQueueTests: XCTestCase {
    private func builder(_ input: String, out: String = "") -> QueuedBuild {
        var config = BuildJobConfig()
        config.inputPath = input
        config.outputPath = out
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
}
