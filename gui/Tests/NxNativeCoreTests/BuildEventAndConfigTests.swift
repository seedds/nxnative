import Foundation
import XCTest
@testable import NxNativeCore

final class BuildEventAndConfigTests: XCTestCase {
    func testParseAllBuildEvents() {
        let stageLine = #"{"ev":"stage","t":1700000001.5,"k":2,"n":6,"name":"Shaders","step":"Translating"}"#
        if case .stage(let s)? = BuildEvent.parse(line: stageLine) {
            XCTAssertEqual(s.k, 2)
            XCTAssertEqual(s.n, 6)
            XCTAssertEqual(s.name, "Shaders")
            XCTAssertEqual(s.step, "Translating")
        } else {
            XCTFail("Expected stage event")
        }

        let progLine = #"{"ev":"progress","t":1700000002.0,"k":2,"name":"Shaders","step":"Translating","done":50,"total":100,"unit":"shaders","est":false,"note":"halfway","frac":0.5,"eta":12.5,"elapsed":12.5}"#
        if case .progress(let p)? = BuildEvent.parse(line: progLine) {
            XCTAssertEqual(p.done, 50)
            XCTAssertEqual(p.total, 100)
            XCTAssertEqual(p.unit, "shaders")
            XCTAssertEqual(p.fraction, 0.5)
            XCTAssertEqual(p.etaSeconds, 12.5)
        } else {
            XCTFail("Expected progress event")
        }

        let gameLine = #"{"ev":"game","t":1700000003.0,"title_id":"010015100b514000","name":"Super Mario Bros. Wonder","version":"1.0.1","bundle_id":"org.nxnative.010015100b514000","out":"/tmp/Wonder.app","icon":"/tmp/icon.jpg","build":"/tmp/010015100B514000_build"}"#
        if case .game(let g)? = BuildEvent.parse(line: gameLine) {
            XCTAssertEqual(g.titleID, "010015100B514000")
            XCTAssertEqual(g.name, "Super Mario Bros. Wonder")
            XCTAssertEqual(g.outPath, "/tmp/Wonder.app")
            XCTAssertEqual(g.buildPath, "/tmp/010015100B514000_build")
            XCTAssertEqual(g.iconPath, "/tmp/icon.jpg")
        } else {
            XCTFail("Expected game event")
        }

        let staleLine = #"{"ev":"shaders_stale","t":1700000004.0,"reason":"chain","old":["b-12"],"new":"b-13","count":4}"#
        if case .shadersStale(let st)? = BuildEvent.parse(line: staleLine) {
            XCTAssertEqual(st.reason, "chain")
            XCTAssertEqual(st.oldValue, "b-12")
            XCTAssertEqual(st.newValue, "b-13")
            XCTAssertEqual(st.count, 4)
        } else {
            XCTFail("Expected shaders_stale event")
        }

        let redSay = #"{"ev":"say","t":1700000005.0,"msg":"[RED] missing prod.keys"}"#
        if case .say(let say)? = BuildEvent.parse(line: redSay) {
            XCTAssertTrue(say.isError)
            XCTAssertEqual(say.message, "[RED] missing prod.keys")
        } else {
            XCTFail("Expected say event")
        }

        XCTAssertNil(BuildEvent.parse(line: "not json at all"))
        XCTAssertNil(BuildEvent.parse(line: "   "))
    }

    func testBuildArgumentsMacAppAndIOS() {
        var macCfg = BuildJobConfig()
        macCfg.inputPath = "/Games/Wonder"
        macCfg.keysPath = "/Keys/prod.keys"
        macCfg.platform = .macApp
        macCfg.outputPath = "/Applications/Wonder.app"
        macCfg.exefsPatchesDir = "/Mods/WonderExeFS"
        macCfg.romfsOverlayDir = "/Mods/WonderRomFS"
        macCfg.seenShadersOnly = true
        macCfg.prebakePipelines = false
        macCfg.enableMotion = false

        let macArgs = macCfg.buildArguments(scriptPath: "/repo/scripts/build_ipa_from_nsp.py")
        XCTAssertEqual(macArgs[0], "/repo/scripts/build_ipa_from_nsp.py")
        XCTAssertEqual(macArgs[1], "/Games/Wonder")
        XCTAssertTrue(macArgs.contains("--platform"))
        XCTAssertTrue(macArgs.contains("mac-app"))
        XCTAssertTrue(macArgs.contains("--progress"))
        XCTAssertTrue(macArgs.contains("json"))
        XCTAssertTrue(macArgs.contains("--exefs-patches"))
        XCTAssertEqual(macArgs[macArgs.firstIndex(of: "--exefs-patches")! + 1], "/Mods/WonderExeFS")
        XCTAssertTrue(macArgs.contains("--romfs-overlay"))
        XCTAssertEqual(macArgs[macArgs.firstIndex(of: "--romfs-overlay")! + 1], "/Mods/WonderRomFS")
        XCTAssertTrue(macArgs.contains("--seen-shaders"))
        XCTAssertTrue(macArgs.contains("--no-prebake"))
        XCTAssertTrue(macArgs.contains("--no-motion"))
        XCTAssertFalse(macArgs.contains("--romfs"))

        var iosCfg = BuildJobConfig()
        iosCfg.inputPath = "/Games/Bananza.nup"
        iosCfg.platform = .ios
        iosCfg.aocDir = "/Games/BananzaDLC"
        iosCfg.romfsMode = .separate
        iosCfg.shaderFiles = true
        iosCfg.showFPSOnIOS = false

        XCTAssertFalse(iosCfg.likelyRequiresKeys)
        let iosArgs = iosCfg.buildArguments(scriptPath: "/repo/scripts/build_ipa_from_nsp.py")
        XCTAssertTrue(iosArgs.contains("ios"))
        XCTAssertTrue(iosArgs.contains("--aoc-dir"))
        XCTAssertTrue(iosArgs.contains("--romfs"))
        XCTAssertTrue(iosArgs.contains("separate"))
        XCTAssertTrue(iosArgs.contains("--shader-files"))
        XCTAssertTrue(iosArgs.contains("--no-show-fps"))
        XCTAssertFalse(iosArgs.contains("-k"))
        XCTAssertFalse(iosArgs.contains("--program"))
        XCTAssertFalse(iosArgs.contains("--expect-title-id"))

        // Explicit program 0, nonzero program, and non-persisted expectedTitleID
        var progZero = BuildJobConfig()
        progZero.inputPath = "/Games/Edition.nup"
        progZero.program = 0
        let p0Args = progZero.buildArguments(scriptPath: "/repo/scripts/build_ipa_from_nsp.py", expectedTitleID: "0100F00000010000")
        XCTAssertTrue(p0Args.contains("--program"))
        XCTAssertEqual(p0Args[p0Args.firstIndex(of: "--program")! + 1], "0")
        XCTAssertTrue(p0Args.contains("--expect-title-id"))
        XCTAssertEqual(p0Args[p0Args.firstIndex(of: "--expect-title-id")! + 1], "0100F00000010000")

        var progTwo = BuildJobConfig()
        progTwo.inputPath = "/Games/Edition.nup"
        progTwo.program = 2
        let p2Args = progTwo.buildArguments(scriptPath: "/repo/scripts/build_ipa_from_nsp.py")
        XCTAssertEqual(p2Args[p2Args.firstIndex(of: "--program")! + 1], "2")
        XCTAssertFalse(p2Args.contains("--expect-title-id"))

        let encoded = try? JSONEncoder().encode(progZero)
        let decoded = encoded.flatMap(BuildJobConfig.decodeLenient)
        XCTAssertEqual(decoded?.program, 0)
        if let encoded, let json = String(data: encoded, encoding: .utf8) {
            XCTAssertFalse(json.contains("expect"))
        }
    }

    func testAddRomFSOverlaysKeepsPriorityOrder() {
        var cfg = BuildJobConfig()
        cfg.addRomFSOverlays([])
        XCTAssertEqual(cfg.romfsOverlayDir, "")
        XCTAssertFalse(cfg.buildArguments(scriptPath: "build.py").contains("--romfs-overlay"))

        cfg.addRomFSOverlays(["/Mods/HD Textures/romfs"])
        cfg.addRomFSOverlays(["/Mods/Music/romfs", "/Mods/HD Textures/romfs"])
        XCTAssertEqual(cfg.romfsOverlayDir, "/Mods/HD Textures/romfs:/Mods/Music/romfs")

        // Folders typed by hand keep their place; stray separators and spaces around the list go
        cfg.romfsOverlayDir = " /Mods/Typed/romfs: "
        cfg.addRomFSOverlays(["/Mods/Music/romfs"])
        XCTAssertEqual(cfg.romfsOverlayDir, "/Mods/Typed/romfs:/Mods/Music/romfs")

        for platform in BuildPlatform.allCases {
            cfg.platform = platform
            let args = cfg.buildArguments(scriptPath: "build.py")
            XCTAssertEqual(args.filter { $0 == "--romfs-overlay" }.count, 1)
            XCTAssertEqual(args[args.firstIndex(of: "--romfs-overlay")! + 1], "/Mods/Typed/romfs:/Mods/Music/romfs")
        }
    }

    func testBuildRunnerStreamsJSONEventsAndExitsCleanly() throws {
        let tmpRepo = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-runner-test-\(UUID().uuidString)", isDirectory: true)
        let scriptsDir = tmpRepo.appendingPathComponent("scripts", isDirectory: true)
        try FileManager.default.createDirectory(at: scriptsDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpRepo) }

        let fakeScript = """
        import json, sys, time
        events = [
            {"ev": "stage", "t": 1.0, "k": 1, "n": 2, "name": "Extract", "step": "Reading"},
            {"ev": "game", "t": 1.1, "title_id": "010015100b514000", "name": "Mario Wonder", "version": "1.0.1", "bundle_id": "org.nxnative.010015100b514000", "out": "/tmp/Wonder.app", "icon": None},
            {"ev": "progress", "t": 1.2, "k": 1, "name": "Extract", "step": "Reading", "done": 10, "total": 10, "unit": "files", "est": False, "note": "", "frac": 0.99, "eta": 0.0, "elapsed": 0.2},
            {"ev": "stage_end", "t": 1.3, "k": 1, "name": "Extract", "ok": True, "summary": "ok", "elapsed": 0.3},
            {"ev": "say", "t": 1.4, "msg": "Done"}
        ]
        for ev in events:
            print(json.dumps(ev), flush=True)
        """
        try fakeScript.write(
            to: scriptsDir.appendingPathComponent("build_ipa_from_nsp.py"),
            atomically: true,
            encoding: .utf8
        )

        let exp = expectation(description: "BuildRunner completes")
        final class Collector: @unchecked Sendable {
            let lock = NSLock()
            var events: [BuildEvent] = []
            var status: BuildExitStatus?
        }
        let collector = Collector()

        var cfg = BuildJobConfig()
        cfg.inputPath = tmpRepo.path
        cfg.platform = .macApp

        let runner = BuildRunner()
        try runner.start(
            pythonExecutable: RepoLocator.autoDetectPython(),
            repoRoot: tmpRepo,
            config: cfg,
            callbacks: BuildRunner.Callbacks(
                onEvent: { ev in collector.lock.withLock { collector.events.append(ev) } },
                onStderrLine: { _ in },
                onComplete: { st in
                    collector.lock.withLock { collector.status = st }
                    exp.fulfill()
                }
            )
        )

        wait(for: [exp], timeout: 10.0)
        XCTAssertEqual(collector.status, .succeeded)
        XCTAssertEqual(collector.events.count, 5)
        if case .game(let g) = collector.events[1] {
            XCTAssertEqual(g.titleID, "010015100B514000")
            XCTAssertEqual(g.name, "Mario Wonder")
        } else {
            XCTFail("Expected second event to be game")
        }
    }
}
