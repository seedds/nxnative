// Mac launcher: the Mods section of the settings window, and what it puts into the game's environment. A mod is a folder in <DM_ROOT>/mods (for a Mac app
// ~/Library/Application Support/nxnative/<title ID>/mods) holding a romfs/ folder of files that replace the game's own, and optionally an Atmosphère exefs/ whose code
// scripts/prepare_mod.py prepared into exefs/nxnative/, and a mod.json naming it (docs/settings.md, Mods). The ticked folders are a saved choice, launcher.DM_MODS in the
// app's preferences (folder names joined by ':'), read on windowed and no-window launches; DM_MODS in the launch environment or an env file sets them instead, and a
// DM_ROMFS_OVERLAY there replaces the whole section. At launch the ticked mods' romfs folders go into DM_ROMFS_OVERLAY, the higher priority first (the host reads
// the first folder that has a file, hle_fs.c, and loads prepared code plugins of the same folders, hle_exl.c). Nothing here knows a game.
import AppKit
import SwiftUI

/// One folder of the mods folder, as the section lists it
struct InstalledMod: Identifiable, Equatable {
    let folder: String          // the folder's name: what launcher.DM_MODS and DM_MODS name
    let name: String            // mod.json's name, else the folder's
    let description: String?
    let includes: [String]      // mod.json's includes: the mods merged into this one
    let priority: Int           // mod.json's priority: a higher one wins a file two ticked mods both have
    let romfs: String           // <mod>/romfs, as DM_ROMFS_OVERLAY takes it
    let code: Bool              // an exefs/subsdk<N>: code the host loads only once prepared
    let codeReady: Bool         // exefs/nxnative/ (scripts/prepare_mod.py)
    let problem: String?        // why the mod cannot be ticked; nil: it can
    var id: String { folder }
    var usable: Bool { problem == nil }
}

/// mod.json: every field optional, and a field of another type is left out
private struct ModManifest: Decodable {
    var name: String?
    var description: String?
    var priority: Int?
    var includes: [String]?

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try? c.decodeIfPresent(String.self, forKey: .name)
        description = try? c.decodeIfPresent(String.self, forKey: .description)
        priority = try? c.decodeIfPresent(Int.self, forKey: .priority)
        includes = try? c.decodeIfPresent([String].self, forKey: .includes)
    }
    private enum CodingKeys: String, CodingKey { case name, description, priority, includes }
}

enum Mods {
    static let env = "DM_MODS"
    static let prefKey = "launcher.DM_MODS"
    static let manifest = "mod.json"

    /// The mods folder: <DM_ROOT>/mods, as launcher.c sets DM_ROOT (an environment's DM_ROOT wins there too)
    static func folder() -> String {
        if let root = getenv("DM_ROOT").map({ String(cString: $0) }), !root.isEmpty { return root + "/mods" }
        let id = Bundle.main.object(forInfoDictionaryKey: "DMTitleID") as? String ?? "unknown"
        return NSHomeDirectory() + "/Library/Application Support/nxnative/\(id)/mods"
    }

    /// The mods in `dir`, in overlay order: the higher priority first, then by folder name. Folders starting with '.' or '_' and files are not mods
    static func scan(_ dir: String) -> [InstalledMod] {
        let fm = FileManager.default
        guard let names = try? fm.contentsOfDirectory(atPath: dir) else { return [] }
        func isDir(_ p: String) -> Bool { var d: ObjCBool = false; return fm.fileExists(atPath: p, isDirectory: &d) && d.boolValue }
        var mods: [InstalledMod] = []
        for folder in names where !folder.hasPrefix(".") && !folder.hasPrefix("_") {
            let root = dir + "/" + folder
            guard isDir(root) else { continue }
            let m = (try? Data(contentsOf: URL(fileURLWithPath: root + "/" + manifest))).flatMap { try? JSONDecoder().decode(ModManifest.self, from: $0) }
            let exefs = (try? fm.contentsOfDirectory(atPath: root + "/exefs")) ?? []
            let code = exefs.contains { $0.hasPrefix("subsdk") }
            let hasRomfs = isDir(root + "/romfs")
            let problem: String? =
                folder.contains(":") ? "Rename this folder: a mod's folder name cannot have a colon or a slash." :
                !hasRomfs && !code ? "No romfs folder inside: put the mod's romfs folder directly in this folder." : nil
            let name = m?.name.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 } ?? folder
            let description = m?.description.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
            mods.append(InstalledMod(folder: folder, name: name, description: description, includes: m?.includes ?? [], priority: m?.priority ?? 0,
                                     romfs: root + "/romfs", code: code, codeReady: isDir(root + "/exefs/nxnative"), problem: problem))
        }
        return mods.sorted { $0.priority != $1.priority ? $0.priority > $1.priority : $0.folder.localizedStandardCompare($1.folder) == .orderedAscending }
    }

    /// Folder names from a saved choice or DM_MODS: separated by ':', empty names left out
    static func names(_ s: String?) -> [String] { (s ?? "").split(separator: ":").map(String.init).filter { !$0.isEmpty } }

    /// The ticked mods' romfs folders in overlay order, for DM_ROMFS_OVERLAY; "" with none
    static func overlay(_ ticked: [String], in mods: [InstalledMod]) -> String {
        let set = Set(ticked)
        return mods.filter { $0.usable && set.contains($0.folder) }.map(\.romfs).joined(separator: ":")
    }

    /// What fixes the section, when the launch environment or an env file does: DM_ROMFS_OVERLAY replaces it, DM_MODS ticks for it
    static func fixedBy() -> String? {
        if let v = getenv("DM_ROMFS_OVERLAY"), v.pointee != 0 { return "DM_ROMFS_OVERLAY" }
        if getenv("DM_MODS") != nil { return env }
        return nil
    }

    /// The ticked folders as the next start takes them: DM_MODS if set, else the saved choice unless DM_SAVED_CHOICES=0
    static func ticked(defaults: UserDefaults = .standard) -> [String] {
        if let v = getenv("DM_MODS") { return names(String(cString: v)) }
        if let off = getenv("DM_SAVED_CHOICES"), String(cString: off) == "0" { return [] }
        return names(defaults.string(forKey: prefKey))
    }

    /// Saves the ticked folders (in overlay order); none removes the key, the tested default
    static func save(_ ticked: [String], in mods: [InstalledMod], defaults: UserDefaults = .standard) {
        let set = Set(ticked)
        let s = mods.filter { set.contains($0.folder) }.map(\.folder).joined(separator: ":")
        if s.isEmpty { defaults.removeObject(forKey: prefKey) } else { defaults.set(s, forKey: prefKey) }
    }

    /// At launch, with or without the window: the ticked mods into DM_ROMFS_OVERLAY. Returns the value set, nil when nothing was set
    @discardableResult
    static func apply(defaults: UserDefaults = .standard, dir: String? = nil) -> String? {
        if let v = getenv("DM_ROMFS_OVERLAY"), v.pointee != 0 {
            fputs("launcher: mods: DM_ROMFS_OVERLAY is set (environment or env.txt), the Mods section is not used\n", stderr)
            return nil
        }
        let ticked = ticked(defaults: defaults)
        guard !ticked.isEmpty else { return nil }
        let mods = scan(dir ?? folder())
        for name in ticked {
            guard let m = mods.first(where: { $0.folder == name }) else { fputs("launcher: mods: \(name) is ticked but not installed: left out\n", stderr); continue }
            if let p = m.problem { fputs("[RED] launcher: mods: \(name) left out: \(p)\n", stderr) }
            else if m.code && !m.codeReady { fputs("[RED] launcher: mods: \(name) has code that is not prepared (scripts/prepare_mod.py): only its files load\n", stderr) }
        }
        let value = overlay(ticked, in: mods)
        guard !value.isEmpty else { return nil }
        setenv("DM_ROMFS_OVERLAY", value, 1)
        fputs("launcher: env DM_ROMFS_OVERLAY=\(value) (mods)\n", stderr)
        return value
    }
}

/// The Mods box of the main page: a checkbox for each installed mod, or "No mods installed" and a button that opens the folder
struct ModsBox: View {
    @State private var mods: [InstalledMod] = Mods.scan(Mods.folder())
    @State private var ticked: Set<String> = Set(Mods.ticked())
    private let fixed = Mods.fixedBy()
    private let dir = Mods.folder()

    var body: some View {
        Box {
            HStack(spacing: 12) {
                RowLabel(icon: "puzzlepiece.extension", changed: fixed == nil && mods.contains { ticked.contains($0.folder) && $0.usable }, changedHelp: "Mods on") {
                    HStack(spacing: 6) {
                        Text("Mods")
                        InfoButton(title: "Mods", text: "Mods change the game's files. Put each mod's folder (with its romfs folder inside) in this game's mods folder, tick the ones you want, and press Play. A save is backed up at each start.")
                    }
                    Group {
                        if fixed == "DM_ROMFS_OVERLAY" { Text("Set by DM_ROMFS_OVERLAY (env.txt or at launch)") }
                        else if fixed != nil { Text("Chosen by DM_MODS (env.txt or at launch)") }
                        else if mods.isEmpty { Text("No mods installed") }
                    }
                    .font(.footnote).foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
                Button(mods.isEmpty ? "Open Mods Folder" : "Show in Finder", action: openFolder)
            }
            if fixed != "DM_ROMFS_OVERLAY" {
                ForEach(mods) { mod in ModLine(mod: mod, on: binding(mod)).disabled(fixed != nil || !mod.usable) }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in mods = Mods.scan(dir) }
    }

    private func binding(_ mod: InstalledMod) -> Binding<Bool> {
        Binding(get: { mod.usable && ticked.contains(mod.folder) }, set: { on in
            if on { ticked.insert(mod.folder) } else { ticked.remove(mod.folder) }
            Mods.save(Array(ticked), in: mods)
        })
    }

    private func openFolder() {
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: dir, isDirectory: true))
    }
}

private struct ModLine: View {
    let mod: InstalledMod
    @Binding var on: Bool

    private var notes: [String] {
        var n: [String] = []
        if let p = mod.problem { n.append(p) }
        if let d = mod.description { n.append(d) }
        if !mod.includes.isEmpty { n.append("Includes " + ListFormatter.localizedString(byJoining: mod.includes)) }
        if mod.code && !mod.codeReady && mod.usable { n.append("Its code is not prepared (scripts/prepare_mod.py): only its files load.") }
        return n
    }

    var body: some View {
        Toggle(isOn: $on) {
            VStack(alignment: .leading, spacing: 2) {
                Text(mod.name).lineLimit(2)
                ForEach(notes, id: \.self) { Text($0).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
            }
            .padding(.leading, 4)
        }
        .toggleStyle(.checkbox)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.leading, 30)
        .help(mod.folder)
    }
}
