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

/// A build folder that is eligible for cleanup, paired with the build configuration that produced it.
public struct CleanableBuildTarget: Equatable, Sendable {
    public let folder: URL
    public let config: BuildJobConfig?

    public init(folder: URL, config: BuildJobConfig?) {
        self.folder = folder
        self.config = config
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
    static let folderConfigPrefix = "gui.buildFolderConfig."
    public static let fileName = "last_build.json"
    private static let buildFolderKey = "buildFolder"
    private static let buildFolderConfigKey = "buildFolderConfig"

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

    /// Records a completed build in one operation: Mac builds update the saved Mac rebuild recipe and cleanup record;
    /// iOS builds keep any existing Mac rebuild recipe intact while updating or clearing the latest cleanup folder
    /// together with the iOS configuration that produced it.
    public func recordCompletedBuild(_ config: BuildJobConfig, buildFolder: String?, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return }
        let trimmedFolder = buildFolder?.trimmingCharacters(in: .whitespacesAndNewlines)
        let folder = (trimmedFolder?.isEmpty == false) ? trimmedFolder : nil

        if config.platform == .macApp {
            guard let configData = try? JSONEncoder().encode(config) else { return }
            defaults.set(configData, forKey: Self.keyPrefix + tid)
            defaults.removeObject(forKey: Self.folderConfigPrefix + tid)
            if let folder {
                defaults.set(folder, forKey: Self.folderPrefix + tid)
            } else {
                defaults.removeObject(forKey: Self.folderPrefix + tid)
            }
            guard var dict = Self.jsonDict(from: configData) else { return }
            if let folder {
                dict[Self.buildFolderKey] = folder
            }
            writeSharedDict(dict, titleID: tid)
            return
        }

        // iOS build: preserve Mac recipe; update or invalidate cleanup ownership with the iOS config.
        let existingMac = load(titleID: tid)
        if let folder {
            defaults.set(folder, forKey: Self.folderPrefix + tid)
            if let iosData = try? JSONEncoder().encode(config) {
                defaults.set(iosData, forKey: Self.folderConfigPrefix + tid)
            }
        } else {
            defaults.removeObject(forKey: Self.folderPrefix + tid)
            defaults.removeObject(forKey: Self.folderConfigPrefix + tid)
        }

        var dict: [String: Any]
        if let existingMac, let macData = try? JSONEncoder().encode(existingMac), let macDict = Self.jsonDict(from: macData) {
            dict = macDict
        } else {
            dict = [:]
        }
        if let folder {
            dict[Self.buildFolderKey] = folder
            if let iosData = try? JSONEncoder().encode(config), let iosDict = Self.jsonDict(from: iosData) {
                dict[Self.buildFolderConfigKey] = iosDict
            }
        }
        writeSharedDict(dict, titleID: tid)
    }

    public func save(_ config: BuildJobConfig, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, config.platform == .macApp, let data = try? JSONEncoder().encode(config) else { return }
        defaults.set(data, forKey: Self.keyPrefix + tid)
        writeSharedFile(configData: data, titleID: tid)
    }

    /// Updates `iconPath` in the saved Mac build recipe for `titleID`, if one exists,
    /// preserving its `buildFolder` and all other saved build settings.
    public func updateSavedIconPath(_ iconPath: String, titleID: String) {
        guard var saved = load(titleID: titleID) else { return }
        saved.iconPath = iconPath
        save(saved, titleID: titleID)
    }

    /// Loads the saved Mac rebuild recipe for `titleID`, ignoring legacy or current iOS-only records.
    public func load(titleID: String) -> BuildJobConfig? {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return nil }
        if let url = lastBuildURL(titleID: tid),
           let data = try? Data(contentsOf: url),
           let config = BuildJobConfig.decodeLenient(data),
           config.platform == .macApp,
           !config.inputPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return config
        }
        guard let data = defaults.data(forKey: Self.keyPrefix + tid),
              let config = BuildJobConfig.decodeLenient(data),
              config.platform == .macApp,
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
        defaults.removeObject(forKey: Self.folderConfigPrefix + tid)
        updateSharedBuildFolder(path, titleID: tid)
    }

    public func clearBuildFolder(titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return }
        defaults.removeObject(forKey: Self.folderPrefix + tid)
        defaults.removeObject(forKey: Self.folderConfigPrefix + tid)
        updateSharedBuildFolder(nil, titleID: tid)
    }

    /// The game's cleanable build folder paired with the config that produced it: exists, is authorized by the
    /// current record (falling back to legacy `UserDefaults` only when no shared `last_build.json` exists), and
    /// passes `BuildFolderCleaner` live-workspace and saved-mode checks.
    public func cleanableBuildTarget(titleID: String) -> CleanableBuildTarget? {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return nil }
        let path: String?
        let cleanupConfig: BuildJobConfig?
        switch readSharedBuildFolderRecord(titleID: tid) {
        case .present(let folder, let config):
            path = folder
            cleanupConfig = config
        case .noRecord:
            path = defaults.string(forKey: Self.folderPrefix + tid)
            if let data = defaults.data(forKey: Self.folderConfigPrefix + tid) {
                cleanupConfig = BuildJobConfig.decodeLenient(data)
            } else if let data = defaults.data(forKey: Self.keyPrefix + tid) {
                cleanupConfig = BuildJobConfig.decodeLenient(data)
            } else {
                cleanupConfig = nil
            }
        }
        guard let path, !path.isEmpty else { return nil }
        let url = URL(fileURLWithPath: path)
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue,
              BuildFolderCleaner.isCleanable(url, savedConfig: cleanupConfig) else {
            return nil
        }
        return CleanableBuildTarget(folder: url, config: cleanupConfig)
    }

    /// The game's build folder when it can be cleaned.
    public func cleanableBuildFolder(titleID: String) -> URL? {
        cleanableBuildTarget(titleID: titleID)?.folder
    }

    /// Derives an in-place Mac rebuild config from an already-loaded saved config.
    public static func rebuildConfig(
        from saved: BuildJobConfig,
        appURL: URL,
        fallbackKeysPath: String = "",
        managedCustomIconURL: URL? = nil
    ) -> BuildJobConfig {
        var config = saved
        config.platform = .macApp
        config.outputPath = appURL.path
        let savedKeys = config.keysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallbackKeys = fallbackKeysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if savedKeys.isEmpty && !fallbackKeys.isEmpty && config.likelyRequiresKeys {
            config.keysPath = fallbackKeys
        }
        if let managedCustomIconURL {
            let savedIcon = config.iconPath.trimmingCharacters(in: .whitespacesAndNewlines)
            if !savedIcon.isEmpty,
               URL(fileURLWithPath: savedIcon).standardizedFileURL == managedCustomIconURL.standardizedFileURL,
               !FileManager.default.isReadableFile(atPath: managedCustomIconURL.path) {
                config.iconPath = ""
            }
        }
        return config
    }

    /// The config that rebuilds the Mac app at `appURL`: the game's saved settings, written over that app in place
    /// (wherever it has been moved since), or nil when no saved settings exist.
    public func rebuildConfig(titleID: String, appURL: URL, fallbackKeysPath: String = "") -> BuildJobConfig? {
        guard let saved = load(titleID: titleID) else { return nil }
        return Self.rebuildConfig(from: saved, appURL: appURL, fallbackKeysPath: fallbackKeysPath)
    }

    private enum SharedBuildFolderRecord {
        case noRecord
        case present(folder: String?, config: BuildJobConfig?)
    }

    private static func jsonDict(from data: Data) -> [String: Any]? {
        try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    private static func decodeConfig(from dict: [String: Any]) -> BuildJobConfig? {
        guard let data = try? JSONSerialization.data(withJSONObject: dict) else { return nil }
        return BuildJobConfig.decodeLenient(data)
    }

    private func writeSharedDict(_ dict: [String: Any], titleID: String) {
        guard let url = lastBuildURL(titleID: titleID),
              let out = try? JSONSerialization.data(withJSONObject: dict, options: [.prettyPrinted, .sortedKeys]) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? out.write(to: url, options: .atomic)
    }

    private func writeSharedFile(configData: Data, titleID: String) {
        guard var dict = Self.jsonDict(from: configData) else { return }
        let existingFolder: String?
        var existingFolderConfigDict: [String: Any]?
        if let url = lastBuildURL(titleID: titleID),
           let data = try? Data(contentsOf: url),
           let existing = Self.jsonDict(from: data) {
            existingFolder = (existing[Self.buildFolderKey] as? String).flatMap { $0.isEmpty ? nil : $0 }
            existingFolderConfigDict = existing[Self.buildFolderConfigKey] as? [String: Any]
        } else {
            existingFolder = defaults.string(forKey: Self.folderPrefix + titleID)
        }
        if let existingFolder, !existingFolder.isEmpty {
            dict[Self.buildFolderKey] = existingFolder
            if let existingFolderConfigDict {
                dict[Self.buildFolderConfigKey] = existingFolderConfigDict
            }
        }
        writeSharedDict(dict, titleID: titleID)
    }

    private func readSharedBuildFolderRecord(titleID: String) -> SharedBuildFolderRecord {
        guard let url = lastBuildURL(titleID: titleID),
              let data = try? Data(contentsOf: url),
              let dict = Self.jsonDict(from: data) else {
            return .noRecord
        }
        guard let folder = dict[Self.buildFolderKey] as? String, !folder.isEmpty else {
            return .present(folder: nil, config: nil)
        }
        let config: BuildJobConfig?
        if let folderConfigDict = dict[Self.buildFolderConfigKey] as? [String: Any] {
            config = Self.decodeConfig(from: folderConfigDict)
        } else {
            config = Self.decodeConfig(from: dict)
        }
        return .present(folder: folder, config: config)
    }

    private func updateSharedBuildFolder(_ path: String?, titleID: String) {
        guard let url = lastBuildURL(titleID: titleID),
              let data = try? Data(contentsOf: url),
              var dict = Self.jsonDict(from: data) else { return }
        if let path, !path.isEmpty {
            dict[Self.buildFolderKey] = path
        } else {
            dict.removeValue(forKey: Self.buildFolderKey)
        }
        dict.removeValue(forKey: Self.buildFolderConfigKey)
        writeSharedDict(dict, titleID: titleID)
    }
}
