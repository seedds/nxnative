import Foundation

/// Reads local users (`<DM_SAVE>.users`), inspects save data, creates safe backups, and reads game logs.
public struct LocalUserProfile: Identifiable, Hashable, Sendable {
    public let slot: Int         // 1...8
    public let nickname: String
    public let saveDirURL: URL

    public var id: Int { slot }

    public init(slot: Int, nickname: String, saveDirURL: URL) {
        self.slot = slot
        self.nickname = nickname
        self.saveDirURL = saveDirURL
    }
}

public struct SaveSummary: Sendable, Equatable {
    public let saveURL: URL
    public let exists: Bool
    public let totalBytes: Int64
    public let fileCount: Int
    public let lastModified: Date?
    public let users: [LocalUserProfile]
    public let hasDeviceSave: Bool
    public let hasSyncState: Bool
}

public struct LogSnapshot: Sendable, Equatable {
    public let fileURL: URL
    public let exists: Bool
    public let content: String
    public let redLines: [String]
    public let fileSize: Int64
    public let modifiedAt: Date?
}

public enum SaveAndLogInspector {
    /// Resolves the active `DM_SAVE` base directory matching `dm/mac/launcher.c`:
    /// inherited `DM_SAVE`, then player `env.txt`, then bundle `env.txt`, then the default `save/` directory.
    /// Relative paths resolve against the game's Application Support directory (where the launcher `chdir`s before starting `dmhost`).
    public static func resolveSaveURL(
        defaultSaveURL: URL,
        applicationSupportURL: URL,
        playerEnvURL: URL,
        bundleEnvURL: URL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL {
        let rawOverride: String?
        if let inherited = environment["DM_SAVE"], !inherited.isEmpty {
            rawOverride = inherited
        } else {
            let envOverrides = PreferencesStore.mergedEnvOverrides(
                playerEnvURL: playerEnvURL,
                bundleEnvURL: bundleEnvURL
            )
            if let fromFile = envOverrides["DM_SAVE"], !fromFile.isEmpty {
                rawOverride = fromFile
            } else {
                rawOverride = nil
            }
        }
        guard let rawOverride else {
            return defaultSaveURL.standardizedFileURL
        }
        if rawOverride.hasPrefix("/") {
            return URL(fileURLWithPath: rawOverride, isDirectory: true).standardizedFileURL
        }
        let baseDir = URL(fileURLWithPath: applicationSupportURL.standardizedFileURL.path, isDirectory: true)
        return URL(fileURLWithPath: rawOverride, isDirectory: true, relativeTo: baseDir).standardizedFileURL
    }

    public static func resolveSaveURL(
        for game: GameBundle,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL {
        resolveSaveURL(
            defaultSaveURL: game.saveURL,
            applicationSupportURL: game.applicationSupportURL,
            playerEnvURL: game.playerEnvURL,
            bundleEnvURL: game.bundleEnvURL,
            environment: environment
        )
    }

    /// Parses `<DM_SAVE>.users` (`nxnative-users-1` / `nxnative-users-2`) per `docs/frontends.md`.
    public static func readLocalUsers(saveURL: URL) -> [LocalUserProfile] {
        let saveURL = saveURL.standardizedFileURL
        let usersFile = URL(fileURLWithPath: saveURL.path + ".users")
        var slots: Set<Int> = [1]
        var names: [Int: String] = [:]

        if let text = try? String(contentsOf: usersFile, encoding: .utf8) {
            for rawLine in text.split(whereSeparator: \.isNewline) {
                let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
                if line.isEmpty || line.hasPrefix("nxnative-users-") { continue }
                if line.hasPrefix("name ") {
                    let rest = line.dropFirst("name ".count)
                    if let sp = rest.firstIndex(of: " "),
                       let slot = Int(rest[..<sp]), (1...8).contains(slot) {
                        let nick = String(rest[rest.index(after: sp)...]).trimmingCharacters(in: .whitespaces)
                        if !nick.isEmpty { names[slot] = nick }
                        slots.insert(slot)
                    }
                } else if let slot = Int(line), (1...8).contains(slot) {
                    slots.insert(slot)
                } else if line.hasPrefix("slot ") {
                    let rest = line.dropFirst("slot ".count).trimmingCharacters(in: .whitespaces)
                    if let slot = Int(rest), (1...8).contains(slot) {
                        slots.insert(slot)
                    }
                }
            }
        }

        // Also detect sibling `save_userN` folders on disk even if `.users` was not present.
        let fm = FileManager.default
        for slot in 2...8 {
            let dir = URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true)
            if fm.fileExists(atPath: dir.path) {
                slots.insert(slot)
            }
        }

        return slots.sorted().map { slot in
            let defaultNick = slot == 1 ? "Player" : "Player \(slot)"
            let dir = slot == 1
                ? saveURL
                : URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true)
            return LocalUserProfile(slot: slot, nickname: names[slot] ?? defaultNick, saveDirURL: dir)
        }
    }

    public static func inspectSaves(
        for game: GameBundle,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> SaveSummary {
        inspectSaves(saveURL: resolveSaveURL(for: game, environment: environment))
    }

    public static func inspectSaves(saveURL: URL) -> SaveSummary {
        let saveURL = saveURL.standardizedFileURL
        let fm = FileManager.default
        let users = readLocalUsers(saveURL: saveURL)
        let deviceSaveURL = URL(fileURLWithPath: saveURL.path + "_device", isDirectory: true)
        let hasDevice = fm.fileExists(atPath: deviceSaveURL.path)
        let hasSync = fm.fileExists(atPath: saveURL.path + ".sync")

        var dirsToMeasure = users.map(\.saveDirURL)
        if hasDevice { dirsToMeasure.append(deviceSaveURL) }

        var totalBytes: Int64 = 0
        var fileCount = 0
        var latestDate: Date?
        var anyExists = false

        for dir in dirsToMeasure where fm.fileExists(atPath: dir.path) {
            anyExists = true
            if let enumerator = fm.enumerator(
                at: dir,
                includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey],
                options: [.skipsHiddenFiles]
            ) {
                for case let url as URL in enumerator {
                    guard let vals = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]),
                          vals.isRegularFile == true else { continue }
                    fileCount += 1
                    totalBytes += Int64(vals.fileSize ?? 0)
                    if let mod = vals.contentModificationDate {
                        if latestDate == nil || mod > latestDate! {
                            latestDate = mod
                        }
                    }
                }
            }
        }

        return SaveSummary(
            saveURL: saveURL,
            exists: anyExists,
            totalBytes: totalBytes,
            fileCount: fileCount,
            lastModified: latestDate,
            users: users,
            hasDeviceSave: hasDevice,
            hasSyncState: hasSync
        )
    }

    /// Backs up all committed save directories (`<base>`, `<base>_user2..8`, `<base>_device`), `<base>.users`,
    /// and any `.size` capacity records (`<base>.size`, `<base>_user2..8.size`, `<base>_device.size`)
    /// into a timestamped backup directory inside `destinationFolder` per `docs/frontends.md`.
    public static func backupSaves(
        for game: GameBundle,
        to destinationFolder: URL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) throws -> URL {
        try backupSaves(
            titleID: game.titleID,
            saveURL: resolveSaveURL(for: game, environment: environment),
            to: destinationFolder
        )
    }

    public static func backupSaves(titleID: String, saveURL: URL, to destinationFolder: URL) throws -> URL {
        let saveURL = saveURL.standardizedFileURL
        let fm = FileManager.default
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withFullDate, .withTime, .withDashSeparatorInDate]
        let stamp = formatter.string(from: Date()).replacingOccurrences(of: ":", with: "-")
        let backupRoot = destinationFolder.appendingPathComponent("\(titleID)-save-\(stamp)", isDirectory: true)
        try fm.createDirectory(at: backupRoot, withIntermediateDirectories: true)

        var itemsToCopy: [URL] = [
            saveURL,
            URL(fileURLWithPath: saveURL.path + ".size"),
            URL(fileURLWithPath: saveURL.path + ".users"),
            URL(fileURLWithPath: saveURL.path + "_device", isDirectory: true),
            URL(fileURLWithPath: saveURL.path + "_device.size")
        ]
        for slot in 2...8 {
            itemsToCopy.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true))
            itemsToCopy.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot).size"))
        }

        for item in itemsToCopy where fm.fileExists(atPath: item.path) {
            let dest = backupRoot.appendingPathComponent(item.lastPathComponent)
            try fm.copyItem(at: item, to: dest)
        }
        return backupRoot
    }

    /// Reads the tail of a game log file (default up to 512 KiB so large logs stay responsive in SwiftUI).
    public static func readLog(at url: URL, maxBytes: Int = 512 * 1024) -> LogSnapshot {
        let fm = FileManager.default
        guard fm.fileExists(atPath: url.path),
              let attrs = try? fm.attributesOfItem(atPath: url.path) else {
            return LogSnapshot(fileURL: url, exists: false, content: "", redLines: [], fileSize: 0, modifiedAt: nil)
        }
        let size = (attrs[.size] as? NSNumber)?.int64Value ?? 0
        let mod = attrs[.modificationDate] as? Date

        guard let handle = try? FileHandle(forReadingFrom: url) else {
            return LogSnapshot(fileURL: url, exists: true, content: "", redLines: [], fileSize: size, modifiedAt: mod)
        }
        defer { try? handle.close() }

        var truncatedPrefix = ""
        if size > Int64(maxBytes) {
            try? handle.seek(toOffset: UInt64(size - Int64(maxBytes)))
            truncatedPrefix = "... (showing last \(maxBytes / 1024) KiB of \(ByteCountFormatter.string(fromByteCount: size, countStyle: .file))) ...\n"
        }
        let data = handle.readDataToEndOfFile()
        var text = String(decoding: data, as: UTF8.self)
        if !truncatedPrefix.isEmpty, let firstNL = text.firstIndex(of: "\n") {
            text = truncatedPrefix + String(text[text.index(after: firstNL)...])
        }
        let reds = text
            .split(whereSeparator: \.isNewline)
            .map(String.init)
            .filter { $0.contains("[RED]") }

        return LogSnapshot(
            fileURL: url,
            exists: true,
            content: text,
            redLines: reds,
            fileSize: size,
            modifiedAt: mod
        )
    }
}
