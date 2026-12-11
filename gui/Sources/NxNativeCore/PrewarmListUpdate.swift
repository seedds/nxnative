import Foundation

/// The community prewarm list update of a built Mac app, run by the app itself without its window or the game
/// (`<launcher> --update-prewarm`, docs/frontends.md, Starting a game): the same download, check and place as the
/// settings window's "Update prewarm list" button, so the GUI keeps no copy of that code.
public enum PrewarmListUpdate: Equatable, Sendable {
    case updated(pipelines: Int)
    case upToDate(pipelines: Int)
    case notFound
    case unavailable
    case failed(String)

    public var summary: String {
        switch self {
        case .updated(let n): return "Updated (\(n.formatted()) pipelines). New pipelines prepare on next launch."
        case .upToDate(let n): return n > 0 ? "Already up to date (\(n.formatted()) pipelines)." : "Already up to date."
        case .notFound: return "No online prewarm list for this game yet."
        case .unavailable: return "This app has no prewarm list to update."
        case .failed(let message): return "Update failed: \(message)"
        }
    }

    /// Resolves the community prewarm manifest path beside the effective `DM_SAVE`, anchoring relative overrides to `game.applicationSupportURL`.
    public static func manifestURL(
        for game: GameBundle,
        envOverrides: [String: String] = [:],
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL {
        let rawOverride: String?
        if let inherited = environment["DM_SAVE"], !inherited.isEmpty {
            rawOverride = inherited
        } else if let customSave = envOverrides["DM_SAVE"], !customSave.isEmpty {
            rawOverride = customSave
        } else {
            rawOverride = nil
        }
        let saveURL = SaveAndLogInspector.resolveSaveURL(
            rawOverride: rawOverride,
            defaultSaveURL: game.saveURL,
            applicationSupportURL: game.applicationSupportURL
        )
        return saveURL.deletingLastPathComponent().appendingPathComponent("pso_manifest.tsv.gz")
    }

    /// Summary of an already-downloaded community prewarm list beside the game's save, matching `PrewarmManifestUpdate.installedSummary`.
    public static func installedSummary(
        for game: GameBundle,
        envOverrides: [String: String] = [:],
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> String? {
        let manifestURL = manifestURL(for: game, envOverrides: envOverrides, environment: environment)
        guard FileManager.default.fileExists(atPath: manifestURL.path) else { return nil }
        let count = game.preferences.prewarmManifestRows
        return count > 0 ? "Downloaded list active (\(count.formatted()) pipelines)." : "Downloaded prewarm list active."
    }

    /// The launcher's JSON line: {"result": ..., "pipelines": N, "message": "..."}.
    public static func parse(_ output: String) -> PrewarmListUpdate {
        let line = output.split(whereSeparator: \.isNewline).last.map(String.init) ?? ""
        guard let data = line.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let result = obj["result"] as? String else {
            return .failed(line.isEmpty ? "the app printed no result" : "unexpected answer: \(line)")
        }
        let pipelines = (obj["pipelines"] as? NSNumber)?.intValue ?? 0
        switch result {
        case "updated": return .updated(pipelines: pipelines)
        case "up_to_date": return .upToDate(pipelines: pipelines)
        case "not_found": return .notFound
        case "unavailable": return .unavailable
        default: return .failed(obj["message"] as? String ?? result)
        }
    }

    /// Runs the update for `game`, blocking until the app answers (its download times out after 30 s).
    /// Refused for an app whose launcher does not list the command: that launcher would start the game.
    public static func run(_ game: GameBundle) -> PrewarmListUpdate {
        guard game.canUpdatePrewarm else {
            return .failed("this app was packed before it could update its list from here: rebuild it")
        }
        let proc = Process()
        proc.executableURL = game.executableURL
        proc.arguments = ["--update-prewarm"]
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = FileHandle.nullDevice
        proc.standardInput = FileHandle.nullDevice
        do { try proc.run() } catch { return .failed(error.localizedDescription) }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        return parse(String(decoding: data, as: UTF8.self))
    }
}
