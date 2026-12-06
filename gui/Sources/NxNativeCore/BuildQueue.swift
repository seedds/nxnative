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

    public init(id: UUID = UUID(), title: String, config: BuildJobConfig, remember: BuildJobConfig? = nil, appPath: String? = nil) {
        self.id = id
        self.title = title
        self.config = config
        self.remember = remember
        self.appPath = appPath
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

    /// Two jobs that would do the same work: the same app rebuilt, or the same input built to the same place.
    var sameWorkKey: String {
        if let appPath { return "app\u{0}" + appPath }
        let c = config
        let trim: (String) -> String = { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        return ["build", trim(c.inputPath), trim(c.outputPath), trim(c.workDir), c.platform.rawValue, trim(c.titleID), trim(c.packageVersion)].joined(separator: "\u{0}")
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
