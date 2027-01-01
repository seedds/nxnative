import AppKit
import Darwin
import Foundation

/// Session lifecycle events written to `DM_EVENTS` per `docs/frontends.md` ("Session events").
public struct SessionEvent: Sendable, Equatable {
    public let schema: Int
    public let event: String           // "start" or "end"
    public let timestamp: Double
    public let pid: Int32
    public let titleID: String?
    public let version: String?
    public let commit: String?
    public let chain: String?
    public let outcome: String?        // "quit", "crash", "gpu_lost", "boot_failed"
    public let signal: Int32?
    public let exitCode: Int32?

    public static func parse(line: String) -> SessionEvent? {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let ev = obj["ev"] as? String else { return nil }
        return SessionEvent(
            schema: (obj["schema"] as? NSNumber)?.intValue ?? 1,
            event: ev,
            timestamp: (obj["t"] as? NSNumber)?.doubleValue ?? 0,
            pid: (obj["pid"] as? NSNumber)?.int32Value ?? 0,
            titleID: obj["title_id"] as? String,
            version: obj["version"] as? String,
            commit: obj["commit"] as? String,
            chain: obj["chain"] as? String,
            outcome: obj["outcome"] as? String,
            signal: (obj["sig"] as? NSNumber)?.int32Value,
            exitCode: (obj["exit_code"] as? NSNumber)?.int32Value
        )
    }

    public static func parseFile(at url: URL) -> [SessionEvent] {
        guard let content = try? String(contentsOf: url, encoding: .utf8) else { return [] }
        return content
            .split(whereSeparator: \.isNewline)
            .compactMap { SessionEvent.parse(line: String($0)) }
    }
}

public struct LaunchOptions: Sendable, Equatable {
    public var skipNativeLauncher: Bool = true
    public var extraEnv: [String: String] = [:]

    public init(skipNativeLauncher: Bool = true, extraEnv: [String: String] = [:]) {
        self.skipNativeLauncher = skipNativeLauncher
        self.extraEnv = extraEnv
    }
}

public struct GameSessionResult: Sendable, Equatable {
    public let gameID: String
    public let exitCode: Int32
    public let outcome: String
    public let durationSeconds: Double
    public let events: [SessionEvent]

    public var humanSummary: String {
        switch outcome {
        case "quit":
            return "Exited cleanly"
        case "gpu_lost":
            return "Stopped: macOS revoked GPU access (exit 70)"
        case "boot_failed":
            return "Boot failed (check game log)"
        case "crash":
            return "Crashed (exit \(exitCode))"
        default:
            return exitCode == 0 ? "Exited cleanly" : "Exited with status \(exitCode)"
        }
    }
}

public enum StopDisposition: Sendable, Equatable {
    /// No running process was tracked for this game ID.
    case notRunning
    /// Sent a macOS AppKit quit request (`kAEQuitApplication`) so `DmAppDelegate` can deliver
    /// `AppletMessage 4` (`ExitRequest`) and let the game flush pending saves before exiting.
    case requestedGracefulQuit
    /// Sent immediate `SIGTERM` (`Process.terminate()`) as a fallback or second-click force stop.
    case sentTerminate
}

/// Launches built Mac `.app` games directly via `Contents/MacOS/<executable>` so the GUI can pass
/// `DM_LAUNCHER=0`, `DM_EVENTS`, temporary launch overrides, and track running processes + stop them cleanly.
public final class GameLauncher: @unchecked Sendable {
    public typealias GracefulQuitHandler = @Sendable (_ launcherPID: pid_t) -> Bool

    private let lock = NSLock()
    private var runningProcesses: [String: Process] = [:]
    private var gracefulStopRequested: Set<String> = []
    private let requestGracefulQuit: GracefulQuitHandler

    public init(requestGracefulQuit: @escaping GracefulQuitHandler = GameLauncher.requestAppKitQuit) {
        self.requestGracefulQuit = requestGracefulQuit
    }

    /// Direct child PIDs of `parentPID` via `proc_listchildpids`.
    public static func childPIDs(of parentPID: pid_t) -> [pid_t] {
        guard parentPID > 0 else { return [] }
        let estimate = Int(proc_listchildpids(parentPID, nil, 0))
        let capacity = max(estimate, 16)
        var pids = [pid_t](repeating: 0, count: capacity)
        let count = pids.withUnsafeMutableBytes { raw in
            Int(proc_listchildpids(parentPID, raw.baseAddress, Int32(raw.count)))
        }
        guard count > 0 else { return [] }
        return Array(pids.prefix(min(count, pids.count))).filter { $0 > 0 }
    }

    /// Requests a normal macOS AppKit quit (`kAEQuitApplication`) on the spawned `dmhost` child first
    /// (preserving PID across `oe::ExecuteProgram`'s `execve`), or on `launcher` itself while it is
    /// still presenting its regular settings window (`Launcher.swift` switches to `.prohibited` before
    /// spawning `dmhost`, so a blocked `waitpid` launcher is never targeted).
    public static func requestAppKitQuit(launcherPID: pid_t) -> Bool {
        let candidatePIDs = childPIDs(of: launcherPID) + [launcherPID]
        for pid in candidatePIDs {
            guard let app = NSRunningApplication(processIdentifier: pid),
                  !app.isTerminated,
                  app.activationPolicy == .regular else {
                continue
            }
            if app.terminate() {
                return true
            }
        }
        return false
    }

    public func isRunning(gameID: String) -> Bool {
        lock.withLock { runningProcesses[gameID]?.isRunning == true }
    }

    public func launch(
        game: GameBundle,
        options: LaunchOptions = LaunchOptions(),
        onExit: @escaping @Sendable (GameSessionResult) -> Void
    ) throws {
        guard FileManager.default.isExecutableFile(atPath: game.executableURL.path) else {
            throw NSError(
                domain: "NxNativeCore.GameLauncher",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "App executable not found or not executable: \(game.executableURL.path)"]
            )
        }

        let eventsDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-gui-events", isDirectory: true)
        try? FileManager.default.createDirectory(at: eventsDir, withIntermediateDirectories: true)
        let eventsFile = eventsDir.appendingPathComponent("\(game.titleID)-\(UUID().uuidString).ndjson")

        let proc = Process()
        proc.executableURL = game.executableURL
        if options.skipNativeLauncher {
            proc.arguments = ["--no-launcher"]
        }

        var env = ProcessInfo.processInfo.environment
        if options.skipNativeLauncher {
            env["DM_LAUNCHER"] = "0"
        }
        env["DM_EVENTS"] = eventsFile.path
        for (k, v) in options.extraEnv {
            env[k] = v
        }
        proc.environment = env

        let startTime = Date()
        let gameID = game.id

        proc.terminationHandler = { [weak self] finished in
            self?.lock.withLock {
                if self?.runningProcesses[gameID] === finished {
                    _ = self?.runningProcesses.removeValue(forKey: gameID)
                    self?.gracefulStopRequested.remove(gameID)
                }
            }
            let events = SessionEvent.parseFile(at: eventsFile)
            try? FileManager.default.removeItem(at: eventsFile)

            let code = finished.terminationStatus
            let endEvent = events.last(where: { $0.event == "end" })
            let outcome: String
            if let recorded = endEvent?.outcome {
                outcome = recorded
            } else if code == 0 {
                outcome = "quit"
            } else if code == 70 {
                outcome = "gpu_lost"
            } else if code == 134 || finished.terminationReason == .uncaughtSignal {
                outcome = "crash"
            } else {
                outcome = "exit_\(code)"
            }

            let result = GameSessionResult(
                gameID: gameID,
                exitCode: code,
                outcome: outcome,
                durationSeconds: Date().timeIntervalSince(startTime),
                events: events
            )
            onExit(result)
        }

        try proc.run()
        lock.withLock {
            runningProcesses[gameID] = proc
            gracefulStopRequested.remove(gameID)
        }
    }

    @discardableResult
    public func stop(gameID: String) -> StopDisposition {
        let snapshot: (proc: Process, alreadyRequestedGraceful: Bool)? = lock.withLock {
            guard let proc = runningProcesses[gameID], proc.isRunning else { return nil }
            return (proc, gracefulStopRequested.contains(gameID))
        }
        guard let snapshot else { return .notRunning }
        if !snapshot.alreadyRequestedGraceful, requestGracefulQuit(snapshot.proc.processIdentifier) {
            lock.withLock {
                if runningProcesses[gameID] === snapshot.proc {
                    gracefulStopRequested.insert(gameID)
                }
            }
            return .requestedGracefulQuit
        }
        snapshot.proc.terminate()
        return .sentTerminate
    }
}
