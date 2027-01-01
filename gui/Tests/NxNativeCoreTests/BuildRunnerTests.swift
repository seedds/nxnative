import Foundation
import XCTest
@testable import NxNativeCore

private final class LockedBox<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Value
    init(_ value: Value) { self.value = value }
    func withLock<R>(_ body: (inout Value) -> R) -> R {
        lock.withLock { body(&value) }
    }
}

final class BuildRunnerTests: XCTestCase {
    private func makeFixtureRepo(script: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("nxnative-runner-\(UUID().uuidString)")
        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        try script.write(to: scripts.appendingPathComponent("build_ipa_from_nsp.py"), atomically: true, encoding: .utf8)
        return dir
    }

    func testSlowCallbackCannotLetCompletionOvertakeTrailingEvent() throws {
        let marker = FileManager.default.temporaryDirectory.appendingPathComponent("nxnative-exit-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: marker) }

        let repo = try makeFixtureRepo(script: """
        import pathlib, sys
        sys.stdout.write('first\\n{"ev":"game","name":"demo","title_id":"0100000000000000"}\\n')
        sys.stdout.flush()
        pathlib.Path(\(String(reflecting: marker.path))).write_text('done')
        """)
        defer { try? FileManager.default.removeItem(at: repo) }

        let runner = BuildRunner()
        let log = LockedBox<[String]>([])
        let completions = LockedBox<Int>(0)
        let firstEntered = DispatchSemaphore(value: 0)
        let releaseFirst = DispatchSemaphore(value: 0)
        let done = DispatchSemaphore(value: 0)

        try runner.start(
            pythonExecutable: "/usr/bin/python3",
            repoRoot: repo,
            config: BuildJobConfig(),
            callbacks: .init(
                onEvent: { event in
                    if case .game = event {
                        log.withLock { $0.append("game") }
                    }
                },
                onStderrLine: { line in
                    log.withLock { $0.append("stderr:\(line)") }
                },
                onRawStdoutLine: { line in
                    log.withLock { $0.append("raw:\(line)") }
                    firstEntered.signal()
                    _ = releaseFirst.wait(timeout: .now() + 5)
                },
                onComplete: { status in
                    log.withLock { $0.append("complete:\(status == .succeeded)") }
                    completions.withLock { $0 += 1 }
                    done.signal()
                }
            )
        )

        XCTAssertEqual(firstEntered.wait(timeout: .now() + 5), .success)
        // Wait until the child has finished writing its exit marker and had ample time to terminate while the first callback is blocked.
        let deadline = Date().addingTimeInterval(5)
        while !FileManager.default.fileExists(atPath: marker.path) && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.01)
        }
        Thread.sleep(forTimeInterval: 0.15)
        XCTAssertEqual(completions.withLock { $0 }, 0, "completion must not fire while stdout callbacks are still running")

        releaseFirst.signal()
        XCTAssertEqual(done.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(completions.withLock { $0 }, 1)
        XCTAssertEqual(log.withLock { $0 }, ["raw:first", "game", "complete:true"])
    }

    func testUnterminatedFinalLinesAndTrailingRedErrorArriveBeforeCompletion() throws {
        let repo = try makeFixtureRepo(script: """
        import sys
        sys.stderr.write('err-line-1\\nerr-tail')
        sys.stderr.flush()
        sys.stdout.write('{"ev":"say","msg":"[RED] trailing failure","err":true}')
        sys.stdout.flush()
        sys.exit(1)
        """)
        defer { try? FileManager.default.removeItem(at: repo) }

        let runner = BuildRunner()
        let events = LockedBox<[String]>([])
        let stderrLines = LockedBox<[String]>([])
        let finalStatus = LockedBox<BuildExitStatus?>(nil)
        let done = DispatchSemaphore(value: 0)

        try runner.start(
            pythonExecutable: "/usr/bin/python3",
            repoRoot: repo,
            config: BuildJobConfig(),
            callbacks: .init(
                onEvent: { event in
                    if case .say(let info) = event {
                        events.withLock { $0.append(info.message) }
                    }
                },
                onStderrLine: { line in
                    stderrLines.withLock { $0.append(line) }
                },
                onComplete: { status in
                    finalStatus.withLock { $0 = status }
                    done.signal()
                }
            )
        )

        XCTAssertEqual(done.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(events.withLock { $0 }, ["[RED] trailing failure"])
        XCTAssertEqual(stderrLines.withLock { $0 }, ["err-line-1", "err-tail"])
        XCTAssertEqual(finalStatus.withLock { $0 }, .failed(code: 1, lastError: "[RED] trailing failure"))
    }

    func testCancelDeliversBufferedLinesBeforeSingleCancelledCompletion() throws {
        let repo = try makeFixtureRepo(script: """
        import signal, sys, time
        def stop(signum, frame):
            sys.stdout.write('{"ev":"say","msg":"stopping","err":false}\\n')
            sys.stdout.flush()
            sys.exit(143)
        signal.signal(signal.SIGTERM, stop)
        sys.stdout.write('ready\\n')
        sys.stdout.flush()
        while True:
            time.sleep(0.05)
        """)
        defer { try? FileManager.default.removeItem(at: repo) }

        let runner = BuildRunner()
        let log = LockedBox<[String]>([])
        let completions = LockedBox<Int>(0)
        let finalStatus = LockedBox<BuildExitStatus?>(nil)
        let ready = DispatchSemaphore(value: 0)
        let done = DispatchSemaphore(value: 0)

        try runner.start(
            pythonExecutable: "/usr/bin/python3",
            repoRoot: repo,
            config: BuildJobConfig(),
            callbacks: .init(
                onEvent: { event in
                    if case .say(let info) = event {
                        log.withLock { $0.append("say:\(info.message)") }
                    }
                },
                onStderrLine: { _ in },
                onRawStdoutLine: { line in
                    log.withLock { $0.append("raw:\(line)") }
                    if line == "ready" { ready.signal() }
                },
                onComplete: { status in
                    log.withLock { $0.append("complete") }
                    completions.withLock { $0 += 1 }
                    finalStatus.withLock { $0 = status }
                    done.signal()
                }
            )
        )

        XCTAssertEqual(ready.wait(timeout: .now() + 5), .success)
        runner.cancel()
        XCTAssertEqual(done.wait(timeout: .now() + 5), .success)
        XCTAssertEqual(completions.withLock { $0 }, 1)
        XCTAssertEqual(finalStatus.withLock { $0 }, .cancelled(code: 143))
        XCTAssertEqual(log.withLock { $0 }, ["raw:ready", "say:stopping", "complete"])
    }
}
