import Foundation

public enum BuildExitStatus: Sendable, Equatable {
    case succeeded
    case failed(code: Int32, lastError: String?)
    case invalidArguments(code: Int32)
    case cancelled(code: Int32)

    public var isSuccess: Bool {
        if case .succeeded = self { return true }
        return false
    }

    public var summary: String {
        switch self {
        case .succeeded:
            return "Build finished successfully."
        case .failed(let code, let lastError):
            if let lastError, !lastError.isEmpty {
                return lastError
            }
            return "Build failed (exit code \(code))."
        case .invalidArguments(let code):
            return "Invalid build arguments (exit code \(code))."
        case .cancelled:
            return "Build cancelled."
        }
    }
}

/// Runs `scripts/build_ipa_from_nsp.py --progress json`, streaming structured events and stderr lines,
/// and supports graceful SIGTERM cancellation per `docs/frontends.md`.
public final class BuildRunner: @unchecked Sendable {
    public struct Callbacks: Sendable {
        public var onEvent: @Sendable (BuildEvent) -> Void
        public var onStderrLine: @Sendable (String) -> Void
        public var onRawStdoutLine: @Sendable (String) -> Void
        public var onComplete: @Sendable (BuildExitStatus) -> Void

        public init(
            onEvent: @escaping @Sendable (BuildEvent) -> Void,
            onStderrLine: @escaping @Sendable (String) -> Void,
            onRawStdoutLine: @escaping @Sendable (String) -> Void = { _ in },
            onComplete: @escaping @Sendable (BuildExitStatus) -> Void
        ) {
            self.onEvent = onEvent
            self.onStderrLine = onStderrLine
            self.onRawStdoutLine = onRawStdoutLine
            self.onComplete = onComplete
        }
    }

    private let lock = NSLock()
    private var process: Process?
    private var cancelledByUser = false
    private var lastRedError: String?

    public init() {}

    public func start(
        pythonExecutable: String,
        repoRoot: URL,
        config: BuildJobConfig,
        expectedTitleID: String? = nil,
        extraEnv: [String: String] = [:],
        callbacks: Callbacks
    ) throws {
        let scriptPath = repoRoot.appendingPathComponent("scripts/build_ipa_from_nsp.py").path
        let args = config.buildArguments(scriptPath: scriptPath, expectedTitleID: expectedTitleID)

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonExecutable)
        proc.arguments = args
        proc.currentDirectoryURL = repoRoot

        var env = ProcessInfo.processInfo.environment
        // Ensure Homebrew tools (xcodegen, zstd, glslang) are discoverable even when launched from Finder.
        let brewPaths = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin"]
        let currentPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        let missingBrew = brewPaths.filter { !currentPath.split(separator: ":").contains(Substring($0)) }
        if !missingBrew.isEmpty {
            env["PATH"] = (missingBrew + [currentPath]).joined(separator: ":")
        }
        env["PYTHONUNBUFFERED"] = "1"
        for (k, v) in extraEnv { env[k] = v }
        proc.environment = env

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        proc.standardOutput = stdoutPipe
        proc.standardError = stderrPipe
        proc.standardInput = FileHandle.nullDevice

        lock.withLock {
            self.process = proc
            self.cancelledByUser = false
            self.lastRedError = nil
        }

        let deliveryQueue = DispatchQueue(label: "org.nxnative.BuildRunner.delivery")
        let streamsDone = DispatchGroup()
        let stdoutReader = LineAccumulator()
        let stderrReader = LineAccumulator()

        // Enter before proc.run() so terminationHandler cannot fire onComplete before both readers finish EOF drain.
        streamsDone.enter()
        streamsDone.enter()

        proc.terminationHandler = { finished in
            let code = finished.terminationStatus
            streamsDone.notify(queue: deliveryQueue) {
                let (wasCancelled, redError): (Bool, String?) = self.lock.withLock {
                    self.process = nil
                    return (self.cancelledByUser, self.lastRedError)
                }

                let status: BuildExitStatus
                if code == 0 {
                    status = .succeeded
                } else if wasCancelled || code == 143 || code == 130 || code == 129 {
                    status = .cancelled(code: code)
                } else if code == 2 {
                    status = .invalidArguments(code: code)
                } else {
                    status = .failed(code: code, lastError: redError)
                }
                callbacks.onComplete(status)
            }
        }

        do {
            try proc.run()
        } catch {
            lock.withLock {
                self.process = nil
            }
            streamsDone.leave()
            streamsDone.leave()
            throw error
        }

        // Close parent write ends so readers observe EOF as soon as the child exits.
        try? stdoutPipe.fileHandleForWriting.close()
        try? stderrPipe.fileHandleForWriting.close()

        DispatchQueue.global(qos: .userInitiated).async {
            defer {
                try? stdoutPipe.fileHandleForReading.close()
                streamsDone.leave()
            }
            while true {
                let data = stdoutPipe.fileHandleForReading.availableData
                if data.isEmpty { break }
                let lines = stdoutReader.append(data)
                if !lines.isEmpty {
                    deliveryQueue.sync {
                        for line in lines {
                            self.dispatchStdoutLine(line, callbacks: callbacks)
                        }
                    }
                }
            }
            let tail = stdoutReader.flush()
            if !tail.isEmpty {
                deliveryQueue.sync {
                    self.dispatchStdoutLine(tail, callbacks: callbacks)
                }
            }
        }

        DispatchQueue.global(qos: .userInitiated).async {
            defer {
                try? stderrPipe.fileHandleForReading.close()
                streamsDone.leave()
            }
            while true {
                let data = stderrPipe.fileHandleForReading.availableData
                if data.isEmpty { break }
                let lines = stderrReader.append(data)
                if !lines.isEmpty {
                    deliveryQueue.sync {
                        for line in lines {
                            callbacks.onStderrLine(line)
                        }
                    }
                }
            }
            let tail = stderrReader.flush()
            if !tail.isEmpty {
                deliveryQueue.sync {
                    callbacks.onStderrLine(tail)
                }
            }
        }
    }

    /// Sends SIGTERM to the build script. Per `docs/frontends.md`, the script forwards SIGTERM
    /// to its running child tools and force-kills stragglers after 5 seconds.
    public func cancel() {
        let proc: Process? = lock.withLock {
            cancelledByUser = true
            return process
        }
        guard let proc, proc.isRunning else { return }
        proc.terminate()
    }

    private func dispatchStdoutLine(_ line: String, callbacks: Callbacks) {
        if let event = BuildEvent.parse(line: line) {
            if case .say(let info) = event, info.isError {
                lock.withLock {
                    lastRedError = info.message
                }
            }
            callbacks.onEvent(event)
        } else {
            callbacks.onRawStdoutLine(line)
        }
    }
}

private final class LineAccumulator: @unchecked Sendable {
    private let lock = NSLock()
    private var buffer = Data()

    func append(_ data: Data) -> [String] {
        lock.withLock {
            buffer.append(data)
            var lines: [String] = []
            while let newlineIndex = buffer.firstIndex(of: 0x0A) {
                let lineData = buffer[..<newlineIndex]
                buffer.removeSubrange(...newlineIndex)
                var text = String(decoding: lineData, as: UTF8.self)
                if text.hasSuffix("\r") { text.removeLast() }
                lines.append(text)
            }
            return lines
        }
    }

    func flush() -> String {
        lock.withLock {
            guard !buffer.isEmpty else { return "" }
            let text = String(decoding: buffer, as: UTF8.self)
            buffer.removeAll()
            return text.trimmingCharacters(in: CharacterSet(charactersIn: "\r\n"))
        }
    }
}
