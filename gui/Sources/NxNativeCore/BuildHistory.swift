import Foundation

/// Result of attempting to queue a single game's Rebuild.
public enum RebuildAttempt: Equatable, Sendable {
    case queued
    case running
    case noSavedBuild
    case missingInput(String)
}

/// Summary of a batch Rebuild (Rebuild Outdated / Rebuild All).
public struct RebuildBatchReport: Equatable, Sendable {
    public let outdatedOnly: Bool
    public let queued: [String]
    public let skippedNoSettings: [String]
    public let skippedMissingInput: [String]
    public let skippedRunning: [String]
    public let skippedAlreadyQueued: [String]

    public init(
        outdatedOnly: Bool,
        queued: [String] = [],
        skippedNoSettings: [String] = [],
        skippedMissingInput: [String] = [],
        skippedRunning: [String] = [],
        skippedAlreadyQueued: [String] = []
    ) {
        self.outdatedOnly = outdatedOnly
        self.queued = queued
        self.skippedNoSettings = skippedNoSettings
        self.skippedMissingInput = skippedMissingInput
        self.skippedRunning = skippedRunning
        self.skippedAlreadyQueued = skippedAlreadyQueued
    }

    public var needsUserNotice: Bool {
        queued.isEmpty || !skippedNoSettings.isEmpty || !skippedMissingInput.isEmpty || !skippedRunning.isEmpty
    }

    public var alertTitle: String {
        if queued.isEmpty {
            return outdatedOnly ? "Nothing to Rebuild" : "Rebuild All"
        }
        return "Queued \(queued.count) Rebuild\(queued.count == 1 ? "" : "s")"
    }

    public var alertMessage: String {
        var lines: [String] = []
        if !queued.isEmpty {
            lines.append("Queued \(queued.count) game\(queued.count == 1 ? "" : "s") to rebuild.")
        }
        if !skippedNoSettings.isEmpty {
            lines.append("Skipped (no saved build settings): \(skippedNoSettings.joined(separator: ", ")). Click Rebuild on each once to choose its source folder.")
        }
        if !skippedMissingInput.isEmpty {
            lines.append("Skipped (source path not found): \(skippedMissingInput.joined(separator: ", ")). Connect the drive or click Rebuild to choose the new location.")
        }
        if !skippedRunning.isEmpty {
            lines.append("Skipped (currently running): \(skippedRunning.joined(separator: ", ")).")
        }
        if lines.isEmpty {
            if !skippedAlreadyQueued.isEmpty {
                return "All matching games are already building or queued."
            }
            return outdatedOnly ? "All games in your library are up to date." : "No games in your library to rebuild."
        }
        return lines.joined(separator: "\n\n")
    }
}

/// The build settings each game was last built with, by title ID, for its Rebuild button and Rebuild All.
/// Shared via `~/Library/Application Support/nxnative/<TITLE_ID>/last_build.json` (written by both
/// `scripts/build_ipa_from_nsp.py --platform mac-app` and the GUI), with `UserDefaults` fallback for earlier GUI builds.
/// Settings are saved as the builder had them (an empty Output or Work Dir stays empty), so Settings' Apps and
/// Builds folders still apply when the game is rebuilt.
public struct BuildHistory: @unchecked Sendable {
    private let defaults: UserDefaults
    private let appSupportRoot: URL?
    static let keyPrefix = "gui.lastBuild."
    static let folderPrefix = "gui.buildFolder."
    public static let fileName = "last_build.json"
    private static let buildFolderKey = "buildFolder"

    public init(defaults: UserDefaults = .standard, appSupportRoot: URL? = nil) {
        self.defaults = defaults
        if let appSupportRoot {
            self.appSupportRoot = appSupportRoot
        } else if defaults === UserDefaults.standard {
            self.appSupportRoot = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Application Support/nxnative", isDirectory: true)
        } else {
            self.appSupportRoot = nil
        }
    }

    public func lastBuildURL(titleID: String) -> URL? {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, let root = appSupportRoot else { return nil }
        return root.appendingPathComponent(tid, isDirectory: true).appendingPathComponent(Self.fileName)
    }

    public func save(_ config: BuildJobConfig, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, let data = try? JSONEncoder().encode(config) else { return }
        defaults.set(data, forKey: Self.keyPrefix + tid)
        writeSharedFile(configData: data, titleID: tid)
    }

    public func load(titleID: String) -> BuildJobConfig? {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return nil }
        if let url = lastBuildURL(titleID: tid),
           let data = try? Data(contentsOf: url),
           let config = BuildJobConfig.decodeLenient(data),
           !config.inputPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return config
        }
        guard let data = defaults.data(forKey: Self.keyPrefix + tid),
              let config = BuildJobConfig.decodeLenient(data),
              !config.inputPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }
        return config
    }

    /// The build folder the script reported for the game's last build (the game event's `build`, or `buildFolder` in `last_build.json`).
    public func saveBuildFolder(_ path: String, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, !path.isEmpty else { return }
        defaults.set(path, forKey: Self.folderPrefix + tid)
        updateSharedBuildFolder(path, titleID: tid)
    }

    public func clearBuildFolder(titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return }
        defaults.removeObject(forKey: Self.folderPrefix + tid)
        updateSharedBuildFolder(nil, titleID: tid)
    }

    /// The game's build folder when it can be cleaned: it exists, is authorized by the current record
    /// (falling back to legacy `UserDefaults` only when no shared `last_build.json` exists), and passes
    /// `BuildFolderCleaner` live-workspace and saved-mode checks.
    public func cleanableBuildFolder(titleID: String) -> URL? {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return nil }
        let path: String?
        switch readSharedBuildFolderRecord(titleID: tid) {
        case .present(let folder):
            path = folder
        case .noRecord:
            path = defaults.string(forKey: Self.folderPrefix + tid)
        }
        guard let path, !path.isEmpty else { return nil }
        let url = URL(fileURLWithPath: path)
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue,
              BuildFolderCleaner.isCleanable(url, savedConfig: load(titleID: tid)) else {
            return nil
        }
        return url
    }

    /// The config that rebuilds the Mac app at `appURL`: the game's saved settings, written over that app in place
    /// (wherever it has been moved since), or nil when no saved settings exist.
    public func rebuildConfig(titleID: String, appURL: URL, fallbackKeysPath: String = "") -> BuildJobConfig? {
        guard var config = load(titleID: titleID) else { return nil }
        config.platform = .macApp
        config.outputPath = appURL.path
        let savedKeys = config.keysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallbackKeys = fallbackKeysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if savedKeys.isEmpty && !fallbackKeys.isEmpty && config.likelyRequiresKeys {
            config.keysPath = fallbackKeys
        }
        return config
    }

    private enum SharedBuildFolderRecord {
        case noRecord
        case present(String?)
    }

    private func writeSharedFile(configData: Data, titleID: String) {
        guard let url = lastBuildURL(titleID: titleID),
              var dict = try? JSONSerialization.jsonObject(with: configData) as? [String: Any] else { return }
        let existingFolder: String?
        switch readSharedBuildFolderRecord(titleID: titleID) {
        case .present(let folder):
            existingFolder = folder
        case .noRecord:
            existingFolder = defaults.string(forKey: Self.folderPrefix + titleID)
        }
        if let existingFolder, !existingFolder.isEmpty {
            dict[Self.buildFolderKey] = existingFolder
        }
        guard let out = try? JSONSerialization.data(withJSONObject: dict, options: [.prettyPrinted, .sortedKeys]) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? out.write(to: url, options: .atomic)
    }

    private func readSharedBuildFolderRecord(titleID: String) -> SharedBuildFolderRecord {
        guard let url = lastBuildURL(titleID: titleID),
              let data = try? Data(contentsOf: url),
              let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return .noRecord
        }
        if let folder = dict[Self.buildFolderKey] as? String, !folder.isEmpty {
            return .present(folder)
        }
        return .present(nil)
    }

    private func updateSharedBuildFolder(_ path: String?, titleID: String) {
        guard let url = lastBuildURL(titleID: titleID),
              let data = try? Data(contentsOf: url),
              var dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        if let path, !path.isEmpty {
            dict[Self.buildFolderKey] = path
        } else {
            dict.removeValue(forKey: Self.buildFolderKey)
        }
        guard let out = try? JSONSerialization.data(withJSONObject: dict, options: [.prettyPrinted, .sortedKeys]) else { return }
        try? out.write(to: url, options: .atomic)
    }
}
