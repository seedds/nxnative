// Launcher: the settings screen shown before the game starts (front_ios.m dm_show_launcher). Its settings come from the app's dm/launcher.json (an app of several programs: dm/p<N>/launcher.json),
// which build_ipa.sh writes for this game from dm/games/settings.tsv (dm/games/settings.py): each sets an environment variable the host reads when the game starts. A variable an env file set
// (Documents/env.txt, the bundle's dm/env.txt; main.m lists them in DM_ENV_FILE_KEYS) is shown but kept. Shares the Switch-style card/row system and Basic/Advanced split with the Mac settings
// window (LauncherRow.swift). Choices that differ from the game's default are kept in UserDefaults; Reset to Tested Defaults shows the defaults, and Play then forgets them. DM_LAUNCHER=0 in
// Documents/env.txt starts the game at once with the saved choices; DM_SAVED_CHOICES=0 ignores them (and keeps them).
import SwiftUI
import UIKit
import UniformTypeIdentifiers
import os

private func info(_ key: String) -> Any? { Bundle.main.object(forInfoDictionaryKey: key) }

/// Cloud saves: an iCloud Drive folder shared with the Mac app (chosen in its settings window's
/// Cloud saves row too). The host brings the save in from there when the game starts and
/// sends it there after each save (dm/host/save_sync.h); the folder is a bookmark (CloudSaves.m).
private struct IOSCloudSavesRow: View {
    let checking: Bool
    let folder: String
    let note: String
    let choose: () -> Void
    let clear: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "icloud", changed: !folder.isEmpty, changedHelp: "Cloud saves enabled") {
                HStack(spacing: 6) {
                    Text("Cloud saves")
                    InfoButton(title: "Cloud saves",
                               text: "Choose a folder in iCloud Drive, and the same one in the Mac app's Cloud saves. The save comes in when the game starts and goes out after each save; a save that is replaced is kept in save-backups.")
                }
                if !folder.isEmpty {
                    Text((folder as NSString).lastPathComponent)
                        .font(.footnote).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                }
                if !note.isEmpty {
                    Text(note).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            if folder.isEmpty {
                Button("Choose Folder…", action: choose).disabled(checking)
            } else {
                Menu("Change…") {
                    Button("Choose Another Folder…", action: choose)
                    Button("Turn Off Cloud Saves", role: .destructive, action: clear)
                }
                .disabled(checking)
                .fixedSize()
            }
        }
    }
}

private struct LauncherView: View {
    @ObservedObject var m: LauncherModel
    let play: () -> Void
    @State private var memory = os_proc_available_memory()
    @State private var inAdvanced = false
    @State private var checking = false
    @State private var check = 0   // which Play the running check is for: one the player went on from without it is dropped
    @State private var report: SaveSyncReport?
    @State private var asking: SaveSyncReport.Step?
    @State private var pickingCloudFolder = false
    @State private var cloudFolder = ""
    @State private var cloudNote = ""
    @State private var saveMessage: String?
    @State private var importing = false
    @State private var exported: ShareItem?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let publisher: String? = LauncherPublisher.read()

    private var advancedChangedCount: Int {
        m.settings.filter { !$0.basic && !m.fixed.contains($0.env) && !$0.isDefault(m.values[$0.env] ?? $0.def) }.count
    }

    private func openAdvanced() {
        if reduceMotion { inAdvanced = true } else { withAnimation(.snappy(duration: 0.24, extraBounce: 0)) { inAdvanced = true } }
    }

    private func closeAdvanced() {
        if reduceMotion { inAdvanced = false } else { withAnimation(.snappy(duration: 0.24, extraBounce: 0)) { inAdvanced = false } }
    }

    var body: some View {
        GeometryReader { geometry in
            // Landscape: the game's tile, name and Play on the left third, the settings beside them; upright (Rotation, an iPad turned), the header above the settings
            if geometry.size.width >= geometry.size.height {
                HStack(spacing: 0) {
                    header(icon: 96)
                        .padding(16)
                        .frame(width: geometry.size.width / 3, height: geometry.size.height)
                    settingsPane.frame(width: geometry.size.width * 2 / 3)
                }
            } else {
                VStack(spacing: 0) {
                    header(icon: 72).padding(.horizontal, 16).padding(.vertical, 12)
                    settingsPane
                }
            }
        }
        .background(Surface.ground.ignoresSafeArea())
        .preferredColorScheme(.dark)
        // Native fileImporter above the landscape/portrait split: presents UIDocumentPickerViewController directly (not embedded as a child of a SwiftUI sheet host), avoids per-row Section modifiers (LNPANDY/NX2Apple#315), and keeps picker identity across orientation changes (seedds/nxnative#3278).
        .fileImporter(isPresented: $pickingCloudFolder, allowedContentTypes: [.folder]) { result in
            switch result {
            case .success(let url):
                if dm_store_cloud_saves(url) {
                    cloudNote = "Saved. The game uses this folder when you press Play."
                    refreshCloudSaves()
                } else {
                    cloudNote = "That folder could not be remembered — try a different one."
                }
            case .failure(let error):
                let ns = error as NSError
                if error is CancellationError || (ns.domain == NSCocoaErrorDomain && ns.code == NSUserCancelledError) { return }
                fputs("launcher: cloud-save folder picker failed: \(error.localizedDescription)\n", stderr)
                cloudNote = "That folder could not be opened — try a different one."
            }
        }
        .confirmationDialog(SaveSyncReport.chooseTitle, isPresented: isAsking(.choose), titleVisibility: .visible, presenting: report) { r in
            Button(r.localLabel(here: "iPhone")) { go(r.localChoice) }
            Button(r.cloudLabel) { go(r.cloudChoice) }
            Button("Cancel", role: .cancel) {}
        } message: { r in Text(r.chooseMessage(here: "iPhone")) }
        .confirmationDialog(SaveSyncReport.unreadableTitle, isPresented: isAsking(.unreadable), titleVisibility: .visible, presenting: report) { r in
            Button("Play This iPhone's Save") { go("offline") }   // the mount does not wait for the cloud again
            Button("Try Again") { DispatchQueue.main.async { start() } }
            Button("Cancel", role: .cancel) {}
        } message: { r in Text(r.unreadableMessage(here: "iPhone")) }
        .confirmationDialog(SaveSyncReport.missingTitle, isPresented: isAsking(.missing), titleVisibility: .visible, presenting: report) { r in
            Button("Try Again") { DispatchQueue.main.async { start() } }
            Button("Play Without Sending") { go("offline") }   // this iPhone's save, not sent: the next start compares again
            Button(r.sendLabel(here: "iPhone"), role: .destructive) { go(r.localChoice) }   // local:none
            Button("Cancel", role: .cancel) {}
        } message: { r in Text(r.missingMessage(here: "iPhone")) }
        .task {
            while !Task.isCancelled {
                memory = os_proc_available_memory()
                try? await Task.sleep(for: .seconds(2))
            }
        }
        .fileImporter(isPresented: $importing, allowedContentTypes: [SaveData.contentType], allowsMultipleSelection: false) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first else { return }
                Task { @MainActor in   // a save can be hundreds of megabytes: pack it off the main thread
                    let scoped = url.startAccessingSecurityScopedResource()   // held until the import is done: the picker's file may be temporary
                    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                    do {
                        try await Task.detached { try SaveData.importArchive(from: url) }.value
                        saveMessage = "Save data imported. The game starts with it."
                    } catch { saveMessage = error.localizedDescription }
                }
            case .failure(let error): saveMessage = error.localizedDescription
            }
        }
        .sheet(item: $exported) { ShareSheet(url: $0.url) }
        .alert("Save data", isPresented: Binding(get: { saveMessage != nil }, set: { if !$0 { saveMessage = nil } })) {
            Button("OK", role: .cancel) {}
        } message: { Text(saveMessage ?? "") }
        // Rotation turns the screen as soon as it is picked, before Play (front_ios.m dm_rotation_set); the saved pick at once when the screen shows
        .onAppear {
            refreshCloudSaves()
            LanPlay.follow(m)
            if let v = m.values["DM_ROTATION"] { dm_rotation_set(v) }
        }
        .onChange(of: m.values["DM_NETWORK"] ?? "") { _, _ in LanPlay.follow(m) }
        .onChange(of: m.values["DM_ROTATION"]) { _, v in if let v { dm_rotation_set(v) } }
    }

    private func refreshCloudSaves() {
        var stale: ObjCBool = false
        cloudFolder = dm_cloud_saves_path(&stale) ?? ""
        if stale.boolValue && cloudFolder.isEmpty {
            cloudNote = "The folder you chose before is no longer readable. Please choose it again."
        }
    }

    private func header(icon size: CGFloat) -> some View {
        VStack(spacing: size > 72 ? 14 : 8) {
            GameIcon(art: appIcon().map { Image(uiImage: $0) }, side: size)
            Text((info("CFBundleDisplayName") as? String) ?? "Game")
                .font(.system(.title, design: .rounded).weight(.bold)).multilineTextAlignment(.center).lineLimit(3)
            Text(([Self.publisher] + ["Ver. \((info("CFBundleShortVersionString") as? String) ?? "1.0")"]).compactMap { $0 }.joined(separator: " · "))
                .font(.callout).foregroundStyle(.secondary).lineLimit(1)
            playButton
        }
    }

    private var settingsPane: some View {
        ZStack {
            if inAdvanced {
                advancedPage
                    .transition(reduceMotion ? .opacity : .asymmetric(insertion: .move(edge: .trailing), removal: .move(edge: .trailing)))
            } else {
                mainPage
                    .transition(reduceMotion ? .opacity : .asymmetric(insertion: .move(edge: .leading), removal: .move(edge: .leading)))
            }
        }
        .clipped()
    }

    private var mainPage: some View {
        ScrollView {
            VStack(spacing: 12) {
                Box {
                    ForEach(m.settings.filter { $0.basic && m.visible($0) }) { SettingLine($0, m).equatable() }
                    AccountUserRow(checking: checking)
                    IOSCloudSavesRow(
                        checking: checking,
                        folder: cloudFolder,
                        note: cloudNote,
                        choose: { pickingCloudFolder = true },
                        clear: { dm_clear_cloud_saves(); refreshCloudSaves(); cloudNote = "" }
                    )
                }
                Box {
                    saveDataRow(icon: "square.and.arrow.up", title: "Export Save Data…") { exportSave() }
                    saveDataRow(icon: "square.and.arrow.down", title: "Import Save Data…") { importing = true }
                    Text("Export keeps a copy of the game's last save as a file. Import replaces this device's save with one; the replaced save is kept beside it.")
                        .font(.footnote).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if PrewarmManifestUpdate.available || PrewarmUpload.available {
                    Box {
                        if PrewarmManifestUpdate.available { PrewarmManifestRow() }
                        if PrewarmUpload.available { PrewarmUploadRow() }
                    }
                }
                Box(inset: false) {
                    AdvancedNavRow(changed: advancedChangedCount, open: openAdvanced)
                }
                Box {
                    HStack(spacing: 12) {
                        RowLabel(icon: "memorychip") { Text("Memory available") }
                        Spacer(minLength: 8)
                        Text(ByteCountFormatter.string(fromByteCount: Int64(memory), countStyle: .memory))
                            .monospacedDigit().foregroundStyle(.secondary)
                    }
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 16)
        }
        .scrollBounceBehavior(.basedOnSize)
    }

    private var advancedPage: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Button(action: closeAdvanced) {
                    Label("Back", systemImage: "chevron.left")
                }
                .accessibilityLabel("Back to game settings")
                Text("Advanced settings").font(.headline).lineLimit(1)
                Spacer(minLength: 8)
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .background(Surface.ground)
            .overlay(alignment: .bottom) { Divider() }
            ScrollView {
                AdvancedSettingsContent(m: m)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
    }

    private func saveDataRow(icon: String, title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                RowLabel(icon: icon) { Text(title) }
                Spacer(minLength: 8)
                Image(systemName: "chevron.right").font(.system(size: 11, weight: .semibold)).foregroundStyle(.tertiary).accessibilityHidden(true)
            }
            .contentShape(.rect)
        }
        .buttonStyle(PressRow())
    }

    private func exportSave() {
        Task { @MainActor in
            do {
                let url = try SaveData.defaultExportURL()
                try await Task.detached { try SaveData.export(to: url) }.value
                exported = ShareItem(url: url)
            } catch { saveMessage = error.localizedDescription }
        }
    }

    @ViewBuilder var playButton: some View {
        let button = Button(action: start) {
            Label("Play", systemImage: "play.fill").font(.system(.title3, design: .rounded).weight(.semibold)).frame(maxWidth: 220)
        }.controlSize(.large).disabled(checking)
        if #available(iOS 26.0, *) { button.buttonStyle(.glassProminent) } else { button.buttonStyle(.borderedProminent) }
        if checking {
            VStack(spacing: 6) {
                HStack(spacing: 6) { ProgressView(); Text("Checking the cloud save…").font(.callout).foregroundStyle(.secondary) }
                Button("Play Without It") { check += 1; go("offline") }.font(.callout)
            }
        }
    }

    private func isAsking(_ step: SaveSyncReport.Step) -> Binding<Bool> {
        Binding(get: { asking == step }, set: { if !$0 && asking == step { asking = nil } })
    }

    /// Play, once the cloud's save is compared with this iPhone's (save_sync_report, SaveSyncReport): a save that changed on both sides is the player's pick, not the
    /// newer file's, and a cloud save that did not come is said so before the game starts without it.
    private func start() {
        dm_cloud_saves_env()   // DM_SAVE_SYNC from the picked folder, as the game's mount will read it (front_ios.m calls it again at the start)
        let folder = getenv("DM_SAVE_SYNC").map { String(cString: $0) }
        guard let folder, SaveSyncReport.syncEnabled(folder) else { go(nil); return }
        check += 1; checking = true; asking = nil
        let mine = check
        DispatchQueue.global(qos: .userInitiated).async {
            let r = Self.compare(folder: folder)
            DispatchQueue.main.async {
                guard checking, check == mine else { return }   // the player played without it
                checking = false
                switch SaveSyncReport.step(r) {
                case .play(let choice): go(choice)
                case let step: report = r; asking = step
                }
            }
        }
    }

    /// Blocks while the cloud's file downloads (SaveSyncReport.waitMs at most). nil: no report (the host then decides as it always did)
    private static func compare(folder: String) -> SaveSyncReport? {
        // getenv, not ProcessInfo.environment: main.m sets DM_SAVE and applies env.txt after that snapshot
        let slot = AccountUsers.effectiveSlot()
        guard let save = AccountUsers.saveDir(slot: slot) else { fputs("launcher: save sync: no DM_SAVE\n", stderr); return nil }
        var buf = [CChar](repeating: 0, count: 1024)
        let r = save.withCString { savePtr in
            folder.withCString { save_sync_report_user(savePtr, dm_save_title(), $0, Int32(slot), SaveSyncReport.waitMs, &buf, buf.count) }
        }
        guard r == 0 else {
            fputs("launcher: save sync: no report on \(save)\n", stderr)
            return nil
        }
        let line = String(cString: buf)
        fputs("launcher: save sync: \(line)\n", stderr)
        return SaveSyncReport(line: line)
    }

    private func go(_ choice: String?) {
        asking = nil
        AccountUsers.applyToEnv()
        if let choice { setenv("DM_SAVE_SYNC_CHOICE", choice, 1); fputs("launcher: DM_SAVE_SYNC_CHOICE=\(choice)\n", stderr) }
        play()
    }

    private func appIcon() -> UIImage? {
        if let i = UIImage(named: "AppIcon") { return i }
        guard let icons = info("CFBundleIcons") as? [String: Any], let primary = icons["CFBundlePrimaryIcon"] as? [String: Any],
              let files = primary["CFBundleIconFiles"] as? [String], let last = files.last else { return nil }
        return UIImage(named: last)
    }
}

// The exported file, handed to the share sheet (Identifiable so .sheet(item:) presents it)
private struct ShareItem: Identifiable { let id = UUID(); let url: URL }

private struct ShareSheet: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> UIActivityViewController { UIActivityViewController(activityItems: [url], applicationActivities: nil) }
    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}

// Shows the launcher over the root view controller and calls done once the settings are in the environment; false (done is not called) when there is no launcher
@_cdecl("dm_show_launcher")
public func dmShowLauncher(_ viewController: UnsafeMutableRawPointer, _ done: @convention(c) () -> Void) -> Bool {
    // a game of several programs (main.m): the running program's settings, in its dm/p<N>
    let dir = getenv("DM_APP_DM").map { URL(fileURLWithPath: String(cString: $0)) } ?? Bundle.main.resourceURL?.appendingPathComponent("dm")
    guard let url = dir?.appendingPathComponent("launcher.json"), let data = try? Data(contentsOf: url) else { return false }
    guard let file = try? JSONDecoder().decode(SettingsFile.self, from: data), !file.settings.isEmpty else { fputs("[RED] launcher: dm/launcher.json cannot be read; starting the game\n", stderr); return false }
    let model = LauncherModel(file.settings)
    gameMenuModel = model   // the in-game menu shows and saves the same choices (GameMenu.swift)
    if ProcessInfo.processInfo.environment["DM_LAUNCHER"] == "0" { fputs("launcher: off (DM_LAUNCHER=0)\n", stderr); model.apply(persist: false); return false }
    let parent = Unmanaged<UIViewController>.fromOpaque(viewController).takeUnretainedValue()
    var host: UIViewController?
    let view = LauncherView(m: model) {
        guard let h = host else { return }
        model.apply()
        LanPlay.finish()
        host = nil
        h.dismiss(animated: false) { done() }
    }
    let h = DmHostingController(rootView: view)
    h.modalPresentationStyle = .fullScreen
    host = h
    parent.present(h, animated: false)
    fputs("launcher: \(file.settings.count) settings shown\n", stderr)
    return true
}
