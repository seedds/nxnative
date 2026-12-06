import Foundation

/// Represents a built nxnative macOS `.app` bundle discovered in the user's library.
public struct GameBundle: Identifiable, Hashable, Sendable {
    public let id: String                 // Bundle path (unique per app copy on disk)
    public let appURL: URL
    public let executableURL: URL
    public let titleID: String
    public let bundleID: String
    public let name: String
    public let version: String
    public let language: String
    public let commit: String?
    public let chain: String?
    /// `DMLauncherCommands`: what the app's launcher does without the game (docs/frontends.md, Starting a game). An app without the key
    /// starts the game whatever it is given, so a command is run only when listed here.
    public let launcherCommands: [String]
    /// `DMPrewarmUploadURL`: the app contributes its prewarm list when the player lets it (`prewarm.upload`).
    public let prewarmUploadURL: String?
    /// Whether this bundle is eligible for community prewarm manifest updates (single-program NVN app, matching `PrewarmManifestUpdate.available`).
    public let supportsPrewarmManifest: Bool
    /// Whether this bundle is eligible for automatic prewarm list uploads (single-program app with upload URL and `dm/shader_map.tsv`, matching `PrewarmUpload.available`).
    public let supportsPrewarmUpload: Bool

    public var canUpdatePrewarm: Bool { launcherCommands.contains("update-prewarm") }
    public let iconURL: URL?
    public let launcherJSONURL: URL?
    public let bundleEnvURL: URL

    public var isSwitch2: Bool {
        titleID.uppercased().hasPrefix("04")
    }

    public var applicationSupportURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/nxnative", isDirectory: true)
            .appendingPathComponent(titleID, isDirectory: true)
    }

    public var saveURL: URL {
        applicationSupportURL.appendingPathComponent("save", isDirectory: true)
    }

    public var cheatsURL: URL {
        applicationSupportURL.appendingPathComponent("cheats", isDirectory: true)
    }

    public var playerEnvURL: URL {
        applicationSupportURL.appendingPathComponent("env.txt")
    }

    public var prewarmManifestURL: URL {
        applicationSupportURL.appendingPathComponent("pso_manifest.tsv.gz")
    }

    public var logURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/nxnative", isDirectory: true)
            .appendingPathComponent("\(titleID).log")
    }

    public var prevLogURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/nxnative", isDirectory: true)
            .appendingPathComponent("\(titleID).prev.log")
    }

    public var albumURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Pictures/nxnative", isDirectory: true)
            .appendingPathComponent(titleID, isDirectory: true)
    }

    public var preferences: PreferencesStore {
        PreferencesStore(domain: bundleID)
    }

    public func loadSettingsFile() -> LauncherSettingsFile? {
        guard let url = launcherJSONURL else { return nil }
        return try? LauncherSettingsFile.load(from: url)
    }

    /// Inspects an `.app` bundle and returns a `GameBundle` if it is a valid nxnative Mac app (`DMTitleID` present).
    public static func inspect(appURL: URL) -> GameBundle? {
        let fm = FileManager.default
        let standardized = appURL.standardizedFileURL
        guard standardized.pathExtension.lowercased() == "app" else { return nil }

        let contentsURL = standardized.appendingPathComponent("Contents", isDirectory: true)
        let infoURL = contentsURL.appendingPathComponent("Info.plist")
        guard let plistData = try? Data(contentsOf: infoURL),
              let plist = try? PropertyListSerialization.propertyList(from: plistData, format: nil) as? [String: Any] else {
            return nil
        }

        guard let rawTitleID = plist["DMTitleID"] as? String, !rawTitleID.isEmpty else {
            return nil
        }
        let titleID = rawTitleID.uppercased()
        let bundleID = (plist["CFBundleIdentifier"] as? String) ?? "org.nxnative.\(titleID.lowercased())"
        let name = (plist["CFBundleDisplayName"] as? String)
            ?? (plist["CFBundleName"] as? String)
            ?? standardized.deletingPathExtension().lastPathComponent
        let version = (plist["CFBundleShortVersionString"] as? String) ?? "1.0"
        let language = (plist["DMLanguage"] as? String) ?? "en-US"
        let commit = plist["DMCommit"] as? String
        let chain = plist["DMChain"] as? String
        let launcherCommands = plist["DMLauncherCommands"] as? [String] ?? []
        let prewarmUploadURL = (plist["DMPrewarmUploadURL"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let execName = (plist["CFBundleExecutable"] as? String) ?? "nxnative"
        let executableURL = contentsURL.appendingPathComponent("MacOS/\(execName)")

        let resourcesURL = contentsURL.appendingPathComponent("Resources", isDirectory: true)
        let dmURL = resourcesURL.appendingPathComponent("dm", isDirectory: true)
        let launcherJSON = dmURL.appendingPathComponent("launcher.json")
        let launcherJSONURL = fm.isReadableFile(atPath: launcherJSON.path) ? launcherJSON : nil
        let bundleEnvURL = dmURL.appendingPathComponent("env.txt")
        let isMultiProgram = fm.fileExists(atPath: dmURL.appendingPathComponent("programs.txt").path)
            || fm.fileExists(atPath: dmURL.appendingPathComponent("programs.tsv").path)
        let mslDirs = [
            contentsURL.appendingPathComponent("PlugIns/ShaderLibraries.bundle/Contents/Resources/msl", isDirectory: true),
            resourcesURL.appendingPathComponent("msl", isDirectory: true)
        ]
        let hasNVNShaders = fm.fileExists(atPath: dmURL.appendingPathComponent("c1_full.tsv").path)
            || mslDirs.contains { dir in
                (try? fm.contentsOfDirectory(atPath: dir.path))?.contains(where: { $0.hasPrefix("b-") }) ?? false
            }
        let supportsPrewarmManifest = !isMultiProgram && hasNVNShaders
        let supportsPrewarmUpload = !isMultiProgram
            && prewarmUploadURL != nil
            && fm.fileExists(atPath: dmURL.appendingPathComponent("shader_map.tsv").path)

        var iconURL: URL?
        if let iconFile = plist["CFBundleIconFile"] as? String, !iconFile.isEmpty {
            let candidate = resourcesURL.appendingPathComponent(iconFile.hasSuffix(".icns") ? iconFile : "\(iconFile).icns")
            if fm.isReadableFile(atPath: candidate.path) {
                iconURL = candidate
            }
        }
        if iconURL == nil {
            let fallback = resourcesURL.appendingPathComponent("AppIcon.icns")
            if fm.isReadableFile(atPath: fallback.path) {
                iconURL = fallback
            }
        }

        return GameBundle(
            id: standardized.path,
            appURL: standardized,
            executableURL: executableURL,
            titleID: titleID,
            bundleID: bundleID,
            name: name,
            version: version,
            language: language,
            commit: commit,
            chain: chain,
            launcherCommands: launcherCommands,
            prewarmUploadURL: prewarmUploadURL,
            supportsPrewarmManifest: supportsPrewarmManifest,
            supportsPrewarmUpload: supportsPrewarmUpload,
            iconURL: iconURL,
            launcherJSONURL: launcherJSONURL,
            bundleEnvURL: bundleEnvURL
        )
    }

    /// Scans one or more directories (recursively up to `maxDepth`, without descending into `.app` bundles)
    /// for nxnative Mac apps.
    public static func discover(in directories: [URL], maxDepth: Int = 3) -> [GameBundle] {
        var seenPaths = Set<String>()
        var found: [GameBundle] = []

        func scan(_ dir: URL, depth: Int) {
            guard depth <= maxDepth else { return }
            let fm = FileManager.default
            guard let children = try? fm.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.isDirectoryKey],
                options: [.skipsHiddenFiles]
            ) else { return }

            for child in children {
                let path = child.standardizedFileURL.path
                if child.pathExtension.lowercased() == "app" {
                    if !seenPaths.contains(path), let game = GameBundle.inspect(appURL: child) {
                        seenPaths.insert(path)
                        found.append(game)
                    }
                    continue
                }
                if depth < maxDepth,
                   let values = try? child.resourceValues(forKeys: [.isDirectoryKey]),
                   values.isDirectory == true {
                    scan(child, depth: depth + 1)
                }
            }
        }

        for dir in directories {
            if dir.pathExtension.lowercased() == "app" {
                let path = dir.standardizedFileURL.path
                if !seenPaths.contains(path), let game = GameBundle.inspect(appURL: dir) {
                    seenPaths.insert(path)
                    found.append(game)
                }
            } else {
                scan(dir, depth: 0)
            }
        }

        return found.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }
}
