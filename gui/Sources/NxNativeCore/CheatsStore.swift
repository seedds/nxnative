import Foundation

/// Reads and writes Atmosphère-format cheat files and host toggle state in
/// `~/Library/Application Support/nxnative/<title ID>/cheats/` per `docs/frontends.md` ("Cheats").
public struct CheatEntry: Identifiable, Hashable, Sendable {
    public enum Kind: String, Sendable {
        case cheat
        case master
        case label
    }

    public let id: String           // Unique key written to `<build ID>.enabled` (e.g. "Max HP" or "Max HP #2")
    public let displayName: String  // Original heading text
    public let section: String?
    public let kind: Kind
    public let lineCount: Int
    public var enabled: Bool

    public var isToggleable: Bool {
        kind == .cheat
    }
}

public struct CheatBuildFile: Identifiable, Hashable, Sendable {
    public let id: String           // File path
    public let buildID: String      // Uppercase 16-hex build ID (filename stem)
    public let fileURL: URL
    public let enabledFileURL: URL
    public let entries: [CheatEntry]
}

public struct CheatsOverview: Sendable, Equatable {
    public let folderURL: URL
    public let titleID: String
    public let masterSwitchOff: Bool
    public let safeModeFlagPresent: Bool
    public let buildFiles: [CheatBuildFile]

    public var masterSwitchURL: URL {
        folderURL.appendingPathComponent(".cheats-off-\(titleID.uppercased())")
    }

    public var safeModeURL: URL {
        folderURL.appendingPathComponent(".cheats-running-\(titleID.uppercased())")
    }
}

public enum CheatsStore {
    /// Resolves the effective cheats root matching `dm/mac/launcher.c` and `dm/host/hle_cheats.c`:
    /// `DM_CHEATS` across inherited environment, player `env.txt`, and bundle `env.txt` (key presence wins per layer;
    /// empty falls through), then `DM_ROOT` across the same layers (with `/cheats`), else `defaultCheatsURL`.
    /// Relative paths resolve against `applicationSupportURL`, where the launcher chdirs before starting `dmhost`.
    public static func resolveCheatsFolder(
        defaultCheatsURL: URL,
        applicationSupportURL: URL,
        playerEnvURL: URL,
        bundleEnvURL: URL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL {
        let envOverrides = PreferencesStore.mergedEnvOverrides(
            playerEnvURL: playerEnvURL,
            bundleEnvURL: bundleEnvURL
        )
        func effectiveEnv(_ key: String) -> String? {
            if let inherited = environment[key] {
                return inherited.isEmpty ? nil : inherited
            }
            if let fromFile = envOverrides[key] {
                return fromFile.isEmpty ? nil : fromFile
            }
            return nil
        }

        if let rawCheats = effectiveEnv("DM_CHEATS") {
            return anchorDirectory(rawCheats, relativeTo: applicationSupportURL)
        }
        if let rawRoot = effectiveEnv("DM_ROOT") {
            return anchorDirectory(rawRoot, relativeTo: applicationSupportURL)
                .appendingPathComponent("cheats", isDirectory: true)
                .standardizedFileURL
        }
        return defaultCheatsURL.standardizedFileURL
    }

    public static func resolveCheatsFolder(
        for game: GameBundle,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL {
        resolveCheatsFolder(
            defaultCheatsURL: game.cheatsURL,
            applicationSupportURL: game.applicationSupportURL,
            playerEnvURL: game.playerEnvURL,
            bundleEnvURL: game.bundleEnvURL,
            environment: environment
        )
    }

    private static func anchorDirectory(_ rawPath: String, relativeTo base: URL) -> URL {
        if rawPath.hasPrefix("/") {
            return URL(fileURLWithPath: rawPath, isDirectory: true).standardizedFileURL
        }
        let baseDir = URL(fileURLWithPath: base.standardizedFileURL.path, isDirectory: true)
        return URL(fileURLWithPath: rawPath, isDirectory: true, relativeTo: baseDir).standardizedFileURL
    }

    public static func loadOverview(cheatsFolder: URL, titleID: String) -> CheatsOverview {
        let rootURL = cheatsFolder.standardizedFileURL
        let upperID = titleID.uppercased()
        let fm = FileManager.default
        let masterOff = fm.fileExists(atPath: rootURL.appendingPathComponent(".cheats-off-\(upperID)").path)
        let safeMode = fm.fileExists(atPath: rootURL.appendingPathComponent(".cheats-running-\(upperID)").path)

        // Scan in host precedence order (dm/host/hle_cheats.c scan_dirs): flat root first, then Atmosphère trees.
        // Deduplicate by uppercase build ID before display sorting so flat definitions win over nested ones.
        let searchDirs: [URL] = [
            rootURL,
            rootURL.appendingPathComponent("atmosphere/contents/\(upperID)/cheats", isDirectory: true),
            rootURL.appendingPathComponent("atmosphere/contents/\(upperID.lowercased())/cheats", isDirectory: true),
            rootURL.appendingPathComponent("contents/\(upperID)/cheats", isDirectory: true),
            rootURL.appendingPathComponent("contents/\(upperID.lowercased())/cheats", isDirectory: true)
        ]

        var seenDirs = Set<String>()
        var seenBuildIDs = Set<String>()
        var selectedURLs: [(stem: String, url: URL)] = []

        for dir in searchDirs {
            let stdDir = dir.standardizedFileURL.path
            guard seenDirs.insert(stdDir).inserted,
                  let items = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) else {
                continue
            }
            let sortedTxt = items
                .filter { $0.pathExtension.lowercased() == "txt" }
                .sorted { $0.lastPathComponent.localizedCaseInsensitiveCompare($1.lastPathComponent) == .orderedAscending }
            for item in sortedTxt {
                let stem = item.deletingPathExtension().lastPathComponent.uppercased()
                if seenBuildIDs.insert(stem).inserted {
                    selectedURLs.append((stem: stem, url: item))
                }
            }
        }

        let files: [CheatBuildFile] = selectedURLs
            .sorted { $0.stem.localizedCaseInsensitiveCompare($1.stem) == .orderedAscending }
            .compactMap { pair in
                let stem = pair.stem
                let url = pair.url
                // The host always reads and writes <BUILD_ID>.enabled in the cheats root, even for nested definitions.
                let enabledURL = rootURL.appendingPathComponent("\(stem).enabled")
                let enabledNames = readEnabledFile(at: enabledURL)
                guard let content = try? String(contentsOf: url, encoding: .utf8) else { return nil }
                let entries = parseCheatText(content, enabledKeys: enabledNames)
                return CheatBuildFile(
                    id: url.standardizedFileURL.path,
                    buildID: stem,
                    fileURL: url,
                    enabledFileURL: enabledURL,
                    entries: entries
                )
            }

        return CheatsOverview(
            folderURL: rootURL,
            titleID: upperID,
            masterSwitchOff: masterOff,
            safeModeFlagPresent: safeMode,
            buildFiles: files
        )
    }

    /// Parses an Atmosphère `.txt` cheat file into entries with duplicate-name disambiguation (`Name #2`).
    public static func parseCheatText(_ text: String, enabledKeys: [String]) -> [CheatEntry] {
        struct RawEntry {
            let name: String
            let isMaster: Bool
            let section: String?
            var codeLines: Int
        }

        var rawEntries: [RawEntry] = []
        var currentSection: String?

        for rawLine in text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline) {
            let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            if line.isEmpty { continue }

            // EdiZon section markers: [--SectionStart:Name--] / [--SectionEnd:Name--]
            if line.hasPrefix("[--SectionStart:"), line.hasSuffix("--]") {
                let startIdx = line.index(line.startIndex, offsetBy: "[--SectionStart:".count)
                let endIdx = line.index(line.endIndex, offsetBy: -3)
                if startIdx < endIdx {
                    currentSection = String(line[startIdx..<endIdx]).trimmingCharacters(in: .whitespaces)
                }
                continue
            }
            if line.hasPrefix("[--SectionEnd:") {
                currentSection = nil
                continue
            }

            if line.hasPrefix("[") || line.hasPrefix("{") {
                let isMaster = line.hasPrefix("{")
                let closer: Character = isMaster ? "}" : "]"
                if let closeIdx = line.firstIndex(of: closer) {
                    let nameStart = line.index(after: line.startIndex)
                    let name = String(line[nameStart..<closeIdx]).trimmingCharacters(in: .whitespaces)
                    let trailing = String(line[line.index(after: closeIdx)...]).trimmingCharacters(in: .whitespaces)
                    let hasTrailingCode = !trailing.isEmpty && containsHexWord(trailing)
                    rawEntries.append(RawEntry(
                        name: name,
                        isMaster: isMaster,
                        section: currentSection,
                        codeLines: hasTrailingCode ? 1 : 0
                    ))
                    continue
                }
            }

            if !rawEntries.isEmpty, containsHexWord(line) {
                rawEntries[rawEntries.count - 1].codeLines += 1
            }
        }

        // Assign unique keys per docs/frontends.md ("Name", "Name #2", "Name #3", ...)
        var nameCounts: [String: Int] = [:]
        var entries: [CheatEntry] = rawEntries.map { raw in
            let occurrence = (nameCounts[raw.name] ?? 0) + 1
            nameCounts[raw.name] = occurrence
            let key = occurrence == 1 ? raw.name : "\(raw.name) #\(occurrence)"

            let kind: CheatEntry.Kind
            if raw.codeLines == 0 {
                kind = .label
            } else if raw.isMaster {
                kind = .master
            } else {
                kind = .cheat
            }

            return CheatEntry(
                id: key,
                displayName: raw.name,
                section: raw.section,
                kind: kind,
                lineCount: raw.codeLines,
                enabled: kind == .master
            )
        }

        // Match dm/host/hle_cheats.c states_parse: each enabled line consumes at most one toggleable entry,
        // matching an unselected exact key first, then falling back to an unselected plain display name.
        for enabledKey in enabledKeys {
            if let idx = entries.firstIndex(where: { $0.kind == .cheat && !$0.enabled && $0.id == enabledKey }) {
                entries[idx].enabled = true
            } else if let idx = entries.firstIndex(where: { $0.kind == .cheat && !$0.enabled && $0.displayName == enabledKey }) {
                entries[idx].enabled = true
            }
        }

        return entries
    }

    public static func readEnabledFile(at url: URL) -> [String] {
        guard let content = try? String(contentsOf: url, encoding: .utf8) else { return [] }
        return content
            .split(whereSeparator: \.isNewline)
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    public static func writeEnabledKeys(_ keys: [String], to url: URL) throws {
        let dir = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let body = keys.isEmpty ? "" : keys.joined(separator: "\n") + "\n"
        try body.write(to: url, atomically: true, encoding: .utf8)
    }

    /// Turns one cheat of the build a page shows on or off. The host rewrites `<build ID>.enabled` on every toggle in the
    /// game, so the other cheats are taken from the files as they are now, not as the page read them.
    public static func setCheat(_ key: String, enabled: Bool, buildID: String, in shown: CheatsOverview) throws {
        let now = loadOverview(cheatsFolder: shown.folderURL, titleID: shown.titleID)
        guard let file = now.buildFiles.first(where: { $0.buildID == buildID }),
              file.entries.contains(where: { $0.isToggleable && $0.id == key }) else { return }   // the cheat file changed or went away
        let on = file.entries.filter { $0.isToggleable && ($0.id == key ? enabled : $0.enabled) }
        try writeEnabledKeys(on.map(\.id), to: file.enabledFileURL)
    }

    public static func setMasterSwitchOff(_ off: Bool, cheatsFolder: URL, titleID: String) throws {
        let fm = FileManager.default
        let flagURL = cheatsFolder.appendingPathComponent(".cheats-off-\(titleID.uppercased())")
        if off {
            try fm.createDirectory(at: cheatsFolder, withIntermediateDirectories: true)
            try Data().write(to: flagURL, options: .atomic)
        } else if fm.fileExists(atPath: flagURL.path) {
            try fm.removeItem(at: flagURL)
        }
    }

    /// Copies an Atmosphère `.txt` file into the game's cheats folder, staging on the destination volume
    /// before replacing an existing file (retaining the previous active copy as `.bak`). Importing the already
    /// installed file is a no-op.
    public static func importCheatFile(from sourceURL: URL, into cheatsFolder: URL, buildIDOverride: String? = nil) throws -> URL {
        let fm = FileManager.default
        try fm.createDirectory(at: cheatsFolder, withIntermediateDirectories: true)
        let targetName: String
        if let buildIDOverride, !buildIDOverride.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let clean = buildIDOverride.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            targetName = clean.hasSuffix(".TXT") ? String(clean.dropLast(4)) + ".txt" : "\(clean).txt"
        } else {
            targetName = sourceURL.lastPathComponent
        }
        let dest = cheatsFolder.appendingPathComponent(targetName)
        let resolvedSource = sourceURL.resolvingSymlinksInPath()
        let destExists = fm.fileExists(atPath: dest.path)
        if destExists && isSameFile(resolvedSource, dest) {
            return dest
        }

        let stagingDir = try fm.url(
            for: .itemReplacementDirectory,
            in: .userDomainMask,
            appropriateFor: cheatsFolder,
            create: true
        )
        defer { try? fm.removeItem(at: stagingDir) }

        let staged = stagingDir.appendingPathComponent(targetName)
        try fm.copyItem(at: resolvedSource, to: staged)
        if destExists {
            _ = try fm.replaceItemAt(
                dest,
                withItemAt: staged,
                backupItemName: targetName + ".bak",
                options: .withoutDeletingBackupItem
            )
        } else {
            try fm.moveItem(at: staged, to: dest)
        }
        return dest
    }

    private static func isSameFile(_ lhs: URL, _ rhs: URL) -> Bool {
        let lResolved = lhs.resolvingSymlinksInPath()
        let rResolved = rhs.resolvingSymlinksInPath()
        if let lID = try? lResolved.resourceValues(forKeys: [.fileResourceIdentifierKey]).fileResourceIdentifier as? NSObject,
           let rID = try? rResolved.resourceValues(forKeys: [.fileResourceIdentifierKey]).fileResourceIdentifier as? NSObject {
            return lID.isEqual(rID)
        }
        return lResolved.standardizedFileURL == rResolved.standardizedFileURL
    }

    private static func containsHexWord(_ text: String) -> Bool {
        for token in text.split(whereSeparator: \.isWhitespace) {
            if token.count >= 8, token.allSatisfy(\.isHexDigit) {
                return true
            }
        }
        return false
    }
}
