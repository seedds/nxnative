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
    private func makeApp(commands: [String]?, answer: String) throws -> GameBundle {
        let app = root.appendingPathComponent("Game.app")
        let macos = app.appendingPathComponent("Contents/MacOS")
        try FileManager.default.createDirectory(at: macos, withIntermediateDirectories: true)
        var plist: [String: Any] = ["DMTitleID": "040074A01BF12000", "CFBundleExecutable": "nxnative",
                                    "CFBundleIdentifier": "org.nxnative.test", "DMPrewarmUploadURL": "https://script.google.com/macros/s/x/exec"]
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
        XCTAssertNotNil(game.prewarmUploadURL)
        XCTAssertEqual(PrewarmListUpdate.run(game), .updated(pipelines: 5))
        XCTAssertEqual(try String(contentsOf: root.appendingPathComponent("args"), encoding: .utf8), "--update-prewarm\n")
    }

    func testAnOlderAppIsNeverStarted() throws {
        // its launcher ignores the argument and would start the game
        let game = try makeApp(commands: nil, answer: #"{"result":"updated"}"#)
        XCTAssertFalse(game.canUpdatePrewarm)
        if case .failed = PrewarmListUpdate.run(game) {} else { XCTFail("an app without DMLauncherCommands must not be run") }
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.appendingPathComponent("args").path))
    }
}
