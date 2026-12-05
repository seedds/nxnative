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
    public static func loadOverview(cheatsFolder: URL, titleID: String) -> CheatsOverview {
        let upperID = titleID.uppercased()
        let fm = FileManager.default
        let masterOff = fm.fileExists(atPath: cheatsFolder.appendingPathComponent(".cheats-off-\(upperID)").path)
        let safeMode = fm.fileExists(atPath: cheatsFolder.appendingPathComponent(".cheats-running-\(upperID)").path)

        var txtURLs: [URL] = []
        // Flat layout: <folder>/<build ID>.txt
        if let items = try? fm.contentsOfDirectory(at: cheatsFolder, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) {
            for item in items where item.pathExtension.lowercased() == "txt" {
                txtURLs.append(item)
            }
        }
        // Atmosphère SD-card layout: <folder>/atmosphere/contents/<title ID>/cheats/<build ID>.txt or <folder>/contents/...
        for sub in [
            "atmosphere/contents/\(upperID)/cheats",
            "atmosphere/contents/\(upperID.lowercased())/cheats",
            "contents/\(upperID)/cheats",
            "contents/\(upperID.lowercased())/cheats"
        ] {
            let dir = cheatsFolder.appendingPathComponent(sub, isDirectory: true)
            if let items = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) {
                for item in items where item.pathExtension.lowercased() == "txt" {
                    if !txtURLs.contains(where: { $0.standardizedFileURL == item.standardizedFileURL }) {
                        txtURLs.append(item)
                    }
                }
            }
        }

        let files: [CheatBuildFile] = txtURLs
            .sorted { $0.lastPathComponent.localizedCaseInsensitiveCompare($1.lastPathComponent) == .orderedAscending }
            .compactMap { url in
                let stem = url.deletingPathExtension().lastPathComponent.uppercased()
                let enabledURL = url.deletingPathExtension().appendingPathExtension("enabled")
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
            folderURL: cheatsFolder,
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
        var enabledCounts: [String: Int] = [:]
        for item in enabledKeys {
            enabledCounts[item, default: 0] += 1
        }
        var consumedPlain: [String: Int] = [:]

        return rawEntries.map { raw in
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

            let isEnabled: Bool
            if kind == .master {
                isEnabled = true
            } else if kind == .label {
                isEnabled = false
            } else if enabledCounts[key, default: 0] > 0 {
                isEnabled = true
            } else {
                // Legacy plain-name fallback: each plain occurrence turns on the next entry of that name
                let plainAvail = enabledCounts[raw.name, default: 0]
                let used = consumedPlain[raw.name, default: 0]
                if used < plainAvail {
                    consumedPlain[raw.name] = used + 1
                    isEnabled = true
                } else {
                    isEnabled = false
                }
            }

            return CheatEntry(
                id: key,
                displayName: raw.name,
                section: raw.section,
                kind: kind,
                lineCount: raw.codeLines,
                enabled: isEnabled
            )
        }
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

    /// Copies an Atmosphère `.txt` file into the game's cheats folder, backing up an existing file as `.bak`.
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
        if fm.fileExists(atPath: dest.path) {
            let bak = cheatsFolder.appendingPathComponent(targetName + ".bak")
            if fm.fileExists(atPath: bak.path) {
                try fm.removeItem(at: bak)
            }
            try fm.moveItem(at: dest, to: bak)
        }
        try fm.copyItem(at: sourceURL, to: dest)
        return dest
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
