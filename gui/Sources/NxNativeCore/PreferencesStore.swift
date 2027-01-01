import CoreFoundation
import Foundation

/// Reads and writes saved choices in a built Mac app's preferences domain (`CFBundleIdentifier`),
/// following `docs/frontends.md` ("Saved choices", "The cloud saves folder", "Local users", "LAN play").
public struct PreferencesStore: Sendable {
    public let domain: String

    public init(domain: String) {
        self.domain = domain
    }

    // MARK: - Low-level CFPreferences helpers

    public func readString(forKey key: String) -> String? {
        let cfDomain = domain as CFString
        CFPreferencesAppSynchronize(cfDomain)
        guard let value = CFPreferencesCopyAppValue(key as CFString, cfDomain) else { return nil }
        return value as? String
    }

    public func writeString(_ value: String?, forKey key: String) {
        let cfDomain = domain as CFString
        if let value {
            CFPreferencesSetAppValue(key as CFString, value as CFString, cfDomain)
        } else {
            CFPreferencesSetAppValue(key as CFString, nil, cfDomain)
        }
        CFPreferencesAppSynchronize(cfDomain)
    }

    /// `prewarm.upload`: whether the app contributes its prewarm list (PrewarmUpload.swift; on when unset), read at each start.
    public var prewarmUpload: Bool {
        get {
            let cfDomain = domain as CFString
            CFPreferencesAppSynchronize(cfDomain)
            return (CFPreferencesCopyAppValue("prewarm.upload" as CFString, cfDomain) as? Bool) ?? true
        }
        nonmutating set {
            let cfDomain = domain as CFString
            CFPreferencesSetAppValue("prewarm.upload" as CFString, newValue as CFBoolean, cfDomain)
            CFPreferencesAppSynchronize(cfDomain)
        }
    }

    /// `prewarm.manifest.rows`: pipeline row count recorded by `PrewarmManifestUpdate` (0 when unset).
    public var prewarmManifestRows: Int {
        let cfDomain = domain as CFString
        CFPreferencesAppSynchronize(cfDomain)
        return (CFPreferencesCopyAppValue("prewarm.manifest.rows" as CFString, cfDomain) as? NSNumber)?.intValue ?? 0
    }

    // MARK: - Launcher settings (`launcher.<ENV>`)

    /// Loads effective values for every setting in `settings`, respecting `envOverrides` (from player/bundle `env.txt`).
    public func loadValues(
        for settings: [LauncherSetting],
        envOverrides: [String: String] = [:]
    ) -> [String: String] {
        var result: [String: String] = [:]
        for setting in settings {
            if let fixed = envOverrides[setting.env] {
                result[setting.env] = fixed
                continue
            }
            if let saved = readString(forKey: "launcher.\(setting.env)"), setting.accepts(saved) {
                result[setting.env] = saved
            } else {
                result[setting.env] = setting.defaultValue
            }
        }
        return result
    }

    /// Saves a setting value. Per `docs/frontends.md`, only choices differing from the tested default are kept;
    /// choosing the default again removes the key so newer builds' tested defaults reach the player.
    public func saveSetting(_ setting: LauncherSetting, value: String) {
        let key = "launcher.\(setting.env)"
        if setting.isDefault(value) {
            writeString(nil, forKey: key)
        } else {
            writeString(value, forKey: key)
        }
    }

    /// Removes saved keys for all non-fixed settings ("Reset to tested defaults").
    public func resetToDefaults(settings: [LauncherSetting], fixedKeys: Set<String> = []) {
        for setting in settings where !fixedKeys.contains(setting.env) {
            writeString(nil, forKey: "launcher.\(setting.env)")
        }
    }

    // MARK: - Special preference keys

    public var cloudSavesFolder: String {
        get { readString(forKey: "cloudSaves.folder") ?? "" }
        nonmutating set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            writeString(trimmed.isEmpty ? nil : trimmed, forKey: "cloudSaves.folder")
        }
    }

    /// Saved preselected user slot ("1".."8", key removed for User 1).
    public var selectedUserSlot: Int {
        get {
            guard let raw = readString(forKey: "account.user"),
                  let n = Int(raw), (1...8).contains(n) else { return 1 }
            return n
        }
        nonmutating set {
            if newValue <= 1 {
                writeString(nil, forKey: "account.user")
            } else {
                writeString("\(min(newValue, 8))", forKey: "account.user")
            }
        }
    }

    public var lanPeers: String {
        get { readString(forKey: "launcher.DM_LAN_PEERS") ?? "" }
        nonmutating set {
            writeString(newValue.trimmingCharacters(in: .whitespacesAndNewlines), forKey: "launcher.DM_LAN_PEERS")
        }
    }

    public var keyMap: String {
        get { readString(forKey: "launcher.DM_KEYMAP") ?? "" }
        nonmutating set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            writeString(trimmed.isEmpty ? nil : trimmed, forKey: "launcher.DM_KEYMAP")
        }
    }

    public var padMap: String {
        get { readString(forKey: "launcher.DM_PAD_MAP") ?? "" }
        nonmutating set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            writeString(trimmed.isEmpty ? nil : trimmed, forKey: "launcher.DM_PAD_MAP")
        }
    }

    // MARK: - env.txt parsing (matches dm/mac/launcher.c)

    /// Parses a `KEY=VALUE` env file using the exact trimming/comment rules of `dm/mac/launcher.c`.
    public static func parseEnvFile(at url: URL) -> [String: String] {
        guard let content = try? String(contentsOf: url, encoding: .utf8) else { return [:] }
        return parseEnvText(content)
    }

    public static func parseEnvText(_ text: String) -> [String: String] {
        var out: [String: String] = [:]
        for rawLine in text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline) {
            var line = String(rawLine)
            while line.first == " " || line.first == "\t" { line.removeFirst() }
            while line.last == " " || line.last == "\t" || line.last == "\r" { line.removeLast() }
            guard !line.isEmpty, !line.hasPrefix("#"), let eq = line.firstIndex(of: "=") else { continue }
            var key = String(line[..<eq])
            while key.last == " " || key.last == "\t" { key.removeLast() }
            guard !key.isEmpty else { continue }
            let val = String(line[line.index(after: eq)...])
            if out[key] == nil {
                out[key] = val
            }
        }
        return out
    }

    /// Merges player env.txt over bundle env.txt (player wins, matching `launcher.c`).
    public static func mergedEnvOverrides(playerEnvURL: URL, bundleEnvURL: URL) -> [String: String] {
        var merged = parseEnvFile(at: bundleEnvURL)
        for (k, v) in parseEnvFile(at: playerEnvURL) {
            merged[k] = v
        }
        return merged
    }
}

/// A text field of a page that stays open while the game or its settings window writes the same value: the text, and the
/// saved value it was filled with. Text that differs from it is the player's and stays until it is saved.
public struct SavedField: Equatable, Sendable {
    public var text: String
    private var saved: String

    public init(_ saved: String = "") {
        text = saved
        self.saved = saved
    }

    public var isEdited: Bool { text != saved }

    /// Shows the value saved now, unless there is text that is not saved yet.
    public mutating func reload(_ current: String) {
        if !isEdited { self = SavedField(current) }
    }

    /// Writes only text that was changed here, then shows the value saved now.
    public mutating func save(to store: PreferencesStore, _ key: ReferenceWritableKeyPath<PreferencesStore, String>) {
        if isEdited { store[keyPath: key] = text }
        self = SavedField(store[keyPath: key])
    }
}
