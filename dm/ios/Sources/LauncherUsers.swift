// Shared local account picker and model for both Mac (dm/mac/Launcher.swift) and iOS (dm/ios/Sources/Launcher.swift).
// Backed directly by the host's durable registry (<DM_SAVE>.users via dm/host/hle_account_users.c):
// users added or renamed here are the same Horizon local users seen by ShowUserSelector / ListAllUsers in-game,
// and the chosen slot is stored in UserDefaults ("account.user", "1".."8", removed for User 1) and passed as DM_USER.
import SwiftUI
#if os(macOS)
import AppKit
#elseif canImport(UIKit)
import UIKit
#endif

@_silgen_name("dm_account_users_reload")
private func dm_account_users_reload() -> UInt32
@_silgen_name("dm_account_add_user")
private func dm_account_add_user(_ nick: UnsafePointer<CChar>?) -> Int32
@_silgen_name("dm_account_set_nickname")
private func dm_account_set_nickname(_ user: Int32, _ nick: UnsafePointer<CChar>?) -> Int32
@_silgen_name("dm_account_nick_valid")
private func dm_account_nick_valid(_ nick: UnsafePointer<CChar>?) -> Int32
@_silgen_name("dm_account_nickname")
private func dm_account_nickname(_ user: Int32, _ out: UnsafeMutablePointer<CChar>?, _ cap: Int)
@_silgen_name("dm_account_custom_nickname")
private func dm_account_custom_nickname(_ user: Int32, _ out: UnsafeMutablePointer<CChar>?, _ cap: Int) -> Int32
@_silgen_name("dm_account_parse_user_env")
private func dm_account_parse_user_env(_ value: UnsafePointer<CChar>?) -> Int32
@_silgen_name("dm_account_save_dir")
private func dm_account_save_dir(_ out: UnsafeMutablePointer<CChar>?, _ cap: Int, _ save: UnsafePointer<CChar>?, _ user: Int32) -> Int32

enum AccountUsers {
    static let prefKey = "account.user"
    static let maxUsers = 8

    struct Entry: Identifiable, Hashable {
        let slot: Int          // 0..7
        let name: String       // effective nickname (DM_NICK on slot 0, else custom, else Player / Player N)
        let customName: String // stored custom nickname, or "" when using default
        var number: Int { slot + 1 }
        var id: Int { slot }
    }

    /// Non-nil when DM_USER is fixed (non-empty) by the launch environment or an env.txt file (takes precedence over account.user).
    static func fixedEnvValue() -> String? {
        guard let raw = getenv("DM_USER"), raw[0] != 0 else { return nil }
        return String(cString: raw)
    }

    static func list() -> (users: [Entry], corrupt: Bool) {
        let mask = dm_account_users_reload()
        if mask == 0 { return ([Entry(slot: 0, name: nickname(slot: 0), customName: "")], true) }
        var out: [Entry] = []
        for slot in 0..<maxUsers where (mask & (1 << slot)) != 0 {
            out.append(Entry(slot: slot, name: nickname(slot: slot), customName: customNickname(slot: slot)))
        }
        return (out, false)
    }

    static func nickname(slot: Int) -> String {
        var buf = [CChar](repeating: 0, count: 64)
        dm_account_nickname(Int32(slot), &buf, buf.count)
        return String(cString: buf)
    }

    static func customNickname(slot: Int) -> String {
        var buf = [CChar](repeating: 0, count: 64)
        _ = dm_account_custom_nickname(Int32(slot), &buf, buf.count)
        return String(cString: buf)
    }

    static func isValidNickname(_ name: String) -> Bool {
        name.withCString { dm_account_nick_valid($0) != 0 }
    }

    /// Effective 0-based preselected user slot (0..7): DM_USER from env/env.txt wins, else account.user preference;
    /// invalid or unregistered slots fall back to User 1 (0).
    static func effectiveSlot(defaults: UserDefaults = .standard) -> Int {
        let mask = dm_account_users_reload()
        guard mask != 0 else { return 0 }
        if let env = getenv("DM_USER") {
            let slot = Int(dm_account_parse_user_env(env))
            return (slot >= 0 && (mask & (1 << slot)) != 0) ? slot : 0
        }
        if let saved = defaults.string(forKey: prefKey) {
            let slot = Int(saved.withCString { dm_account_parse_user_env($0) })
            return (slot >= 0 && (mask & (1 << slot)) != 0) ? slot : 0
        }
        return 0
    }

    static func select(_ slot: Int, defaults: UserDefaults = .standard) {
        if slot <= 0 { defaults.removeObject(forKey: prefKey) }
        else { defaults.set("\(slot + 1)", forKey: prefKey) }
    }

    /// Applies the resolved user slot to DM_USER in the current process if not already set in the environment.
    @discardableResult
    static func applyToEnv(defaults: UserDefaults = .standard) -> Int {
        let slot = effectiveSlot(defaults: defaults)
        if getenv("DM_USER") == nil {
            if slot > 0 {
                setenv("DM_USER", "\(slot + 1)", 0)
                fputs("launcher: user \(slot + 1) (\(nickname(slot: slot)))\n", stderr)
            }
        }
        return slot
    }

    /// Committed save directory for `slot` derived from DM_SAVE (<DM_SAVE> for slot 0, <DM_SAVE>_userN for slots 1..7).
    static func saveDir(slot: Int) -> String? {
        guard let save = getenv("DM_SAVE") else { return nil }
        var buf = [CChar](repeating: 0, count: 1024)
        guard dm_account_save_dir(&buf, buf.count, save, Int32(slot)) == 0 else { return nil }
        return String(cString: buf)
    }

    static func addUser(name: String?) -> Int? {
        let trimmed = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let slot: Int32 = trimmed.isEmpty
            ? dm_account_add_user(nil)
            : trimmed.withCString { dm_account_add_user($0) }
        return slot >= 0 ? Int(slot) : nil
    }

    static func rename(slot: Int, name: String?) -> Bool {
        let trimmed = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let rc: Int32 = trimmed.isEmpty
            ? dm_account_set_nickname(Int32(slot), nil)
            : trimmed.withCString { dm_account_set_nickname(Int32(slot), $0) }
        return rc == 0
    }

    static func displayLabel(_ entry: Entry, among all: [Entry]) -> String {
        let duplicate = all.contains { $0.slot != entry.slot && $0.name == entry.name }
        return duplicate ? "\(entry.name) (User \(entry.number))" : entry.name
    }
}

/// Switch-style User row shared by the Mac settings window and the iOS launcher.
struct AccountUserRow: View {
    var checking = false
    @State private var users: [AccountUsers.Entry] = []
    @State private var corrupt = false
    @State private var selectedSlot = 0
    private let fixedEnv = AccountUsers.fixedEnvValue()

    #if !os(macOS)
    @State private var showingAdd = false
    @State private var showingRename = false
    @State private var nameInput = ""
    @State private var errorNote = ""
    #endif

    private var activeEntry: AccountUsers.Entry {
        users.first { $0.slot == selectedSlot } ?? AccountUsers.Entry(slot: 0, name: AccountUsers.nickname(slot: 0), customName: "")
    }

    private var activeLabel: String {
        AccountUsers.displayLabel(activeEntry, among: users)
    }

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "person.crop.circle", changed: fixedEnv == nil && selectedSlot > 0, changedHelp: "Non-default user selected") {
                HStack(spacing: 6) {
                    Text("User").opacity(fixedEnv == nil ? 1 : 0.5)
                    InfoButton(
                        title: "User",
                        text: "Chooses who plays when the game starts. Each user keeps separate account save data and cloud sync; games that show an in-game user picker see all users together."
                    )
                }
                if fixedEnv != nil {
                    #if os(macOS)
                    Text("Set at launch or by an env file (User \(selectedSlot + 1))").font(.footnote).foregroundStyle(.secondary)
                    #else
                    Text("Set in env.txt (User \(selectedSlot + 1))").font(.footnote).foregroundStyle(.secondary)
                    #endif
                } else if corrupt {
                    Text("User list could not be read; using User 1.").font(.footnote).foregroundStyle(.secondary)
                } else if selectedSlot > 0 || users.count > 1 {
                    Text("User \(selectedSlot + 1) of \(users.count)").font(.footnote).foregroundStyle(.secondary)
                }
                #if !os(macOS)
                if !errorNote.isEmpty {
                    Text(errorNote).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                #endif
            }
            Spacer(minLength: 8)
            Menu {
                ForEach(users) { u in
                    Button {
                        AccountUsers.select(u.slot)
                        selectedSlot = u.slot
                    } label: {
                        if u.slot == selectedSlot {
                            Label(AccountUsers.displayLabel(u, among: users), systemImage: "checkmark")
                        } else {
                            Text(AccountUsers.displayLabel(u, among: users))
                        }
                    }
                }
                if !corrupt {
                    Divider()
                    if users.count < AccountUsers.maxUsers {
                        Button("Add User…", action: beginAdd)
                    }
                    Button("Rename…", action: beginRename)
                }
                #if os(macOS)
                if let dir = AccountUsers.saveDir(slot: selectedSlot) {
                    Divider()
                    Button("Show Save in Finder") { showSaveInFinder(dir) }
                }
                #endif
            } label: {
                Text(activeLabel)
            }
            .fixedSize()
            .disabled(fixedEnv != nil || checking)
        }
        .onAppear(perform: reload)
        #if os(macOS)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in reload() }
        #else
        .alert("Add User", isPresented: $showingAdd) {
            TextField("Name (optional)", text: $nameInput)
            Button("Add", action: commitAddIOS)
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Up to 32 UTF-8 bytes. Leave blank for Player \(nextFreeNumber()).")
        }
        .alert("Rename User \(selectedSlot + 1)", isPresented: $showingRename) {
            TextField("Name (blank for default)", text: $nameInput)
            Button("Save", action: commitRenameIOS)
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(renamePromptText())
        }
        #endif
    }

    private func reload() {
        let state = AccountUsers.list()
        users = state.users
        corrupt = state.corrupt
        selectedSlot = AccountUsers.effectiveSlot()
    }

    private func nextFreeNumber() -> Int {
        let taken = Set(users.map(\.slot))
        for i in 1..<AccountUsers.maxUsers where !taken.contains(i) { return i + 1 }
        return AccountUsers.maxUsers
    }

    private func renamePromptText() -> String {
        let base = "Up to 32 UTF-8 bytes. Leave blank for \(selectedSlot == 0 ? "Player" : "Player \(selectedSlot + 1)")."
        if selectedSlot == 0, let nick = getenv("DM_NICK"), nick[0] != 0 {
            return base + " DM_NICK in the environment currently overrides User 1."
        }
        return base
    }

    #if os(macOS)
    private func beginAdd() {
        let alert = NSAlert()
        alert.messageText = "Add User"
        alert.informativeText = "Optional nickname (up to 32 UTF-8 bytes). Leave blank for Player \(nextFreeNumber())."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 240, height: 24))
        field.placeholderString = "Player \(nextFreeNumber())"
        alert.accessoryView = field
        alert.addButton(withTitle: "Add")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let trimmed = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && !AccountUsers.isValidNickname(trimmed) {
            showMacError(title: "Invalid name", text: "Names must be 1 to 32 UTF-8 bytes without control characters.")
            return
        }
        guard let slot = AccountUsers.addUser(name: trimmed.isEmpty ? nil : trimmed) else {
            showMacError(title: "Could not add user", text: "The user list could not be saved.")
            return
        }
        AccountUsers.select(slot)
        reload()
    }

    private func beginRename() {
        let entry = activeEntry
        let alert = NSAlert()
        alert.messageText = "Rename User \(entry.number)"
        alert.informativeText = renamePromptText()
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 240, height: 24))
        field.stringValue = entry.customName
        field.placeholderString = entry.slot == 0 ? "Player" : "Player \(entry.number)"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let trimmed = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && !AccountUsers.isValidNickname(trimmed) {
            showMacError(title: "Invalid name", text: "Names must be 1 to 32 UTF-8 bytes without control characters.")
            return
        }
        guard AccountUsers.rename(slot: entry.slot, name: trimmed.isEmpty ? nil : trimmed) else {
            showMacError(title: "Could not rename user", text: "The user list could not be saved.")
            return
        }
        reload()
    }

    private func showMacError(title: String, text: String) {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.runModal()
    }

    private func showSaveInFinder(_ dir: String) {
        let url = URL(fileURLWithPath: dir)
        if FileManager.default.fileExists(atPath: dir) {
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } else {
            NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: url.deletingLastPathComponent().path)
        }
    }
    #else
    private func beginAdd() {
        errorNote = ""
        nameInput = ""
        showingAdd = true
    }

    private func beginRename() {
        errorNote = ""
        nameInput = activeEntry.customName
        showingRename = true
    }

    private func commitAddIOS() {
        let trimmed = nameInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && !AccountUsers.isValidNickname(trimmed) {
            errorNote = "Names must be 1 to 32 UTF-8 bytes without control characters."
            return
        }
        guard let slot = AccountUsers.addUser(name: trimmed.isEmpty ? nil : trimmed) else {
            errorNote = "The user could not be saved."
            return
        }
        AccountUsers.select(slot)
        reload()
    }

    private func commitRenameIOS() {
        let trimmed = nameInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && !AccountUsers.isValidNickname(trimmed) {
            errorNote = "Names must be 1 to 32 UTF-8 bytes without control characters."
            return
        }
        guard AccountUsers.rename(slot: selectedSlot, name: trimmed.isEmpty ? nil : trimmed) else {
            errorNote = "The name could not be saved."
            return
        }
        reload()
    }
    #endif
}
