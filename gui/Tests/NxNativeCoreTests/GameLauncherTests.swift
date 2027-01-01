import AppKit
import Foundation
import XCTest
@testable import NxNativeCore

final class GameLauncherTests: XCTestCase {
    private func makeStubGameBundle(at root: URL, executableName: String = "nxnative", executableSource: String? = nil) throws -> (GameBundle, URL) {
        let appURL = root.appendingPathComponent("TestGame.app", isDirectory: true)
        let contents = appURL.appendingPathComponent("Contents", isDirectory: true)
        let macOS = contents.appendingPathComponent("MacOS", isDirectory: true)
        try FileManager.default.createDirectory(at: macOS, withIntermediateDirectories: true)

        let plist: [String: Any] = [
            "CFBundleName": "Stop Test Game",
            "CFBundleIdentifier": "org.nxnative.010090c022978003",
            "CFBundleShortVersionString": "1.0.0",
            "CFBundleExecutable": executableName,
            "DMTitleID": "010090C022978003"
        ]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))

        let exeURL = macOS.appendingPathComponent(executableName)
        if let executableSource {
            try executableSource.write(to: exeURL, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: exeURL.path)
        }
        let bundle = try XCTUnwrap(GameBundle.inspect(appURL: appURL))
        return (bundle, exeURL)
    }

    private func compileC(_ source: String, to output: URL, extraFlags: [String] = [], ext: String = "c") throws {
        let srcURL = output.deletingPathExtension().appendingPathExtension(ext)
        try source.write(to: srcURL, atomically: true, encoding: .utf8)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/clang")
        proc.arguments = [srcURL.path, "-o", output.path] + extraFlags
        let errPipe = Pipe()
        proc.standardError = errPipe
        try proc.run()
        proc.waitUntilExit()
        if proc.terminationStatus != 0 {
            let errText = String(data: errPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            XCTFail("clang failed (\(proc.terminationStatus)): \(errText)")
        }
    }

    private func waitForFile(_ url: URL, timeout: TimeInterval = 5.0) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if FileManager.default.fileExists(atPath: url.path) {
                return true
            }
            Thread.sleep(forTimeInterval: 0.02)
        }
        return FileManager.default.fileExists(atPath: url.path)
    }

    func testStopNotRunningReturnsNotRunning() {
        let launcher = GameLauncher()
        XCTAssertEqual(launcher.stop(gameID: "/nonexistent/Game.app"), .notRunning)
    }

    func testChildPIDsReturnsDirectChild() throws {
        let parent = Process()
        parent.executableURL = URL(fileURLWithPath: "/bin/sh")
        parent.arguments = ["-c", "/bin/sleep 30 & child=$!; echo $child; wait $child"]
        let outPipe = Pipe()
        parent.standardOutput = outPipe
        try parent.run()
        defer {
            if parent.isRunning { parent.terminate() }
            parent.waitUntilExit()
        }

        // Read the child PID line printed by /bin/sh before querying proc_listchildpids.
        var lineData = Data()
        while let ch = try outPipe.fileHandleForReading.read(upToCount: 1), !ch.isEmpty {
            if ch[0] == UInt8(ascii: "\n") { break }
            lineData.append(ch)
        }
        let childPID = try XCTUnwrap(pid_t(String(data: lineData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""))
        defer { kill(childPID, SIGTERM) }

        XCTAssertTrue(GameLauncher.childPIDs(of: parent.processIdentifier).contains(childPID))
    }

    func testStopFallsBackToSigtermWhenNoAppKitProcessExists() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-stop-fallback-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let readyFile = tmp.appendingPathComponent("ready")
        let termFile = tmp.appendingPathComponent("sigterm")
        let script = """
        #!/bin/sh
        trap 'echo sigterm > "\(termFile.path)"; exit 0' TERM
        echo ready > "\(readyFile.path)"
        while true; do /bin/sleep 0.1; done
        """
        let (game, _) = try makeStubGameBundle(at: tmp, executableSource: script)

        let exited = expectation(description: "fallback exit")
        let resultBox = LockBox<GameSessionResult?>(nil)
        let launcher = GameLauncher()
        try launcher.launch(game: game) { result in
            resultBox.set(result)
            exited.fulfill()
        }
        XCTAssertTrue(waitForFile(readyFile), "stub launcher did not become ready")

        XCTAssertEqual(launcher.stop(gameID: game.id), .sentTerminate)
        wait(for: [exited], timeout: 5.0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: termFile.path))
        XCTAssertEqual(resultBox.get()?.exitCode, 0)
    }

    func testStopSecondClickEscalatesToSigterm() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-stop-escalate-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let readyFile = tmp.appendingPathComponent("ready")
        let termFile = tmp.appendingPathComponent("sigterm")
        let script = """
        #!/bin/sh
        trap 'echo sigterm > "\(termFile.path)"; exit 0' TERM
        echo ready > "\(readyFile.path)"
        while true; do /bin/sleep 0.1; done
        """
        let (game, _) = try makeStubGameBundle(at: tmp, executableSource: script)

        let quitCalls = LockBox<Int>(0)
        let launcher = GameLauncher(requestGracefulQuit: { _ in
            quitCalls.modify { $0 += 1 }
            return true   // simulate AppKit quit sent to a hung/modal host that does not exit
        })

        let exited = expectation(description: "escalated exit")
        try launcher.launch(game: game) { _ in exited.fulfill() }
        XCTAssertTrue(waitForFile(readyFile), "stub launcher did not become ready")

        XCTAssertEqual(launcher.stop(gameID: game.id), .requestedGracefulQuit)
        XCTAssertEqual(quitCalls.get(), 1)
        Thread.sleep(forTimeInterval: 0.15)
        XCTAssertTrue(launcher.isRunning(gameID: game.id))
        XCTAssertFalse(FileManager.default.fileExists(atPath: termFile.path))

        XCTAssertEqual(launcher.stop(gameID: game.id), .sentTerminate)
        XCTAssertEqual(quitCalls.get(), 1, "second click should escalate directly to SIGTERM")
        wait(for: [exited], timeout: 5.0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: termFile.path))
    }

    /// End-to-end test using the real `GameLauncher.requestAppKitQuit` (real `proc_listchildpids` + real
    /// `NSRunningApplication.terminate()` sending `kAEQuitApplication`) against a real `posix_spawn`
    /// launcher parent (mirroring `dm/mac/launcher.c`) and a real AppKit `dmhost` child (mirroring
    /// `DmAppDelegate` in `dm/host/front_mac.m`).
    func testAppKitGracefulStopCoversUnlockedLockedTimeoutAndForceStop() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-stop-appkit-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let (game, launcherExe) = try makeStubGameBundle(at: tmp)
        let dmhostExe = launcherExe.deletingLastPathComponent().appendingPathComponent("dmhost")

        // Minimal launcher mirroring dm/mac/launcher.c: posix_spawn dmhost, forward SIGTERM, waitpid.
        let launcherSrc = """
        #include <errno.h>
        #include <signal.h>
        #include <spawn.h>
        #include <stdlib.h>
        #include <string.h>
        #include <sys/wait.h>
        #include <unistd.h>
        extern char **environ;
        static pid_t g_child;
        static void forward(int sig) { if (g_child > 0) kill(g_child, sig); }
        int main(int argc, char **argv) {
            (void)argc;
            const char *host = getenv("TEST_DMHOST");
            if (!host) return 2;
            struct sigaction sa = { .sa_handler = forward };
            sigemptyset(&sa.sa_mask);
            sigaction(SIGTERM, &sa, NULL);
            char *child_argv[] = { (char *)host, NULL };
            if (posix_spawn(&g_child, host, NULL, NULL, child_argv, environ) != 0) return 3;
            int status = 0;
            while (waitpid(g_child, &status, 0) < 0) if (errno != EINTR) return 4;
            if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
            return WEXITSTATUS(status);
        }
        """
        try compileC(launcherSrc, to: launcherExe, extraFlags: ["-O2"])

        // Minimal AppKit host mirroring front_mac.m DmAppDelegate + hle_lifecycle.c SIGTERM shutdown.
        let hostSrc = """
        #import <Cocoa/Cocoa.h>
        #include <limits.h>
        #include <signal.h>
        #include <stdatomic.h>
        #include <stdio.h>
        #include <stdlib.h>
        #include <string.h>
        #include <unistd.h>

        static const char *g_mode;
        static const char *g_save_path;
        static const char *g_sigterm_path;
        static _Atomic int g_replied;

        // The test reads a marker as soon as it exists: write it beside its path, then rename it into place whole.
        static void write_marker(const char *path, const char *text) {
            if (!path || !*path) return;
            char tmp[PATH_MAX];
            snprintf(tmp, sizeof tmp, "%s.part", path);
            FILE *f = fopen(tmp, "w");
            if (!f) return;
            fputs(text, f);
            if (fclose(f) == 0) rename(tmp, path);
        }

        static void reply_yes(void) {
            if (atomic_exchange(&g_replied, 1)) return;
            CFRunLoopRef rl = CFRunLoopGetMain();
            CFRunLoopPerformBlock(rl, kCFRunLoopCommonModes, ^{ [NSApp replyToApplicationShouldTerminate:YES]; });
            CFRunLoopWakeUp(rl);
        }

        @interface TestDelegate : NSObject <NSApplicationDelegate>
        @end
        @implementation TestDelegate
        - (void)applicationDidFinishLaunching:(NSNotification *)n {
            (void)n;
            char buf[32];
            snprintf(buf, sizeof buf, "%d\\n", (int)getpid());
            write_marker(getenv("TEST_READY"), buf);
        }
        - (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
            (void)sender;
            if (!strcmp(g_mode, "unlocked")) {
                write_marker(g_save_path, "unlocked-appkit-quit\\n");
                return NSTerminateNow;
            }
            if (!strcmp(g_mode, "locked-flush")) {
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(250 * NSEC_PER_MSEC)),
                               dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
                    write_marker(g_save_path, "flushed-save-ok\\n");
                    reply_yes();
                });
                return NSTerminateLater;
            }
            if (!strcmp(g_mode, "locked-timeout")) {
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(400 * NSEC_PER_MSEC)),
                               dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
                    write_marker(g_save_path, "timeout-fallback\\n");
                    reply_yes();
                });
                return NSTerminateLater;
            }
            if (!strcmp(g_mode, "locked-hung")) {
                write_marker(g_save_path, "received-appkit-quit\\n");
                return NSTerminateLater;
            }
            return NSTerminateNow;
        }
        @end

        int main(void) {
            @autoreleasepool {
                g_mode = getenv("TEST_MODE") ?: "unlocked";
                g_save_path = getenv("TEST_SAVE");
                g_sigterm_path = getenv("TEST_SIGTERM");
                signal(SIGTERM, SIG_IGN);
                dispatch_source_t sig = dispatch_source_create(
                    DISPATCH_SOURCE_TYPE_SIGNAL, SIGTERM, 0,
                    dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0));
                dispatch_source_set_event_handler(sig, ^{
                    write_marker(g_sigterm_path, "sigterm-bypass\\n");
                    _exit(0);
                });
                dispatch_resume(sig);

                [NSApplication sharedApplication];
                [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
                TestDelegate *del = [TestDelegate new];
                NSApp.delegate = del;
                [NSApp run];
            }
            return 0;
        }
        """
        try compileC(hostSrc, to: dmhostExe, extraFlags: ["-O2", "-fobjc-arc", "-framework", "Cocoa"], ext: "m")

        func runScenario(_ mode: String, secondClickAfterReady: Bool = false) throws -> (
            firstStop: StopDisposition,
            secondStop: StopDisposition?,
            result: GameSessionResult,
            saveText: String?,
            sawSigterm: Bool
        ) {
            let dir = tmp.appendingPathComponent(mode, isDirectory: true)
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let ready = dir.appendingPathComponent("ready")
            let save = dir.appendingPathComponent("save.dat")
            let sigterm = dir.appendingPathComponent("sigterm.dat")

            let launcher = GameLauncher()
            let exited = expectation(description: "exit \(mode)")
            let resultBox = LockBox<GameSessionResult?>(nil)
            let opts = LaunchOptions(skipNativeLauncher: true, extraEnv: [
                "TEST_DMHOST": dmhostExe.path,
                "TEST_MODE": mode,
                "TEST_READY": ready.path,
                "TEST_SAVE": save.path,
                "TEST_SIGTERM": sigterm.path
            ])
            try launcher.launch(game: game, options: opts) { res in
                resultBox.set(res)
                exited.fulfill()
            }
            // A scenario that throws must not leave its game running: the game holds this process's stdout, and `swift test`
            // waits for that to close. The second stop sends SIGTERM; a game that has exited is `.notRunning`.
            defer { while launcher.stop(gameID: game.id) == .requestedGracefulQuit {} }
            XCTAssertTrue(waitForFile(ready, timeout: 8.0), "\(mode): host did not finish launching")
            let hostPIDStr = try String(contentsOf: ready, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
            let hostPID = try XCTUnwrap(pid_t(hostPIDStr))
            let deadline = Date().addingTimeInterval(5.0)
            while Date() < deadline {
                if let app = NSRunningApplication(processIdentifier: hostPID),
                   app.activationPolicy == .regular {
                    break
                }
                Thread.sleep(forTimeInterval: 0.02)
            }

            let first = launcher.stop(gameID: game.id)
            var second: StopDisposition? = nil
            if secondClickAfterReady {
                XCTAssertTrue(waitForFile(save, timeout: 5.0), "\(mode): did not receive AppKit quit before force stop")
                second = launcher.stop(gameID: game.id)
            }
            wait(for: [exited], timeout: 10.0)
            let res = try XCTUnwrap(resultBox.get())
            let saveText = try? String(contentsOf: save, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
            return (first, second, res, saveText, FileManager.default.fileExists(atPath: sigterm.path))
        }

        // 1. Unlocked section: exits immediately through AppKit, no SIGTERM.
        let unlocked = try runScenario("unlocked")
        XCTAssertEqual(unlocked.firstStop, .requestedGracefulQuit)
        XCTAssertEqual(unlocked.result.exitCode, 0)
        XCTAssertEqual(unlocked.result.outcome, "quit")
        XCTAssertEqual(unlocked.saveText, "unlocked-appkit-quit")
        XCTAssertFalse(unlocked.sawSigterm)

        // 2. Locked section: defers exit, flushes pending save, exits cleanly without SIGTERM.
        let locked = try runScenario("locked-flush")
        XCTAssertEqual(locked.firstStop, .requestedGracefulQuit)
        XCTAssertEqual(locked.result.exitCode, 0)
        XCTAssertEqual(locked.result.outcome, "quit")
        XCTAssertEqual(locked.saveText, "flushed-save-ok")
        XCTAssertFalse(locked.sawSigterm)

        // 3. Locked section with unresponsive guest: timeout still completes clean exit without SIGTERM.
        let timedOut = try runScenario("locked-timeout")
        XCTAssertEqual(timedOut.firstStop, .requestedGracefulQuit)
        XCTAssertEqual(timedOut.result.exitCode, 0)
        XCTAssertEqual(timedOut.result.outcome, "quit")
        XCTAssertEqual(timedOut.saveText, "timeout-fallback")
        XCTAssertFalse(timedOut.sawSigterm)

        // 4. Hung locked guest: first Stop delivers AppKit quit; second Stop escalates to SIGTERM.
        let hung = try runScenario("locked-hung", secondClickAfterReady: true)
        XCTAssertEqual(hung.firstStop, .requestedGracefulQuit)
        XCTAssertEqual(hung.secondStop, .sentTerminate)
        XCTAssertEqual(hung.result.exitCode, 0)
        XCTAssertEqual(hung.saveText, "received-appkit-quit")
        XCTAssertTrue(hung.sawSigterm)
    }

    /// Mirrors `Launcher.swift`'s transition from `.regular` settings window to `.prohibited` before
    /// `dmhost` initializes AppKit: Stop must not target the `.prohibited` launcher and must fall back
    /// directly to `SIGTERM`.
    func testStopIgnoresProhibitedLauncherAndFallsBackToSigterm() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-stop-prohibited-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let (game, launcherExe) = try makeStubGameBundle(at: tmp)
        let ready = tmp.appendingPathComponent("ready")
        let term = tmp.appendingPathComponent("sigterm")

        let src = """
        #import <Cocoa/Cocoa.h>
        #include <signal.h>
        #include <stdio.h>
        #include <stdlib.h>
        #include <unistd.h>

        static void on_term(int sig) {
            (void)sig;
            const char *p = getenv("TEST_SIGTERM");
            if (p) { FILE *f = fopen(p, "w"); if (f) { fputs("sigterm\\n", f); fclose(f); } }
            _exit(0);
        }

        int main(void) {
            @autoreleasepool {
                [NSApplication sharedApplication];
                [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
                signal(SIGTERM, on_term);
                const char *r = getenv("TEST_READY");
                if (r) { FILE *f = fopen(r, "w"); if (f) { fputs("ready\\n", f); fclose(f); } }
                for (;;) pause();
            }
            return 0;
        }
        """
        try compileC(src, to: launcherExe, extraFlags: ["-O2", "-fobjc-arc", "-framework", "Cocoa"], ext: "m")

        let launcher = GameLauncher()
        let exited = expectation(description: "prohibited fallback exit")
        let resultBox = LockBox<GameSessionResult?>(nil)
        let opts = LaunchOptions(skipNativeLauncher: false, extraEnv: [
            "TEST_READY": ready.path,
            "TEST_SIGTERM": term.path
        ])
        try launcher.launch(game: game, options: opts) { res in
            resultBox.set(res)
            exited.fulfill()
        }
        XCTAssertTrue(waitForFile(ready, timeout: 8.0), "prohibited launcher did not become ready")

        XCTAssertEqual(launcher.stop(gameID: game.id), .sentTerminate)
        wait(for: [exited], timeout: 5.0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: term.path))
        XCTAssertEqual(resultBox.get()?.exitCode, 0)
    }
}

private final class LockBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var value: T
    init(_ value: T) { self.value = value }
    func get() -> T { lock.withLock { value } }
    func set(_ newValue: T) { lock.withLock { value = newValue } }
    func modify(_ body: (inout T) -> Void) { lock.withLock { body(&value) } }
}
