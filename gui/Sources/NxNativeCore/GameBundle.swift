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
    /// Primary program's 16-hex uppercase build ID (from `Contents/Resources/dm/main.fixups.tsv`), matching Atmosphère `<build ID>.txt` cheat filenames.
    public let buildID: String?
    /// All distinct 16-hex uppercase build IDs in the bundle (`dm/main.fixups.tsv`, plus `dm/p<N>/main.fixups.tsv` for multi-program apps).
    public let programBuildIDs: [String]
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
    public let iconModificationDate: Date?
    public let launcherJSONURL: URL?
    public let bundleEnvURL: URL

    public var isSwitch2: Bool {
        titleID.uppercased().hasPrefix("04")
    }

    public func matchesCheatBuildID(_ candidate: String) -> Bool {
        programBuildIDs.contains(candidate.uppercased())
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

    public var customIconURL: URL {
        applicationSupportURL.appendingPathComponent("custom_icon.png")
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
        let programBuildIDs = readProgramBuildIDs(in: dmURL)
        let buildID = programBuildIDs.first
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

        let iconModificationDate: Date? = iconURL.flatMap {
            (try? $0.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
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
            buildID: buildID,
            programBuildIDs: programBuildIDs,
            commit: commit,
            chain: chain,
            launcherCommands: launcherCommands,
            prewarmUploadURL: prewarmUploadURL,
            supportsPrewarmManifest: supportsPrewarmManifest,
            supportsPrewarmUpload: supportsPrewarmUpload,
            iconURL: iconURL,
            iconModificationDate: iconModificationDate,
            launcherJSONURL: launcherJSONURL,
            bundleEnvURL: bundleEnvURL
        )
    }

    public enum TrashError: LocalizedError, Sendable {
        case notNxNativeApp(URL)

        public var errorDescription: String? {
            switch self {
            case .notNxNativeApp(let url):
                return "Refused to move \(url.lastPathComponent) to the Trash because it is not a valid nxnative app bundle."
            }
        }
    }

    /// Whether `discover(in: scanRoots, maxDepth: maxDepth)` would find the `.app` bundle at `appURL`.
    /// Used to avoid offering "Remove from Library" (unpin) for apps that a scanned folder would immediately re-add.
    public static func isApp(_ appURL: URL, coveredBy scanRoots: [URL], maxDepth: Int = 3) -> Bool {
        let appCandidates = uniquePathComponents(for: appURL)
        for root in scanRoots {
            let rootIsApp = root.pathExtension.lowercased() == "app"
            let rootCandidates = uniquePathComponents(for: root)
            for appParts in appCandidates {
                for rootParts in rootCandidates {
                    if rootIsApp {
                        if appParts == rootParts { return true }
                        continue
                    }
                    guard appParts.count > rootParts.count,
                          Array(appParts.prefix(rootParts.count)) == rootParts else {
                        continue
                    }
                    let relative = Array(appParts.dropFirst(rootParts.count))
                    // depth 0 scans direct children (1 component), ..., depth maxDepth scans maxDepth + 1 components
                    guard relative.count <= maxDepth + 1 else { continue }
                    // discover skips hidden entries at every level and never descends into .app bundles
                    if relative.contains(where: { $0.hasPrefix(".") }) { continue }
                    if relative.dropLast().contains(where: { URL(fileURLWithPath: $0).pathExtension.lowercased() == "app" }) {
                        continue
                    }
                    return true
                }
            }
        }
        return false
    }

    /// Moves a built nxnative `.app` bundle to the macOS Trash. Returns the resulting Trash URL,
    /// or `nil` if the bundle was already absent on disk. Refuses paths that are not valid nxnative `.app` bundles.
    @discardableResult
    public static func trashBundle(at appURL: URL) throws -> URL? {
        let standardized = appURL.standardizedFileURL
        let fm = FileManager.default
        guard fm.fileExists(atPath: standardized.path) else {
            return nil
        }
        guard inspect(appURL: standardized) != nil else {
            throw TrashError.notNxNativeApp(standardized)
        }
        var resultingURL: NSURL?
        try fm.trashItem(at: standardized, resultingItemURL: &resultingURL)
        return resultingURL as URL?
    }

    private static func uniquePathComponents(for url: URL) -> [[String]] {
        let standardized = url.standardizedFileURL.pathComponents
        let resolved = url.resolvingSymlinksInPath().standardizedFileURL.pathComponents
        return standardized == resolved ? [standardized] : [standardized, resolved]
    }

    /// Scans one or more directories (recursively up to `maxDepth`, without descending into `.app` bundles)
    /// for nxnative Mac apps. Stops at directory boundaries when `isCancelled` returns `true`.
    public static func discover(
        in directories: [URL],
        maxDepth: Int = 3,
        isCancelled: (() -> Bool)? = nil
    ) -> [GameBundle] {
        discover(in: directories, maxDepth: maxDepth, onDirectoryVisit: nil, isCancelled: isCancelled)
    }

    static func discover(
        in directories: [URL],
        maxDepth: Int = 3,
        onDirectoryVisit: ((URL) -> Void)?,
        isCancelled: (() -> Bool)? = nil
    ) -> [GameBundle] {
        var seenPaths = Set<String>()
        var seenRoots = Set<String>()
        var found: [GameBundle] = []

        func scan(_ dir: URL, depth: Int) {
            guard depth <= maxDepth, isCancelled?() != true else { return }
            onDirectoryVisit?(dir)
            if isCancelled?() == true { return }
            let fm = FileManager.default
            guard let children = try? fm.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.isDirectoryKey],
                options: [.skipsHiddenFiles]
            ) else { return }

            for child in children {
                if isCancelled?() == true { return }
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
            if isCancelled?() == true { return [] }
            let path = dir.standardizedFileURL.path
            if dir.pathExtension.lowercased() == "app" {
                if !seenPaths.contains(path), let game = GameBundle.inspect(appURL: dir) {
                    seenPaths.insert(path)
                    found.append(game)
                }
            } else if seenRoots.insert(path).inserted {
                scan(dir, depth: 0)
            }
        }

        if isCancelled?() == true { return [] }
        return found.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    /// Reads the first 16 uppercase hex digits of `# BUILD_ID <hex>` from a `main.fixups.tsv` header
    /// (the same identifier `dm/host/hle_cheats.c` matches Atmosphère `<build ID>.txt` cheat files against).
    public static func readBuildID(from fixupsURL: URL) -> String? {
        guard let text = try? String(contentsOf: fixupsURL, encoding: .utf8) else { return nil }
        for rawLine in text.split(whereSeparator: \.isNewline) {
            let line = rawLine.trimmingCharacters(in: .whitespaces)
            guard line.hasPrefix("#") else { continue }
            let fields = line.dropFirst().split(whereSeparator: \.isWhitespace)
            guard fields.count >= 2, fields[0] == "BUILD_ID" else { continue }
            let raw = fields[1]
            guard raw.count >= 16 else { return nil }
            let prefix = String(raw.prefix(16)).uppercased()
            guard prefix.allSatisfy({ $0.isASCII && $0.isHexDigit }) else { return nil }
            return prefix
        }
        return nil
    }

    private static func readProgramBuildIDs(in dmURL: URL) -> [String] {
        var ids: [String] = []
        if let primary = readBuildID(from: dmURL.appendingPathComponent("main.fixups.tsv")) {
            ids.append(primary)
        }
        let fm = FileManager.default
        if let entries = try? fm.contentsOfDirectory(atPath: dmURL.path) {
            let subPrograms = entries
                .compactMap { name -> (Int, String)? in
                    guard name.hasPrefix("p"), let num = Int(name.dropFirst()), num > 0 else { return nil }
                    return (num, name)
                }
                .sorted { $0.0 < $1.0 }
            for (_, dirName) in subPrograms {
                let subFixups = dmURL.appendingPathComponent(dirName, isDirectory: true).appendingPathComponent("main.fixups.tsv")
                if let subID = readBuildID(from: subFixups), !ids.contains(subID) {
                    ids.append(subID)
                }
            }
        }
        return ids
    }
}
