import Foundation

/// The build settings each game was last built with from the GUI, by title ID, for its Rebuild button.
/// They are saved as the builder had them (an empty Output or Work Dir stays empty), so Settings' Apps and
/// Builds folders still apply when the game is rebuilt.
public struct BuildHistory: @unchecked Sendable {
    private let defaults: UserDefaults
    static let keyPrefix = "gui.lastBuild."

    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public func save(_ config: BuildJobConfig, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, let data = try? JSONEncoder().encode(config) else { return }
        defaults.set(data, forKey: Self.keyPrefix + tid)
    }

    public func load(titleID: String) -> BuildJobConfig? {
        guard let data = defaults.data(forKey: Self.keyPrefix + titleID.uppercased()) else { return nil }
        return BuildJobConfig.decodeLenient(data)
    }

    /// The build folder the script reported for the game's last build from the GUI (the game event's `build`).
    public func saveBuildFolder(_ path: String, titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty, !path.isEmpty else { return }
        defaults.set(path, forKey: Self.folderPrefix + tid)
    }

    public func clearBuildFolder(titleID: String) {
        let tid = titleID.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !tid.isEmpty else { return }
        defaults.removeObject(forKey: Self.folderPrefix + tid)
    }

    /// The game's build folder when it can be cleaned: it exists, and it is named as the script names one
    /// (`<title ID>_build`). A folder given by hand as Work Dir is never deleted from here: it may hold other files.
    public func cleanableBuildFolder(titleID: String) -> URL? {
        guard let path = defaults.string(forKey: Self.folderPrefix + titleID.uppercased()) else { return nil }
        let url = URL(fileURLWithPath: path)
        var isDir: ObjCBool = false
        guard BuildFolderCleaner.isBuildFolderName(url.lastPathComponent),
              FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue else { return nil }
        return url
    }

    static let folderPrefix = "gui.buildFolder."

    /// The config that rebuilds the Mac app at `appURL`: the game's saved settings, written over that app in place
    /// (wherever it has been moved since), or nil when the game was never built from the GUI.
    public func rebuildConfig(titleID: String, appURL: URL) -> BuildJobConfig? {
        guard var config = load(titleID: titleID) else { return nil }
        config.platform = .macApp
        config.outputPath = appURL.path
        return config
    }
}
