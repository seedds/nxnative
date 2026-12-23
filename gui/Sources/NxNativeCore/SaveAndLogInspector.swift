import Darwin
import Foundation

public enum SaveBackupError: LocalizedError, Equatable, Sendable {
    case destinationInsideSave(destination: URL, source: URL)
    case linkedSaveSource(source: URL)
    case saveChangedDuringBackup

    public var errorDescription: String? {
        switch self {
        case .destinationInsideSave(_, let source):
            return "Backup destination cannot be inside save directory \"\(source.lastPathComponent)\"."
        case .linkedSaveSource(let source):
            return "Cannot back up symbolic link \"\(source.lastPathComponent)\". Point DM_SAVE at the real save folder and remove symbolic links inside save data."
        case .saveChangedDuringBackup:
            return "Save data changed while the backup was being copied. Wait for the game to finish saving and try again."
        }
    }
}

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

    /// Returns display text filtered by `[RED]` status and/or case-insensitive substring match,
    /// returning `content` directly without splitting when no filter is active.
    public func filteredText(redOnly: Bool, search: String) -> String {
        if !redOnly && search.isEmpty {
            return content
        }
        var lines = redOnly
            ? redLines
            : content.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        if !search.isEmpty {
            lines = lines.filter { $0.localizedCaseInsensitiveContains(search) }
        }
        return lines.joined(separator: "\n")
    }
}

public enum SaveAndLogInspector {
    /// Anchors a `DM_SAVE` override (or falls back to `defaultSaveURL`), resolving relative paths against `applicationSupportURL`.
    public static func resolveSaveURL(
        rawOverride: String?,
        defaultSaveURL: URL,
        applicationSupportURL: URL
    ) -> URL {
        guard let rawOverride, !rawOverride.isEmpty else {
            return defaultSaveURL.standardizedFileURL
        }
        if rawOverride.hasPrefix("/") {
            return URL(fileURLWithPath: rawOverride, isDirectory: true).standardizedFileURL
        }
        let baseDir = URL(fileURLWithPath: applicationSupportURL.standardizedFileURL.path, isDirectory: true)
        return URL(fileURLWithPath: rawOverride, isDirectory: true, relativeTo: baseDir).standardizedFileURL
    }

    /// Resolves the active `DM_SAVE` base directory matching `dm/mac/launcher.c`:
    /// inherited `DM_SAVE`, then player `env.txt`, then bundle `env.txt`, then the default `save/` directory.
    /// Relative paths resolve against the game's Application Support directory (where the launcher anchors `DM_SAVE`).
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
        return resolveSaveURL(
            rawOverride: rawOverride,
            defaultSaveURL: defaultSaveURL,
            applicationSupportURL: applicationSupportURL
        )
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

    /// Parses `<DM_SAVE>.users` (`nxnative-users-1` / `nxnative-users-2`) matching `dm/host/hle_account_users.c`.
    /// Missing, unreadable, or malformed registries fall back to User 1 (`Player`), matching `LauncherUsers.swift`.
    public static func readLocalUsers(saveURL: URL) -> [LocalUserProfile] {
        let saveURL = saveURL.standardizedFileURL
        let usersFile = URL(fileURLWithPath: saveURL.path + ".users")
        let fallback = [LocalUserProfile(slot: 1, nickname: "Player", saveDirURL: saveURL)]

        guard let data = try? Data(contentsOf: usersFile) else {
            return fallback
        }
        guard let parsed = parseUsersRegistry(data) else {
            return fallback
        }

        var profiles: [LocalUserProfile] = []
        for bit in 0..<8 where (parsed.mask & (1 << bit)) != 0 {
            let slot = bit + 1
            let defaultNick = slot == 1 ? "Player" : "Player \(slot)"
            let dir = slot == 1
                ? saveURL
                : URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true)
            profiles.append(LocalUserProfile(slot: slot, nickname: parsed.names[slot] ?? defaultNick, saveDirURL: dir))
        }
        return profiles
    }

    private static func isValidNickname(_ nick: String) -> Bool {
        let bytes = Array(nick.utf8)
        guard !bytes.isEmpty, bytes.count <= 32 else { return false }
        if bytes.first == 0x20 || bytes.last == 0x20 { return false }
        for b in bytes where b < 0x80 {
            if b < 0x20 || b == 0x7F { return false }
        }
        return true
    }

    private static func parseUsersRegistry(_ data: Data) -> (mask: UInt32, names: [Int: String])? {
        guard !data.isEmpty, data.count < 2048, !data.contains(0) else { return nil }
        guard String(data: data, encoding: .utf8) != nil else { return nil }

        let bytes = Array(data)
        let nl: UInt8 = 0x0A
        let cr: UInt8 = 0x0D

        var pos = 0
        let firstNL = bytes[pos...].firstIndex(of: nl) ?? bytes.endIndex
        let headerRawLen = firstNL - pos
        guard headerRawLen > 0, headerRawLen < 256 else { return nil }
        var headerEnd = firstNL
        while headerEnd > pos && bytes[headerEnd - 1] == cr { headerEnd -= 1 }
        guard headerEnd > pos,
              let headerLine = String(bytes: bytes[pos..<headerEnd], encoding: .utf8) else { return nil }

        let version: Int
        let rest: Substring
        if headerLine.hasPrefix("nxnative-users-1 ") {
            version = 1
            rest = headerLine.dropFirst("nxnative-users-1 ".count)
        } else if headerLine.hasPrefix("nxnative-users-2 ") {
            version = 2
            rest = headerLine.dropFirst("nxnative-users-2 ".count)
        } else {
            return nil
        }

        let tokens = rest.split(whereSeparator: { $0 == " " || $0 == "\t" })
        guard tokens.count == 1 else { return nil }
        var hexStr = tokens[0]
        if hexStr.hasPrefix("0x") || hexStr.hasPrefix("0X") {
            hexStr = hexStr.dropFirst(2)
        }
        guard !hexStr.isEmpty,
              hexStr.allSatisfy({ $0.isASCII && $0.isHexDigit }),
              let mask = UInt32(hexStr, radix: 16),
              (mask & 1) != 0,
              mask < (1 << 8) else {
            return nil
        }

        var names: [Int: String] = [:]
        var seenName: UInt32 = 0
        pos = firstNL < bytes.endIndex ? firstNL + 1 : bytes.endIndex
        while pos < bytes.endIndex {
            let lineEnd = bytes[pos...].firstIndex(of: nl) ?? bytes.endIndex
            let rawLen = lineEnd - pos
            guard rawLen < 256 else { return nil }
            var trimmedEnd = lineEnd
            while trimmedEnd > pos && bytes[trimmedEnd - 1] == cr { trimmedEnd -= 1 }
            let len = trimmedEnd - pos
            guard len > 0, version >= 2,
                  let line = String(bytes: bytes[pos..<trimmedEnd], encoding: .utf8) else { return nil }
            pos = lineEnd < bytes.endIndex ? lineEnd + 1 : bytes.endIndex

            let lineBytes = Array(line.utf8)
            guard lineBytes.count > 7,
                  line.hasPrefix("name "),
                  lineBytes[5] >= 0x31 && lineBytes[5] <= 0x38,
                  lineBytes[6] == 0x20 else { return nil }
            let slot = Int(lineBytes[5] - 0x30)
            let bit: UInt32 = 1 << UInt32(slot - 1)
            guard (mask & bit) != 0, (seenName & bit) == 0 else { return nil }
            guard let nick = String(bytes: lineBytes[7...], encoding: .utf8),
                  isValidNickname(nick) else { return nil }
            names[slot] = nick
            seenName |= bit
        }

        return (mask: mask, names: names)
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

        var dirsToMeasure: [URL] = [saveURL]
        for slot in 2...8 {
            dirsToMeasure.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true))
        }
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

    private struct PathIdentity: Equatable {
        let dev: dev_t
        let ino: ino_t
        let mode: mode_t
        let size: off_t
        let mtimeSec: Int
        let mtimeNsec: Int
        let ctimeSec: Int
        let ctimeNsec: Int
    }

    private static func committedSaveDirectories(for saveURL: URL) -> [URL] {
        var dirs: [URL] = [
            saveURL,
            URL(fileURLWithPath: saveURL.path + "_device", isDirectory: true)
        ]
        for slot in 2...8 {
            dirs.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true))
        }
        return dirs
    }

    private static func committedSaveItems(for saveURL: URL) -> [URL] {
        var items: [URL] = [
            saveURL,
            URL(fileURLWithPath: saveURL.path + ".size"),
            URL(fileURLWithPath: saveURL.path + ".users"),
            URL(fileURLWithPath: saveURL.path + "_device", isDirectory: true),
            URL(fileURLWithPath: saveURL.path + "_device.size")
        ]
        for slot in 2...8 {
            items.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot)", isDirectory: true))
            items.append(URL(fileURLWithPath: "\(saveURL.path)_user\(slot).size"))
        }
        return items
    }

    private static func canonicalPath(for url: URL) -> String {
        let fm = FileManager.default
        var current = url.standardizedFileURL
        var tail: [String] = []
        while current.path != "/" && !fm.fileExists(atPath: current.path) {
            tail.append(current.lastPathComponent)
            let parent = current.deletingLastPathComponent()
            if parent.path == current.path { break }
            current = parent
        }
        var resolved = current.resolvingSymlinksInPath().standardizedFileURL
        for component in tail.reversed() {
            resolved.appendPathComponent(component)
        }
        let path = resolved.standardizedFileURL.path
        return path.count > 1 && path.hasSuffix("/") ? String(path.dropLast()) : path
    }

    private static func isEqualOrInside(_ candidatePath: String, of directoryPath: String) -> Bool {
        if candidatePath == directoryPath { return true }
        let prefix = directoryPath == "/" ? "/" : directoryPath + "/"
        return candidatePath.hasPrefix(prefix)
    }

    private static func pathIdentity(at url: URL) throws -> PathIdentity? {
        var st = stat()
        if lstat(url.path, &st) == 0 {
            return PathIdentity(
                dev: st.st_dev,
                ino: st.st_ino,
                mode: st.st_mode,
                size: st.st_size,
                mtimeSec: st.st_mtimespec.tv_sec,
                mtimeNsec: st.st_mtimespec.tv_nsec,
                ctimeSec: st.st_ctimespec.tv_sec,
                ctimeNsec: st.st_ctimespec.tv_nsec
            )
        }
        if errno == ENOENT {
            return nil
        }
        throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
    }

    private static func isSymbolicLink(_ mode: mode_t) -> Bool {
        (mode & S_IFMT) == S_IFLNK
    }

    private static func isDirectory(_ mode: mode_t) -> Bool {
        (mode & S_IFMT) == S_IFDIR
    }

    private static func firstSymbolicLink(in directory: URL, reportingUnder sourceDirectory: URL) throws -> URL? {
        let fd = open(directory.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
        if fd < 0 {
            if errno == ELOOP { return sourceDirectory }
            if errno == ENOENT { return nil }
            throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
        }
        guard let dir = fdopendir(fd) else {
            let err = errno
            close(fd)
            throw NSError(domain: NSPOSIXErrorDomain, code: Int(err))
        }
        defer { closedir(dir) }

        while true {
            errno = 0
            guard let entry = readdir(dir) else {
                if errno != 0 {
                    throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
                }
                break
            }
            let nameLen = Int(entry.pointee.d_namlen)
            let name = withUnsafePointer(to: &entry.pointee.d_name) { ptr in
                ptr.withMemoryRebound(to: CChar.self, capacity: nameLen + 1) {
                    FileManager.default.string(withFileSystemRepresentation: $0, length: nameLen)
                }
            }
            if name == "." || name == ".." { continue }
            let child = directory.appendingPathComponent(name, isDirectory: false)
            var st = stat()
            guard lstat(child.path, &st) == 0 else {
                if errno == ENOENT { continue }
                throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
            }
            if isSymbolicLink(st.st_mode) {
                return sourceDirectory.appendingPathComponent(name, isDirectory: false)
            }
            if isDirectory(st.st_mode) {
                let childDir = directory.appendingPathComponent(name, isDirectory: true)
                let reportedDir = sourceDirectory.appendingPathComponent(name, isDirectory: true)
                if let nested = try firstSymbolicLink(in: childDir, reportingUnder: reportedDir) {
                    return nested
                }
            }
        }
        return nil
    }

    private static func createUniqueBackupDirectory(in destinationFolder: URL, baseName: String) throws -> URL {
        let fm = FileManager.default
        try fm.createDirectory(at: destinationFolder, withIntermediateDirectories: true)
        for suffix in 0..<1000 {
            let name = suffix == 0 ? baseName : "\(baseName)-\(suffix)"
            let candidate = destinationFolder.appendingPathComponent(name, isDirectory: true)
            if mkdir(candidate.path, 0o755) == 0 {
                return candidate
            }
            if errno != EEXIST {
                throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
            }
        }
        throw NSError(domain: NSPOSIXErrorDomain, code: Int(EEXIST))
    }

    public static func backupSaves(titleID: String, saveURL: URL, to destinationFolder: URL) throws -> URL {
        try backupSaves(
            titleID: titleID,
            saveURL: saveURL,
            to: destinationFolder,
            copyItem: { src, dst in try FileManager.default.copyItem(at: src, to: dst) }
        )
    }

    static func backupSaves(
        titleID: String,
        saveURL: URL,
        to destinationFolder: URL,
        stamp: String? = nil,
        copyItem: (URL, URL) throws -> Void
    ) throws -> URL {
        let saveURL = saveURL.standardizedFileURL
        let destinationFolder = destinationFolder.standardizedFileURL
        let fm = FileManager.default

        let resolvedDest = canonicalPath(for: destinationFolder)
        for sourceDir in committedSaveDirectories(for: saveURL) {
            let resolvedSource = canonicalPath(for: sourceDir)
            if isEqualOrInside(resolvedDest, of: resolvedSource) {
                throw SaveBackupError.destinationInsideSave(destination: destinationFolder, source: sourceDir)
            }
        }

        let itemsToCopy = committedSaveItems(for: saveURL)
        let before = try itemsToCopy.map { try pathIdentity(at: $0) }
        for (item, identity) in zip(itemsToCopy, before) {
            guard let identity else { continue }
            if isSymbolicLink(identity.mode) {
                throw SaveBackupError.linkedSaveSource(source: item)
            }
            if isDirectory(identity.mode),
               let linkedChild = try firstSymbolicLink(in: item, reportingUnder: item) {
                throw SaveBackupError.linkedSaveSource(source: linkedChild)
            }
        }

        let effectiveStamp: String
        if let stamp {
            effectiveStamp = stamp
        } else {
            let formatter = ISO8601DateFormatter()
            formatter.formatOptions = [.withFullDate, .withTime, .withDashSeparatorInDate]
            effectiveStamp = formatter.string(from: Date()).replacingOccurrences(of: ":", with: "-")
        }

        let backupRoot = try createUniqueBackupDirectory(
            in: destinationFolder,
            baseName: "\(titleID)-save-\(effectiveStamp)"
        )
        do {
            for (item, identity) in zip(itemsToCopy, before) where identity != nil {
                let dest = backupRoot.appendingPathComponent(item.lastPathComponent)
                try copyItem(item, dest)
            }
            let after = try itemsToCopy.map { try pathIdentity(at: $0) }
            guard before == after else {
                throw SaveBackupError.saveChangedDuringBackup
            }
            for (item, identity) in zip(itemsToCopy, before) where identity != nil {
                let dest = backupRoot.appendingPathComponent(item.lastPathComponent)
                guard let copiedIdentity = try pathIdentity(at: dest) else { continue }
                if isSymbolicLink(copiedIdentity.mode) {
                    throw SaveBackupError.linkedSaveSource(source: item)
                }
                if isDirectory(copiedIdentity.mode),
                   let linkedChild = try firstSymbolicLink(in: dest, reportingUnder: item) {
                    throw SaveBackupError.linkedSaveSource(source: linkedChild)
                }
            }
            return backupRoot
        } catch {
            try? fm.removeItem(at: backupRoot)
            throw error
        }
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
