import Foundation

/// One build waiting its turn: the builder's settings as they were when it was added, or a game's Rebuild.
public struct QueuedBuild: Identifiable, Equatable, Sendable {
    public let id: UUID
    /// What the queue shows: the game's name for a Rebuild, the input's name for a build from the builder.
    public let title: String
    public let config: BuildJobConfig
    /// What is saved for the game's Rebuild button when the build succeeds (nil: `config` itself).
    public let remember: BuildJobConfig?
    /// The app a Rebuild writes over, in place; nil for a build from the builder.
    public let appPath: String?
    /// Expected 16-hex title ID for an in-place rebuild (`--expect-title-id`); never persisted in build history.
    public let expectedTitleID: String?

    public init(
        id: UUID = UUID(),
        title: String,
        config: BuildJobConfig,
        remember: BuildJobConfig? = nil,
        appPath: String? = nil,
        expectedTitleID: String? = nil
    ) {
        self.id = id
        self.title = title
        self.config = config
        self.remember = remember
        self.appPath = appPath
        self.expectedTitleID = expectedTitleID
    }

    private static let packageExtensions: Set<String> = ["nup", "nsp", "xci", "nsz", "xcz"]

    /// A build from the builder, named after its input (the .nup file or the NSP folder).
    public static func fromBuilder(_ config: BuildJobConfig) -> QueuedBuild {
        let input = config.inputPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !input.isEmpty else { return QueuedBuild(title: "Build", config: config) }
        let url = URL(fileURLWithPath: input)
        let ext = url.pathExtension.lowercased()
        let name = packageExtensions.contains(ext) ? url.deletingPathExtension().lastPathComponent : url.lastPathComponent
        return QueuedBuild(title: name.isEmpty ? "Build" : name, config: config)
    }

    /// Standardized `.app` bundle path when `raw` names a macOS app bundle (ignoring whitespace, `~`, and trailing `/`).
    public static func normalizedAppBundlePath(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let expanded = (trimmed as NSString).expandingTildeInPath
        let url = URL(fileURLWithPath: expanded).standardizedFileURL
        guard url.pathExtension.lowercased() == "app" else { return nil }
        return url.path
    }

    /// Standardized `.app` bundle path targeted by this job when known ahead of time:
    /// an in-place Rebuild's `appPath`, or a macOS builder job with an explicit `.app` output path.
    public var targetAppPath: String? {
        if let appPath {
            let trimmed = appPath.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return nil }
            let expanded = (trimmed as NSString).expandingTildeInPath
            return URL(fileURLWithPath: expanded).standardizedFileURL.path
        }
        guard config.platform == .macApp else { return nil }
        return Self.normalizedAppBundlePath(config.outputPath)
    }

    /// Returns the matching standardized `.app` path if this job (or its late-resolved `detectedOutPath`)
    /// targets a currently running app bundle.
    public func targetsRunningApp(runningPaths: Set<String>, detectedOutPath: String? = nil) -> String? {
        guard !runningPaths.isEmpty else { return nil }
        let normalizedRunning = Set(runningPaths.compactMap { raw -> String? in
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return nil }
            let expanded = (trimmed as NSString).expandingTildeInPath
            return URL(fileURLWithPath: expanded).standardizedFileURL.path
        })
        if let known = targetAppPath, normalizedRunning.contains(known) {
            return known
        }
        if config.platform == .macApp,
           let detected = Self.normalizedAppBundlePath(detectedOutPath),
           normalizedRunning.contains(detected) {
            return detected
        }
        return nil
    }

    /// Two jobs that would do the same work: the same app rebuilt, or the same input built to the same place.
    var sameWorkKey: String {
        if let appPath { return "app\u{0}" + appPath }
        let c = config
        let trim: (String) -> String = { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        let output = trim(c.outputPath)
        var parts = ["build", trim(c.inputPath), output, trim(c.workDir), c.platform.rawValue, trim(c.titleID), c.program.map(String.init) ?? "", trim(c.packageVersion)]
        if c.platform == .macApp && Self.usesImplicitMacProductName(outputPath: output) {
            parts.append(Self.normalizedMacAppName(c.appName))
        }
        return parts.joined(separator: "\u{0}")
    }

    /// Matches `out_target` in `scripts/build_ipa_from_nsp.py`: empty output or a non-`.app` directory path
    /// derives the `.app` filename from `--app-name` / `mac_app_name`.
    private static func usesImplicitMacProductName(outputPath: String) -> Bool {
        if outputPath.isEmpty { return true }
        let expanded = (outputPath as NSString).expandingTildeInPath
        if URL(fileURLWithPath: expanded).pathExtension.lowercased() == "app" {
            return false
        }
        if outputPath.hasSuffix("/") { return true }
        var isDir: ObjCBool = false
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    /// Matches `mac_app_name` in `scripts/build_ipa_from_nsp.py`, keeping an empty requested name distinct
    /// as the default-name identity (`""`, since `--app-name` is omitted when blank).
    private static func normalizedMacAppName(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let replaced = trimmed.replacingOccurrences(of: #"\s*[:/]\s*"#, with: " - ", options: .regularExpression)
        let stripped = replaced.trimmingCharacters(in: CharacterSet(charactersIn: " .-"))
        return stripped.isEmpty ? "nxnative" : stripped
    }
}

/// How a queued build ended, for the session's list of finished builds.
public struct FinishedBuild: Identifiable, Equatable, Sendable {
    public let id: UUID
    public let title: String
    public let succeeded: Bool
    public let summary: String

    public init(id: UUID = UUID(), title: String, succeeded: Bool, summary: String) {
        self.id = id
        self.title = title
        self.succeeded = succeeded
        self.summary = summary
    }
}

/// The builds waiting behind the running one, first in, first out. The script runs one build at a time.
public struct BuildQueue: Equatable, Sendable {
    public private(set) var pending: [QueuedBuild] = []

    public init() {}

    public var isEmpty: Bool { pending.isEmpty }

    /// Whether `job`'s work is already waiting or matches `running`.
    public func containsSameWork(as job: QueuedBuild, running: QueuedBuild? = nil) -> Bool {
        let key = job.sameWorkKey
        return running?.sameWorkKey == key || pending.contains { $0.sameWorkKey == key }
    }

    /// Adds `job` unless the same work is already waiting (or is `running`, the job building now). Returns whether it was added.
    @discardableResult
    public mutating func enqueue(_ job: QueuedBuild, running: QueuedBuild? = nil) -> Bool {
        if containsSameWork(as: job, running: running) { return false }
        pending.append(job)
        return true
    }

    public mutating func popNext() -> QueuedBuild? {
        pending.isEmpty ? nil : pending.removeFirst()
    }

    public mutating func remove(id: UUID) {
        pending.removeAll { $0.id == id }
    }

    public mutating func clear() {
        pending.removeAll()
    }

    /// Whether a Rebuild of the app at `appPath` is waiting.
    public func hasRebuild(of appPath: String) -> Bool {
        pending.contains { $0.appPath == appPath }
    }
}
