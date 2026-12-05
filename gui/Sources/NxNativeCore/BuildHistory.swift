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

    /// The config that rebuilds the Mac app at `appURL`: the game's saved settings, written over that app in place
    /// (wherever it has been moved since), or nil when the game was never built from the GUI.
    public func rebuildConfig(titleID: String, appURL: URL) -> BuildJobConfig? {
        guard var config = load(titleID: titleID) else { return nil }
        config.platform = .macApp
        config.outputPath = appURL.path
        return config
    }
}
