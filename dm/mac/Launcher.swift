// Mac app launcher: the settings window shown before the game starts, in the launcher's own process (launcher.c calls dm_mac_launcher before it starts the host). Its settings come from the
// app's Resources/dm/launcher.json (dm/games/settings.py with SETTINGS_PLATFORM=mac); the model and Switch-style card/row components are shared with the iOS launcher
// (dm/ios/Sources/LauncherSettings.swift, LauncherRow.swift), and so is the store: launcher.<VAR> in the app's preferences, which LauncherModel reads on both windowed and no-window launches
// (docs/frontends.md, Saved choices). Basic settings (level basic), Cloud saves and Prewarm sit on the main page under a Switch-style game header, and infrequent settings sit in a secondary
// Advanced settings navigation page. Play puts the settings into this process's environment, which the host inherits; closing the window or ⌘Q ends the app without the game. "Show this window
// at launch" off: no window unless Option is held at launch, and LauncherModel applies the saved choices and launcher.json defaults without saving. The window never takes focus by itself:
// an app opened in the background (open -g) keeps its window behind until the player switches to it.
import AppKit
import AVFAudio
import CoreAudio
import QuartzCore
import SwiftUI

private func info(_ key: String) -> String? { Bundle.main.object(forInfoDictionaryKey: key) as? String }

/// The host's comparison of the two saves (dm/host/save_sync.c). This launcher links save_sync.o but imports no C header (pack_app.py builds it with swiftc and no bridging
/// header), so the symbol is declared here.
@_silgen_name("save_sync_report_user")
private func save_sync_report_user(_ save: UnsafePointer<CChar>, _ title: UnsafePointer<CChar>, _ folder: UnsafePointer<CChar>?, _ user: Int32, _ waitMs: Int32,
                                   _ out: UnsafeMutablePointer<CChar>, _ n: Int) -> Int32

/// Cloud saves before Play: this Mac's save against the cloud's (SaveSyncReport, shared with the iPhone launcher), and the question it needs, as alerts.
/// It runs with the window's Play and, with the window off, before dmMacLauncher returns; DM_LAUNCHER=0 asks nothing (the host takes the newer save).
enum SaveCheck {
    enum Outcome { case play(String?), retry, cancel }

    /// The folder as launcher.c will pass it (cloud_saves_folder): DM_SAVE_SYNC from the launch environment or an env file, else the window's choice; "" or "0" = off.
    static func effectiveFolder(defaults: UserDefaults = .standard) -> String {
        getenv("DM_SAVE_SYNC").map { String(cString: $0) } ?? (defaults.string(forKey: "cloudSaves.folder") ?? "")
    }

    /// Blocks while the cloud's file comes (SaveSyncReport.waitMs at most): call it off the main thread. nil: no report (sync is then left to the host as before)
    static func report(folder: String? = nil, defaults: UserDefaults = .standard) -> SaveSyncReport? {
        // getenv, not ProcessInfo.environment: launcher.c sets DM_SAVE and applies the env files in this process before the window
        let slot = AccountUsers.effectiveSlot(defaults: defaults)
        guard let save = AccountUsers.saveDir(slot: slot) else { fputs("launcher: save sync: no DM_SAVE\n", stderr); return nil }
        guard let id = info("DMTitleID"), !id.isEmpty else { fputs("launcher: save sync: no DMTitleID\n", stderr); return nil }
        let folder = folder ?? effectiveFolder(defaults: defaults)
        var buf = [CChar](repeating: 0, count: 1024)
        let r = save.withCString { savePtr in
            (folder.isEmpty ? "0" : folder).withCString { save_sync_report_user(savePtr, id, $0, Int32(slot), SaveSyncReport.waitMs, &buf, buf.count) }
        }
        let line = String(cString: buf)
        guard r == 0 else { fputs("launcher: save sync: no report on \(save)\n", stderr); return nil }
        fputs("launcher: save sync: \(line)\n", stderr)
        return SaveSyncReport(line: line)
    }

    /// The question the report needs, as a modal alert; `cancel` names the way back ("Cancel" to the window, "Quit" without one)
    static func ask(_ r: SaveSyncReport?, cancel: String) -> Outcome {
        switch SaveSyncReport.step(r) {
        case .play(let choice): return .play(choice)
        case .choose:
            guard let r else { return .play(nil) }
            let a = NSAlert()
            a.messageText = SaveSyncReport.chooseTitle
            a.informativeText = r.chooseMessage(here: "Mac")
            a.alertStyle = .warning
            a.addButton(withTitle: r.localLabel(here: "Mac"))
            a.addButton(withTitle: r.cloudLabel)
            a.addButton(withTitle: cancel)
            a.buttons[0].keyEquivalent = ""   // no default: Return must not pick a save (the newer is not always the one to keep)
            a.buttons[2].keyEquivalent = "\u{1b}"
            switch a.runModal() {
            case .alertFirstButtonReturn: return .play(r.localChoice)
            case .alertSecondButtonReturn: return .play(r.cloudChoice)
            default: return .cancel
            }
        case .missing:
            guard let r else { return .play(nil) }
            let a = NSAlert()
            a.messageText = SaveSyncReport.missingTitle
            a.informativeText = r.missingMessage(here: "Mac")
            a.alertStyle = .warning
            a.addButton(withTitle: "Try Again")
            a.addButton(withTitle: "Play Without Sending")
            a.addButton(withTitle: r.sendLabel(here: "Mac"))
            a.addButton(withTitle: cancel)
            a.buttons[2].hasDestructiveAction = true
            a.buttons[3].keyEquivalent = "\u{1b}"
            switch a.runModal() {
            case .alertFirstButtonReturn: return .retry
            case .alertSecondButtonReturn: return .play("offline")   // this Mac's save, not sent: the next start compares again
            case .alertThirdButtonReturn: return .play(r.localChoice)   // local:none
            default: return .cancel
            }
        case .unreadable:
            let a = NSAlert()
            a.messageText = SaveSyncReport.unreadableTitle
            a.informativeText = r?.unreadableMessage(here: "Mac") ?? ""
            a.addButton(withTitle: "Play This Mac's Save")
            a.addButton(withTitle: "Try Again")
            a.addButton(withTitle: cancel)
            a.buttons[2].keyEquivalent = "\u{1b}"
            switch a.runModal() {
            case .alertFirstButtonReturn: return .play("offline")   // the mount does not wait for the cloud again
            case .alertSecondButtonReturn: return .retry
            default: return .cancel
            }
        }
    }

    static func apply(_ choice: String?) {
        guard let choice else { return }
        setenv("DM_SAVE_SYNC_CHOICE", choice, 1)
        fputs("launcher: DM_SAVE_SYNC_CHOICE=\(choice)\n", stderr)
    }

    /// With the window off: the check and its question before the game, the app in front only while it asks. false: the player quit
    static func withoutWindow(defaults: UserDefaults = .standard) -> Bool {
        let folder = effectiveFolder(defaults: defaults)
        guard SaveSyncReport.syncEnabled(folder) else { return true }
        final class Box: @unchecked Sendable { let lock = NSLock(); var report: SaveSyncReport?; var waiting = false }
        let app = NSApplication.shared
        defer { app.setActivationPolicy(.prohibited) }
        while true {
            let box = Box(), sem = DispatchSemaphore(value: 0)
            DispatchQueue.global(qos: .userInitiated).async {
                let r = report(folder: folder, defaults: defaults)
                box.lock.lock(); box.report = r; box.lock.unlock()
                sem.signal()
                DispatchQueue.main.async { if box.waiting { app.abortModal() } }   // runs inside the waiting alert's modal loop, if there is one
            }
            if sem.wait(timeout: .now() + 0.5) == .timedOut {   // a cloud file to download: say so, and let the player go on without it
                app.setActivationPolicy(.regular); app.activate(ignoringOtherApps: true)
                let a = NSAlert()
                a.messageText = "Checking the cloud save…"
                a.informativeText = "Waiting for iCloud to deliver this game's save."
                a.addButton(withTitle: "Play Without It")
                a.addButton(withTitle: "Quit")
                box.waiting = true
                let answer = a.runModal()
                box.waiting = false
                if answer == .alertFirstButtonReturn { apply("offline"); return true }
                if answer == .alertSecondButtonReturn { return false }
                sem.wait()   // aborted: the report is in
            }
            box.lock.lock(); let r = box.report; box.lock.unlock()
            if case .play(let choice) = SaveSyncReport.step(r) { apply(choice); return true }
            app.setActivationPolicy(.regular); app.activate(ignoringOtherApps: true)
            switch ask(r, cancel: "Quit") {
            case .play(let choice): apply(choice); return true
            case .retry: continue
            case .cancel: return false
            }
        }
    }
}

/// Thin Mac shell around the shared Switch-style components in dm/ios/Sources/LauncherRow.swift.
struct LauncherView: View {
    @ObservedObject var m: LauncherModel
    var bar: CGFloat = 52   // the title bar's height (52 pt with the unified iconOnly toolbar)
    let done: (Bool) -> Void
    let fit: (CGFloat) -> Void   // the main page's height (below the title bar): the window takes max(height + bar, minHeight) capped to its display
    @AppStorage("window.show") private var show = true
    @State private var inAdvanced: Bool
    @State private var checking = false
    @State private var checkingShown = false
    @State private var check = 0   // which Play the running check is for: one the player went on from without it is dropped
    @State private var mainHeight: CGFloat = 0
    @State private var mainPosition = ScrollPosition(edge: .top)
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    init(m: LauncherModel, bar: CGFloat = 52, initialAdvanced: Bool = false, done: @escaping (Bool) -> Void, fit: @escaping (CGFloat) -> Void) {
        self.m = m
        self.bar = bar
        self.done = done
        self.fit = fit
        _inAdvanced = State(initialValue: initialAdvanced)
    }

    static let publisher: String? = LauncherPublisher.read()
    static let art: Image? = info("CFBundleIconFile").flatMap { Bundle.main.image(forResource: $0) }.map { Image(nsImage: $0) }
    static let icon: CGFloat = 112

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
        .frame(minWidth: LauncherWindowLayout.minWidth, idealWidth: LauncherWindowLayout.width, minHeight: LauncherWindowLayout.least)
        .background(Surface.ground)
        .ignoresSafeArea(edges: .top)
        .onChange(of: mainHeight, initial: true) {
            if mainHeight > 0 { fit(mainHeight) }
        }
        .onChange(of: show) { _, on in
            guard !on, !inAdvanced else { return }
            withAnimation(.easeOut(duration: 0.2)) { mainPosition.scrollTo(edge: .bottom) }
        }
        .onAppear { LanPlay.follow(m) }
        .onChange(of: m.values["DM_NETWORK"] ?? "") { _, _ in LanPlay.follow(m) }
    }

    private var mainPage: some View {
        VStack(spacing: 0) {
            Color.clear.frame(height: bar)
            ScrollView {
                VStack(spacing: 0) {
                    header
                    mainSettings
                }
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { mainHeight = $0 }
            }
            .scrollPosition($mainPosition)
            .scrollBounceBehavior(.basedOnSize)
        }
    }

    private var advancedPage: some View {
        ScrollView {
            AdvancedSettingsContent(m: m)
        }
        .scrollBounceBehavior(.basedOnSize)
        .safeAreaInset(edge: .top, spacing: 0) {
            advancedBar
        }
    }

    /// Top navigation bar on the secondary Advanced page, aligned with the 52 pt title bar and traffic lights
    private var advancedBar: some View {
        HStack(spacing: 10) {
            Button(action: closeAdvanced) {
                Label("Back", systemImage: "chevron.left")
            }
            .keyboardShortcut(.cancelAction)
            .accessibilityLabel("Back to game settings")
            Button("") { closeAdvanced() }
                .keyboardShortcut("[", modifiers: .command)
                .opacity(0).frame(width: 0, height: 0).accessibilityHidden(true)
            Text("Advanced settings").font(.headline).lineLimit(1)
            Spacer(minLength: 12)
            Button(action: start) {
                Label("Play", systemImage: "play.fill").font(.system(.body, design: .rounded).weight(.semibold)).padding(.horizontal, 8)
            }
            .buttonStyle(.glassProminent).buttonBorderShape(.capsule).controlSize(.regular)
            .keyboardShortcut(.defaultAction)
            .disabled(checking)
            .fixedSize()
        }
        .padding(.leading, 86).padding(.trailing, 16)
        .frame(maxWidth: .infinity, minHeight: bar, maxHeight: bar)
        .background(WindowDrag())
        .background(Surface.ground)
        .overlay(alignment: .bottom) { Divider() }
    }

    /// The game as the Switch's page for a game shows it: its tile on the left, and beside it its name, who made it and its version, and Play
    private var header: some View {
        HStack(alignment: .center, spacing: 20) {
            GameIcon(art: Self.art, side: Self.icon)
            VStack(alignment: .leading, spacing: 0) {
                Text(info("CFBundleName") ?? "Game").font(.system(.title, design: .rounded).weight(.bold)).lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
                    .help(info("CFBundleName") ?? "")
                Group {
                    if checkingShown {
                        HStack(spacing: 6) {
                            ProgressView().controlSize(.small)
                            Text("Checking the cloud save…").foregroundStyle(.secondary)
                            Button("Play Without It") { checking = false; checkingShown = false; SaveCheck.apply("offline"); done(true) }
                                .buttonStyle(.link)
                        }
                        .lineLimit(1)
                        .transition(.opacity)
                    } else {
                        Text(([Self.publisher] + ["Ver. \(info("CFBundleShortVersionString") ?? "1.0")"]).compactMap { $0 }.joined(separator: " · ")).foregroundStyle(.secondary)
                            .lineLimit(1)
                            .transition(.opacity)
                    }
                }
                .font(.callout)
                .padding(.top, 3)
                Button { start() } label: {
                    Label("Play", systemImage: "play.fill").font(.system(.title3, design: .rounded).weight(.semibold)).padding(.horizontal, 30)
                }
                .buttonStyle(.glassProminent)
                .controlSize(.extraLarge)
                .keyboardShortcut(.defaultAction)
                .disabled(checking)
                .padding(.top, 12)
            }
            Spacer(minLength: 0)
        }
        .animation(.easeOut(duration: 0.15), value: checkingShown)
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 20).padding(.top, 4).padding(.bottom, 18)
    }

    private var mainSettings: some View {
        VStack(spacing: 12) {
            Box {
                ForEach(m.settings.filter { $0.basic && m.visible($0) }) { SettingLine($0, m).equatable() }
                if m.values["DM_MIC"] == "1" { MicrophoneDeviceRow() }   // beside Microphone, the setting it belongs to
                ControllerMappingRow()
                AccountUserRow(checking: checking)
                CloudSavesRow()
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
            lastLine.padding(.top, 4)
        }
        .padding(.horizontal, 20).padding(.bottom, 18)
    }

    /// Whether this window shows at all, as a welcome window asks it: a checkbox on its last line, not a row among the game's settings.
    private var lastLine: some View {
        VStack(spacing: 5) {
            Toggle("Show this window at launch", isOn: $show).toggleStyle(.checkbox)
            if !show { Text("Hold Option (⌥) while opening the app to see it again.").font(.footnote) }
        }
        .foregroundStyle(.secondary)
        .frame(maxWidth: .infinity)
    }

    /// Play, once the cloud's save is compared with this Mac's: a save that changed on both sides is the player's pick, not the newer file's (SaveCheck)
    private func start() {
        let folder = SaveCheck.effectiveFolder()
        guard SaveSyncReport.syncEnabled(folder) else { done(true); return }
        check += 1; checking = true
        let mine = check
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
            guard checking, check == mine else { return }
            checkingShown = true
            if inAdvanced { closeAdvanced() }
            withAnimation(.easeOut(duration: 0.2)) { mainPosition.scrollTo(edge: .top) }
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let r = SaveCheck.report(folder: folder)
            DispatchQueue.main.async {
                guard checking, check == mine else { return }   // the player played without it
                checking = false; checkingShown = false
                switch SaveCheck.ask(r, cancel: "Cancel") {
                case .play(let choice): SaveCheck.apply(choice); done(true)
                case .retry: start()
                case .cancel: break   // back to the window, nothing chosen
                }
            }
        }
    }
}

/// An AppKit view behind the Advanced navigation bar's controls so dragging its empty area moves the window
private struct WindowDrag: NSViewRepresentable {
    final class Strip: NSView { override var mouseDownCanMoveWindow: Bool { true } }
    func makeNSView(context: Context) -> Strip { Strip() }
    func updateNSView(_ strip: Strip, context: Context) {}
}

/// The microphone's input device, a row of the basic box while Microphone is on. Kept in this app's preferences as launcher.DM_MIC_DEVICE (a Core Audio UID, or
/// "default" for the system's input), which launcher.c puts into DM_MIC_DEVICE; a DM_MIC_DEVICE set at launch or by an env file wins, and is shown here
private struct MicrophoneDeviceRow: View {
    @AppStorage("launcher.DM_MIC_DEVICE") private var savedDevice = "default"
    @State private var devices = MicrophoneInputDevices.list()
    private let fixed = getenv("DM_MIC_DEVICE").map { String(cString: $0) }

    private var options: [[String]] {
        let value = fixed ?? savedDevice
        return [["default", "System Default"]]
            + (value != "default" && !devices.contains { $0.uid == value } ? [[value, "Selected device unavailable"]] : [])
            + devices.map { [$0.uid, $0.name] }
    }

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "waveform.badge.mic") {
                Text("Microphone input").opacity(fixed == nil ? 1 : 0.5)
                if fixed != nil { Text("Set at launch or by an env file").font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer(minLength: 8)
            MenuChoice(title: "Microphone input", options: options, value: fixed ?? savedDevice, set: { savedDevice = $0 })
                .disabled(fixed != nil)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            devices = MicrophoneInputDevices.list()
        }
    }
}

private struct MicrophoneInputDevice: Identifiable, Hashable {
    let uid: String
    let name: String
    var id: String { uid }
}

private enum MicrophoneInputDevices {
    static func list() -> [MicrophoneInputDevice] {
        var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size) == noErr,
              size >= UInt32(MemoryLayout<AudioDeviceID>.size) else { return [] }
        var ids = [AudioDeviceID](repeating: kAudioObjectUnknown, count: Int(size) / MemoryLayout<AudioDeviceID>.stride)
        let status = ids.withUnsafeMutableBytes { bytes in
            AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, bytes.baseAddress!)
        }
        guard status == noErr else { return [] }
        return ids.compactMap { device in
            guard hasInput(device), let uid = string(device, selector: kAudioDevicePropertyDeviceUID),
                  let name = string(device, selector: kAudioObjectPropertyName), !uid.isEmpty else { return nil }
            return MicrophoneInputDevice(uid: uid, name: dualSenseOverUSB(device) ? "\(name) (USB)" : name)
        }.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    private static func hasInput(_ device: AudioDeviceID) -> Bool {
        var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                                 mScope: kAudioDevicePropertyScopeInput,
                                                 mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(device, &address, 0, nil, &size) == noErr,
              size >= UInt32(MemoryLayout<AudioBufferList>.size) else { return false }
        let data = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { data.deallocate() }
        guard AudioObjectGetPropertyData(device, &address, 0, nil, &size, data) == noErr else { return false }
        let buffers = UnsafeMutableAudioBufferListPointer(data.assumingMemoryBound(to: AudioBufferList.self))
        return buffers.contains { $0.mNumberChannels > 0 }
    }

    // A DualSense or DualSense Edge on USB: CoreAudio exposes its USB VID:PID at the end of ModelUID ("<name>:054C:0CE6" / ":0DF2").
    private static func dualSenseOverUSB(_ device: AudioDeviceID) -> Bool {
        var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyTransportType,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        var transport: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        guard AudioObjectGetPropertyData(device, &address, 0, nil, &size, &transport) == noErr,
              transport == kAudioDeviceTransportTypeUSB,
              let model = string(device, selector: kAudioDevicePropertyModelUID) else { return false }
        let parts = model.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count >= 3,
              let vid = UInt32(parts[parts.count - 2], radix: 16),
              let pid = UInt32(parts[parts.count - 1], radix: 16) else { return false }
        return vid == 0x054C && (pid == 0x0CE6 || pid == 0x0DF2)
    }

    private static func string(_ device: AudioDeviceID, selector: AudioObjectPropertySelector) -> String? {
        var address = AudioObjectPropertyAddress(mSelector: selector,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        var value: CFString?
        var size = UInt32(MemoryLayout<CFString?>.size)
        let status = withUnsafeMutablePointer(to: &value) { pointer in
            AudioObjectGetPropertyData(device, &address, 0, nil, &size, UnsafeMutableRawPointer(pointer))
        }
        guard status == noErr, let value else { return nil }
        return value as String
    }
}

/// Cloud saves: a folder the save is synced through (dm/host/save_sync.h), the one the iPhone app picks in its launcher's Cloud saves row. It is kept in this app's
/// preferences as cloudSaves.folder, which launcher.c puts into DM_SAVE_SYNC before the host starts; a DM_SAVE_SYNC an env file or the launch environment set wins, and is shown here.
struct CloudSavesRow: View {
    @AppStorage("cloudSaves.folder") private var folder = ""
    private let fixed: String? = {
        let env = ProcessInfo.processInfo.environment
        let keys = ((env["DM_ENV_FILE_KEYS"] ?? "") + " " + (env["DM_ENV_LAUNCH_KEYS"] ?? "")).split(separator: " ")
        return keys.contains("DM_SAVE_SYNC") || env["DM_SAVE_SYNC"] != nil ? env["DM_SAVE_SYNC"] : nil
    }()

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "icloud", changed: fixed == nil && !folder.isEmpty, changedHelp: "Cloud saves enabled") {
                HStack(spacing: 6) {
                    Text("Cloud saves")
                    InfoButton(title: "Cloud saves", text: "Shares this game's save with the iPhone app through a folder in iCloud Drive: choose the folder the iPhone app uses. A save that is replaced is kept in the save's backups folder.")
                }
                Group {
                    if let fixed {
                        FolderPath(path: fixed, suffix: " (env.txt)")
                    } else if !folder.isEmpty {
                        FolderPath(path: folder)
                    }
                }
                .font(.footnote).foregroundStyle(.secondary)
            }
            Spacer(minLength: 8)
            if fixed == nil {
                if folder.isEmpty {
                    Button("Choose Folder…", action: choose)
                } else {
                    Menu("Change…") {
                        Button("Choose Another Folder…", action: choose)
                        Button("Show in Finder") { NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: folder) }
                        Divider()
                        Button("Turn Off Cloud Saves") { folder = "" }
                    }
                    .fixedSize()
                }
            }
        }
    }

    private func choose() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false; panel.allowsMultipleSelection = false; panel.canCreateDirectories = true
        panel.prompt = "Use for Cloud Saves"
        panel.message = "The folder the iPhone app chose in its launcher's Cloud saves"
        panel.directoryURL = URL(fileURLWithPath: folder.isEmpty ? Self.drive : folder)
        if panel.runModal() == .OK, let url = panel.url { folder = url.path }
    }

    static let drive = NSHomeDirectory() + "/Library/Mobile Documents/com~apple~CloudDocs"   // iCloud Drive, as the Finder shows it

    /// The path as `shown` writes it, then with its leading folders left out, one more each time: what a row too narrow for the whole path shows
    static func fitting(_ path: String) -> [String] {
        let full = shown(path), mark = full.contains(" › ") ? " › " : "/"
        let parts = full.components(separatedBy: mark).filter { !$0.isEmpty }
        guard parts.count > 1 else { return [full] }
        return [full] + (1..<parts.count).map { "…" + mark + parts[$0...].joined(separator: mark) }
    }

    /// A path under iCloud Drive as the Finder and the Files app name it: iCloud Drive › Documents › dev › Zelda; any other path as it is
    static func shown(_ path: String) -> String {
        guard path == drive || path.hasPrefix(drive + "/") else { return path }
        return (["iCloud Drive"] + path.dropFirst(drive.count).split(separator: "/").map(String.init)).joined(separator: " › ")
    }
}

/// A folder's path in one line. A row too narrow for it leaves out leading folders, whole ones ("… › Switch Saves › Zelda") instead of cutting mid-name.
private struct FolderPath: View {
    let path: String
    var suffix = ""

    var body: some View {
        let fits = CloudSavesRow.fitting(path)
        ViewThatFits(in: .horizontal) {
            ForEach(fits, id: \.self) { Text($0 + suffix) }
            Text((fits.last ?? path) + suffix).truncationMode(.middle)
        }
        .lineLimit(1)
        .help(path)
    }
}

private final class Launcher: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let model: LauncherModel
    var window: NSWindow?
    var play = false
    var content: CGFloat = 0   // the main page's height below the title bar
    var placed = false   // the window has its measured height and its place on the screen; until then it is transparent (place)
    private var userResized = false   // true once the user or window manager resizes the window; fit() stops overriding height
    private var programmaticResize = false
    private var dragged = false
    private var screenWork: DispatchWorkItem?

    init(_ model: LauncherModel) { self.model = model }

    func applicationDidFinishLaunching(_ n: Notification) {
        let name = info("CFBundleName") ?? "Game"
        let menu = NSMenu(), item = NSMenuItem(), app = NSMenu()
        app.addItem(withTitle: "Hide \(name)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(.separator())
        app.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        app.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        app.addItem(.separator())
        app.addItem(withTitle: "Quit \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.submenu = app; menu.addItem(item); NSApp.mainMenu = menu
        let w = LauncherWindowLayout.makeWindow(title: name)
        w.delegate = self
        w.alphaValue = 0   // until place(): avoids showing at the placeholder height before the first layout pass
        window = w
        if let screen = w.screen ?? NSScreen.main {
            w.setFrameTopLeftPoint(NSPoint(x: screen.visibleFrame.midX - w.frame.width / 2, y: screen.visibleFrame.maxY))
        }
        let barHeight = w.frame.height - w.contentLayoutRect.height
        let host = SettingsHost(rootView: LauncherView(m: model, bar: barHeight, done: { [weak self] in self?.finish($0) }, fit: { [weak self] in self?.fit($0) }))
        host.sizingOptions = [.minSize]
        w.contentView = host
        host.layoutSubtreeIfNeeded()
        // no activation and no ordering in front of another app's windows: LaunchServices activates an app opened from Finder or the Dock (applicationDidBecomeActive), open -g does not
        if NSApp.isActive { w.makeKeyAndOrderFront(nil) } else { w.orderBack(nil) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in self?.place() }
    }
    func applicationDidBecomeActive(_ n: Notification) { window?.makeKeyAndOrderFront(nil) }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {   // ⌘Q, or a logout or restart: the app ends without the game (exit 0, as Quit)
        fputs("launcher: quit without starting the game\n", stderr)
        return .terminateNow   // not terminateCancel, which a logout or restart takes as a refusal and stops
    }
    func windowWillClose(_ n: Notification) { finish(false) }
    func windowDidResize(_ n: Notification) {
        if placed && !programmaticResize { userResized = true }
    }

    private func setWindowFrame(_ w: NSWindow, _ frame: NSRect, animate: Bool) {
        programmaticResize = true
        defer { programmaticResize = false }
        w.setFrame(frame, display: true, animate: animate)
    }

    /// The window moved onto another display (a window manager moved it, or the player dragged it): clamp its height to that display's visible height minus margin.
    /// During a live mouse drag, wait via one cancellable work item until the button is released so setFrame never fights the window server or double-fires.
    func windowDidChangeScreen(_ n: Notification) {
        guard placed, content > 0 else { return }
        screenWork?.cancel(); screenWork = nil
        if NSEvent.pressedMouseButtons != 0 {
            dragged = true
            let work = DispatchWorkItem { [weak self] in self?.finishScreenChange() }
            screenWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.1, execute: work)
            return
        }
        finishScreenChange()
    }

    private func finishScreenChange() {
        screenWork = nil
        guard placed, content > 0, let w = window, let screen = w.screen else { return }
        if NSEvent.pressedMouseButtons != 0 {
            dragged = true
            let work = DispatchWorkItem { [weak self] in self?.finishScreenChange() }
            screenWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.1, execute: work)
            return
        }
        let wasDragged = dragged
        dragged = false
        let chrome = w.frame.height - w.contentLayoutRect.height
        let target = userResized ? w.frame.height : max(content + chrome, LauncherWindowLayout.minHeight)
        let visible = screen.visibleFrame
        let width = min(w.frame.width, max(LauncherWindowLayout.minWidth, visible.width))
        if wasDragged {
            var next = LauncherWindowLayout.fitted(w.frame, height: target, visible: visible)
            next.size.width = width
            if abs(next.height - w.frame.height) > 0.5 || abs(next.maxY - w.frame.maxY) > 0.5 || abs(next.width - w.frame.width) > 0.5 {
                setWindowFrame(w, next, animate: false)
            }
        } else {
            // Moved by a window manager: refit to the destination display's height and centre it there
            let probe = NSRect(x: w.frame.minX, y: visible.maxY - LauncherWindowLayout.margin(visible), width: width, height: 1)
            let h = LauncherWindowLayout.fitted(probe, height: target, visible: visible).height
            setWindowFrame(w, NSRect(x: w.frame.minX, y: w.frame.maxY - h, width: width, height: h), animate: false)
            w.center()
        }
    }

    /// Main page content height (LauncherView.fit): fit once before place(), and adjust while the window has not been manually resized
    /// if the main page itself grows/shrinks (e.g. toggling Microphone or Show at launch).
    func fit(_ height: CGFloat) {
        content = height
        guard let w = window, let screen = w.screen else { return }
        if placed && userResized { return }
        let chrome = w.frame.height - w.contentLayoutRect.height
        let target = max(height + chrome, LauncherWindowLayout.minHeight)
        let next = LauncherWindowLayout.fitted(w.frame, height: target, visible: screen.visibleFrame)
        if !placed {
            setWindowFrame(w, next, animate: false)
            place()
        } else if abs(next.height - w.frame.height) > 0.5 {
            setWindowFrame(w, next, animate: !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)
        }
    }

    func place() {
        guard !placed, let w = window else { return }
        placed = true
        w.center()
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            w.alphaValue = 1
        } else {
            NSAnimationContext.runAnimationGroup { $0.duration = 0.12; w.animator().alphaValue = 1 }
        }
    }

    func finish(_ play: Bool) {
        guard let w = window else { return }
        window = nil; self.play = play
        screenWork?.cancel(); screenWork = nil
        // The main thread blocks in launcher.c's waitpid once run() returns, so the window must leave the screen now: no fade-out (it runs on later run-loop passes),
        // and dmMacLauncher flushes the order-out (AppKit commits it at the end of a pass). Without both, the window stayed on screen, not responding, until the game ended
        w.animationBehavior = .none
        w.delegate = nil; w.orderOut(nil)
        NSApp.stop(nil)
        NSApp.postEvent(NSEvent.otherEvent(with: .applicationDefined, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: 0, context: nil, subtype: 0, data1: 0, data2: 0)!, atStart: true)   // run returns at the next event
    }
}

/// The settings' hosting view. A click on a window that is not the key window acts on what it lands on, including SlidingChoice's DragGesture.
final class SettingsHost<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

enum LauncherWindowLayout {
    static let minWidth: CGFloat = 520
    static let width: CGFloat = 560
    static let minHeight: CGFloat = 640   // initial comfortable height so the secondary Advanced list scrolls cleanly without resizing the window
    static let least: CGFloat = 320       // minimum window height, and a window dragged near the screen's bottom edge is never squashed below this

    /// Builds the launcher's NSWindow: resizable with .fullScreenNone so tiling window managers such as AeroSpace leave it floating (no AXFullScreenButton)
    /// while keeping manual resizing and the green zoom button working.
    static func makeWindow(title: String) -> NSWindow {
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: minHeight),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        w.collectionBehavior.insert(.fullScreenNone)
        w.minSize = NSSize(width: minWidth, height: least)
        w.title = title; w.isReleasedWhenClosed = false
        w.backgroundColor = Surface.groundColor
        w.titleVisibility = .hidden; w.titlebarAppearsTransparent = true
        let bar = NSToolbar(identifier: "launcher")
        bar.displayMode = .iconOnly; bar.allowsUserCustomization = false; bar.allowsDisplayModeCustomization = false
        w.toolbar = bar; w.toolbarStyle = .unified; w.titlebarSeparatorStyle = .none
        return w
    }

    /// The room the window keeps to the screen's top and bottom edges: 64 pt on a 14-inch laptop's screen and larger, down to 20 pt on a 700 pt screen.
    static func margin(_ visible: NSRect) -> CGFloat { min(64, max(20, 20 + ((visible.height - 700) / 5.5).rounded())) }

    /// The window's frame at a target height. Preserves the top edge (clamped inside the top margin), caps to the visible screen minus top and bottom margins,
    /// and never collapses below `least` when dragged near the bottom edge.
    static func fitted(_ frame: NSRect, height: CGFloat, visible: NSRect) -> NSRect {
        let m = margin(visible)
        let top = min(frame.maxY, visible.maxY - m)
        let maxH = max(least, visible.height - 2 * m)
        let h = max(min(height, top - visible.minY - m, maxH), min(height, least))
        return NSRect(x: frame.minX, y: top - h, width: frame.width, height: h)
    }
}

// Called on the main thread after settings and cloud-save decisions. The OS can present
// its consent alert even when the settings window is suppressed.
@_cdecl("dm_mac_microphone_consent")
public func dmMacMicrophoneConsent() -> Int32 {
    switch AVAudioApplication.shared.recordPermission {
    case .granted: return 1
    case .undetermined:
        _ = NSApplication.shared
        var allowed: Bool?
        AVAudioApplication.requestRecordPermission { granted in
            DispatchQueue.main.async { allowed = granted }
        }
        while allowed == nil {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
        }
        if allowed == true {
            fputs("launcher: microphone permission allowed\n", stderr)
            return 1
        }
    default: break
    }
    fputs("launcher: microphone permission denied\n", stderr)
    return 0
}

private var cachedLauncherSettings: [Setting]?
private var loadedLauncherSettings = false

private func launcherSettings() -> [Setting]? {
    if loadedLauncherSettings { return cachedLauncherSettings }
    loadedLauncherSettings = true
    guard let url = Bundle.main.resourceURL?.appendingPathComponent("dm/launcher.json"),
          let data = try? Data(contentsOf: url) else { return nil }
    guard let file = try? JSONDecoder().decode(SettingsFile.self, from: data) else {
        fputs("[RED] launcher: dm/launcher.json cannot be read; starting the game\n", stderr)
        return nil
    }
    cachedLauncherSettings = file.settings
    return file.settings
}

// Record which settings in dm/launcher.json are already set in the launch environment, before launcher.c reads env.txt.
// DM_LAN_PEERS is not a row. A value set at launch is still fixed, or the peers field replaces it with the saved text.
@_cdecl("dm_mac_record_launch_keys")
public func dmMacRecordLaunchKeys() {
    let settings = launcherSettings() ?? []
    var keys = settings.map(\.env).filter { getenv($0) != nil }
    if getenv("DM_LAN_PEERS") != nil && !keys.contains("DM_LAN_PEERS") { keys.append("DM_LAN_PEERS") }
    if getenv("DM_USER") != nil && !keys.contains("DM_USER") { keys.append("DM_USER") }
    if getenv("DM_KEYMAP") != nil && !keys.contains("DM_KEYMAP") { keys.append("DM_KEYMAP") }
    if getenv("DM_PAD_MAP") != nil && !keys.contains("DM_PAD_MAP") { keys.append("DM_PAD_MAP") }
    setenv("DM_ENV_LAUNCH_KEYS", keys.joined(separator: " "), 1)
}

// 1: start the game (resolved settings from dm/launcher.json are in the environment), 0: the player quit.
// showWindow == 0 (DM_LAUNCHER=0 or --no-launcher): resolve and apply saved choices + launcher.json defaults without initializing AppKit or SaveCheck.
@_cdecl("dm_mac_launcher")
public func dmMacLauncher(_ showWindow: Int32) -> Int32 {
    guard let settings = launcherSettings(), !settings.isEmpty else { return 1 }
    if showWindow == 0 {
        LauncherModel(settings).apply(persist: false)
        return 1
    }
    if (UserDefaults.standard.object(forKey: "window.show") as? Bool) == false && !NSEvent.modifierFlags.contains(.option) {
        fputs("launcher: settings window off (hold Option at launch to show it)\n", stderr)
        guard SaveCheck.withoutWindow() else { return 0 }
        LauncherModel(settings).apply(persist: false)
        return 1
    }
    let model = LauncherModel(settings)
    PadInputs.letters = { [weak model] in (Int(model?.values["DM_PAD_LETTERS"] ?? "") ?? 0) > 0 }   // as dm_pad_letters reads it
    let app = NSApplication.shared, launcher = Launcher(model)
    app.setActivationPolicy(.regular)
    app.delegate = launcher
    fputs("launcher: \(settings.count) settings shown\n", stderr)
    app.run()
    CATransaction.flush()   // finish's order-out
    app.setActivationPolicy(.prohibited)   // the host is the game's app from here on
    guard launcher.play else { fputs("launcher: quit without starting the game\n", stderr); return 0 }
    model.apply(persist: true)
    return 1
}

/// The Mac launcher's `--update-prewarm` (launcher.c; docs/frontends.md): PrewarmManifestUpdate.update without the window, for a front end.
/// One JSON line on stdout, {"result": "updated" | "up_to_date" | "not_found" | "failed" | "unavailable", "pipelines": N, "message": "..."}; exit 0 when the
/// list is settled (updated, up to date, or none online), 1 when the update failed, 2 when the app has no prewarm list to update (PrewarmManifestUpdate.available).
/// The update calls back on the main queue, so the main run loop turns until it has.
@_cdecl("dm_prewarm_manifest_update_cli")
public func dmPrewarmManifestUpdateCLI() -> Int32 {
    func emit(_ fields: [String: Any]) {
        if let data = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys]), let line = String(data: data, encoding: .utf8) {
            print(line)
        }
        fflush(stdout)
    }
    guard PrewarmManifestUpdate.available else { emit(["result": "unavailable"]); return 2 }
    var outcome: PrewarmManifestUpdate.Result?
    PrewarmManifestUpdate.update { outcome = $0 }
    while outcome == nil { _ = RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.1)) }
    switch outcome! {
    case .updated(let n): emit(["result": "updated", "pipelines": n]); return 0
    case .upToDate(let n): emit(["result": "up_to_date", "pipelines": n]); return 0
    case .notFound: emit(["result": "not_found"]); return 0
    case .failed(let message): emit(["result": "failed", "message": message]); return 1
    }
}

// The controller mappings in the Mac settings window: the Controller mapping row under Controls (the preset the map is, and a button that opens it) and the map's window: a
// device menu (the keyboard and mouse, each connected controller, and the controller maps of ones not connected: a controller has the default mapping until a change gives it its own;
// a key pressed or a controller's button shows that device), then every button, stick direction (and for the mouse, motion turn) with its inputs; click one and press a key (or hold Shift, Control or Option and press a key for a chord) or click a mouse button, or press a
// controller's button or push its stick (Esc stops without a change). Each device has its own presets. The map itself is the host's (dm/host/input_map.h, reached through
// keymap_bridge.c's dm_km_* functions: this launcher imports no C header), kept here as opaque bytes. It is the saved choice launcher.DM_KEYMAP in input_map.h's form (km_format),
// absent while it is the default (docs/frontends.md, Saved choices); launcher.c checks it with the host's parser and makes it DM_KEYMAP before the host starts, with or without
// this window. A DM_KEYMAP the launch environment or an env file set wins, and is shown here as fixed.

@_silgen_name("dm_km_size") private func dm_km_size() -> Int32
@_silgen_name("dm_km_pad_name") private func dm_km_pad_name(_ m: UnsafeRawPointer, _ i: Int32) -> UnsafePointer<CChar>
@_silgen_name("dm_km_pad_find") private func dm_km_pad_find(_ m: UnsafeRawPointer, _ name: UnsafePointer<CChar>) -> Int32
@_silgen_name("dm_km_pad_own") private func dm_km_pad_own(_ m: UnsafeRawPointer, _ name: UnsafePointer<CChar>) -> Int32
@_silgen_name("dm_km_pad_add") private func dm_km_pad_add(_ m: UnsafeMutableRawPointer, _ name: UnsafePointer<CChar>) -> Int32
@_silgen_name("dm_km_pad_remove") private func dm_km_pad_remove(_ m: UnsafeMutableRawPointer, _ i: Int32)
@_silgen_name("dm_km_pad_key") private func dm_km_pad_key(_ name: UnsafePointer<CChar>) -> UnsafePointer<CChar>
@_silgen_name("dm_km_target_label") private func dm_km_target_label(_ t: Int32) -> UnsafePointer<CChar>
@_silgen_name("dm_km_target_motion") private func dm_km_target_motion(_ t: Int32) -> Int32
@_silgen_name("dm_km_slot_label") private func dm_km_slot_label(_ slot: Int32) -> UnsafePointer<CChar>
@_silgen_name("dm_km_format_max") private func dm_km_format_max() -> Int32
@_silgen_name("dm_km_slot") private func dm_km_slot(_ code: Int32, _ mods: Int32) -> Int32
@_silgen_name("dm_km_pad_slot") private func dm_km_pad_slot(_ source: Int32) -> Int32
@_silgen_name("dm_km_maxis_slot") private func dm_km_maxis_slot(_ dir: Int32) -> Int32
@_silgen_name("dm_km_groups") private func dm_km_groups() -> Int32
@_silgen_name("dm_km_group") private func dm_km_group(_ g: Int32, _ targets: UnsafeMutablePointer<Int32>, _ max: Int32, _ n: UnsafeMutablePointer<Int32>) -> UnsafePointer<CChar>
@_silgen_name("dm_km_slots") private func dm_km_slots() -> Int32
@_silgen_name("dm_km_bindable") private func dm_km_bindable(_ code: Int32) -> Int32
@_silgen_name("dm_km_fits") private func dm_km_fits(_ target: Int32, _ slot: Int32) -> Int32
@_silgen_name("dm_km_read") private func dm_km_read(_ map: UnsafePointer<CChar>?, _ m: UnsafeMutableRawPointer) -> Int32
@_silgen_name("dm_km_write") private func dm_km_write(_ m: UnsafeRawPointer, _ out: UnsafeMutablePointer<CChar>, _ n: Int) -> Int32
@_silgen_name("dm_km_inputs") private func dm_km_inputs(_ m: UnsafeRawPointer, _ device: Int32, _ pad: Int32, _ target: Int32, _ out: UnsafeMutablePointer<Int32>, _ max: Int32) -> Int32
@_silgen_name("dm_km_clear") private func dm_km_clear(_ m: UnsafeMutableRawPointer, _ device: Int32, _ pad: Int32, _ target: Int32)
@_silgen_name("dm_km_bind") private func dm_km_bind(_ m: UnsafeMutableRawPointer, _ device: Int32, _ pad: Int32, _ target: Int32, _ slot: Int32, _ add: Int32) -> Int32
@_silgen_name("dm_km_outs") private func dm_km_outs() -> Int32
@_silgen_name("dm_km_out_label") private func dm_km_out_label(_ o: Int32) -> UnsafePointer<CChar>
@_silgen_name("dm_km_speed") private func dm_km_speed(_ m: UnsafeRawPointer, _ o: Int32) -> Float
@_silgen_name("dm_km_set_speed") private func dm_km_set_speed(_ m: UnsafeMutableRawPointer, _ o: Int32, _ v: Float)
@_silgen_name("dm_km_mouse_key") private func dm_km_mouse_key(_ button: Int32) -> Int32
@_silgen_name("dm_km_mouse_use") private func dm_km_mouse_use(_ m: UnsafeMutableRawPointer, _ out: Int32)
@_silgen_name("dm_km_mouse_dest") private func dm_km_mouse_dest(_ m: UnsafeRawPointer) -> Int32
@_silgen_name("dm_km_mouse_moves") private func dm_km_mouse_moves(_ m: UnsafeRawPointer, _ out: Int32) -> Int32
@_silgen_name("dm_km_mouse_inverted") private func dm_km_mouse_inverted(_ m: UnsafeRawPointer, _ out: Int32) -> Int32
@_silgen_name("dm_km_mouse_invert") private func dm_km_mouse_invert(_ m: UnsafeMutableRawPointer, _ out: Int32, _ on: Int32)
@_silgen_name("dm_km_presets_load") private func dm_km_presets_load(_ device: Int32) -> Int32
@_silgen_name("dm_km_preset_name") private func dm_km_preset_name(_ i: Int32) -> UnsafePointer<CChar>
@_silgen_name("dm_km_preset_apply") private func dm_km_preset_apply(_ m: UnsafeMutableRawPointer, _ i: Int32, _ device: Int32, _ pad: Int32)
@_silgen_name("dm_km_preset_is") private func dm_km_preset_is(_ m: UnsafeRawPointer, _ i: Int32, _ device: Int32, _ pad: Int32) -> Int32
@_silgen_name("dm_km_preset_save") private func dm_km_preset_save(_ m: UnsafeRawPointer, _ device: Int32, _ pad: Int32, _ name: UnsafePointer<CChar>, _ path: UnsafeMutablePointer<CChar>, _ n: Int) -> Int32
@_silgen_name("dm_km_preset_dir") private func dm_km_preset_dir() -> UnsafePointer<CChar>
@_silgen_name("dm_km_state_size") private func dm_km_state_size() -> Int32
@_silgen_name("dm_km_key") private func dm_km_key(_ m: UnsafeRawPointer, _ st: UnsafeMutableRawPointer, _ code: Int32, _ down: Int32, _ mods: Int32)
@_silgen_name("dm_km_held") private func dm_km_held(_ st: UnsafeRawPointer, _ sticks: UnsafeMutablePointer<Int32>) -> UInt64
@_silgen_name("dm_km_mouse_state_size") private func dm_km_mouse_state_size() -> Int32
@_silgen_name("dm_km_mouse_step") private func dm_km_mouse_step(_ m: UnsafeRawPointer, _ st: UnsafeMutableRawPointer, _ dx: Double, _ dy: Double, _ dt: Double, _ sticks: UnsafeMutablePointer<Int32>, _ press: UnsafeMutablePointer<UInt64>, _ motion: UnsafeMutablePointer<Double>) -> Int32
@_silgen_name("dm_km_mouse_still") private func dm_km_mouse_still(_ st: UnsafeMutableRawPointer)
@_silgen_name("dm_km_mouse_tick") private func dm_km_mouse_tick(_ m: UnsafeRawPointer, _ st: UnsafeMutableRawPointer, _ st2: UnsafeMutableRawPointer, _ shifted: UnsafeMutablePointer<Int32>, _ held: UInt64, _ dx: Double, _ dy: Double, _ dt: Double, _ sticks: UnsafeMutablePointer<Int32>, _ press: UnsafeMutablePointer<UInt64>, _ motion: UnsafeMutablePointer<Double>) -> Int32
@_silgen_name("dm_km_trackpad") private func dm_km_trackpad(_ m: UnsafeRawPointer) -> Int32
@_silgen_name("dm_km_set_trackpad") private func dm_km_set_trackpad(_ m: UnsafeMutableRawPointer, _ mode: Int32)
@_silgen_name("dm_km_motion_hold") private func dm_km_motion_hold(_ m: UnsafeRawPointer) -> Int32
@_silgen_name("dm_km_set_motion_hold") private func dm_km_set_motion_hold(_ m: UnsafeMutableRawPointer, _ t: Int32)
@_silgen_name("dm_km_tp_size") private func dm_km_tp_size() -> Int32
@_silgen_name("dm_km_tp_init") private func dm_km_tp_init(_ st: UnsafeMutableRawPointer, _ stick: Int32, _ edge: Int32)
@_silgen_name("dm_km_tp_key") private func dm_km_tp_key(_ st: UnsafeMutableRawPointer, _ now: Double)
@_silgen_name("dm_km_tp_touch") private func dm_km_tp_touch(_ st: UnsafeMutableRawPointer, _ fresh: Int32, _ x: Double, _ y: Double, _ nx: Double, _ ny: Double, _ now: Double) -> Int32
@_silgen_name("dm_km_tp_end") private func dm_km_tp_end(_ st: UnsafeMutableRawPointer, _ now: Double) -> Int32
@_silgen_name("dm_km_tp_tick") private func dm_km_tp_tick(_ st: UnsafeMutableRawPointer, _ dx: UnsafeMutablePointer<Double>, _ dy: UnsafeMutablePointer<Double>, _ dt: Double, _ now: Double) -> Int32
@_silgen_name("dm_km_tp_sticks") private func dm_km_tp_sticks(_ m: UnsafeRawPointer, _ st: UnsafeRawPointer, _ sticks: UnsafeMutablePointer<Int32>)
@_silgen_name("dm_km_pad_apply") private func dm_km_pad_apply(_ m: UnsafeRawPointer, _ pad: Int32, _ buttons: UnsafeMutablePointer<UInt64>, _ axes: UnsafeMutablePointer<Int32>)

/// What a view of the map shows: the keyboard and mouse, or a controller map (input_map.h KM_DEV_*)
enum InputDevice: Int32 { case keyboard = 0, controller = 1 }

/// A device the map window shows: the keyboard and mouse (key nil), or a kind of controller by its key (input_map.h km_pad_key of its name)
struct MapDevice: Hashable {
    var key: String?
    var name: String
    static let keyboard = MapDevice(key: nil, name: "Keyboard & Mouse")
    static func controller(_ name: String) -> MapDevice { MapDevice(key: String(cString: name.withCString { dm_km_pad_key($0) }), name: name) }
    var view: InputDevice { key == nil ? .keyboard : .controller }
    /// A controller map's key as a name, for a controller not connected ("xbox-wireless-controller": Xbox Wireless Controller)
    static func name(key: String) -> String { key.split(separator: "-").map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined(separator: " ") }
}

/// The controller mapping: input_map.h's keymap, kept as its bytes; every read and change goes through keymap_bridge.c, one view (a device, a controller map) at a time
struct KeyMap {
    static let outs = Int(dm_km_outs())
    static let outputs = (0..<dm_km_outs()).map { String(cString: dm_km_out_label($0)) }   // input_map.h KM_OUT_*: what the mouse moves
    static let holdButtons = [9, 8, 7, 6, 0, 1, 2, 3, 4, 5, 10, 11, 12, 13, 14, 15]   // the mode shift's choices: the Switch's buttons (KM_A..KM_DDOWN), the shoulders first
    static func mouseKey(_ button: Int) -> Int? { let k = dm_km_mouse_key(Int32(button)); return k < 0 ? nil : Int(k) }   // a mouse button's key code
    static func padSlot(_ source: Int) -> Int { Int(dm_km_pad_slot(Int32(source))) }   // a controller's input (pad_map.h pad source) as a binding
    static let mouseDirs = (0..<4).map { Int(dm_km_maxis_slot(Int32($0))) }   // mouse movement left, up, right, down as bindings
    private var bytes = [UInt8](repeating: 0, count: Int(dm_km_size()))

    /// input_map.h's DM_KEYMAP over the default map (an empty string: the default)
    init(_ map: String = "") { _ = map.withCString { s in bytes.withUnsafeMutableBytes { dm_km_read(s, $0.baseAddress!) } } }
    private func read<T>(_ f: (UnsafeRawPointer) -> T) -> T { bytes.withUnsafeBytes { f($0.baseAddress!) } }
    private mutating func change<T>(_ f: (UnsafeMutableRawPointer) -> T) -> T { bytes.withUnsafeMutableBytes { f($0.baseAddress!) } }

    /// As launcher.DM_KEYMAP keeps it (input_map.h km_format): the keys' part whole once changed, then the controller maps' changes; "" for the default
    var string: String {
        var out = [CChar](repeating: 0, count: Int(dm_km_format_max()))   // any map fits
        _ = read { dm_km_write($0, &out, out.count) }
        return String(cString: out)
    }
    /// The view's inputs of a target, as bindings
    func inputs(_ d: InputDevice, _ pad: Int, _ target: Int) -> [Int] {
        var out = [Int32](repeating: 0, count: Int(dm_km_slots()))   // every input could be on one target
        let n = read { dm_km_inputs($0, d.rawValue, Int32(pad), Int32(target), &out, Int32(out.count)) }
        return out.prefix(Int(n)).map(Int.init)
    }
    /// The binding presses target in the view, which keeps its other inputs there only with add; returns the target that had the binding before, if another
    @discardableResult mutating func bind(_ d: InputDevice, _ pad: Int, _ target: Int, _ slot: Int, add: Bool = false) -> Int? {
        let was = change { dm_km_bind($0, d.rawValue, Int32(pad), Int32(target), Int32(slot), add ? 1 : 0) }
        return was < 0 ? nil : Int(was)
    }
    mutating func clear(_ d: InputDevice, _ pad: Int, _ target: Int) { change { dm_km_clear($0, d.rawValue, Int32(pad), Int32(target)) } }
    func speed(_ o: Int) -> Float { read { dm_km_speed($0, Int32(o)) } }
    mutating func setSpeed(_ o: Int, _ v: Float) { change { dm_km_set_speed($0, Int32(o), v) } }
    /// The mouse's four directions on one output (nil: none), the output that has them (nil none, -2 another arrangement), whether an output takes any, its Invert Y
    mutating func useMouse(_ o: Int?) { change { dm_km_mouse_use($0, Int32(o ?? -1)) } }
    var mouseDest: Int? { let d = read { dm_km_mouse_dest($0) }; return d == -1 ? nil : Int(d) }
    func mouseMoves(_ o: Int) -> Bool { read { dm_km_mouse_moves($0, Int32(o)) } != 0 }
    /// How a trackpad moves the sticks the mouse drives (TRACKPAD: false a finger holds them by where it is, true by its speed), and the button whose holding turns the
    /// mouse and the trackpad to the motion controls (MOTIONHOLD; a target, nil none)
    var trackpadSwipe: Bool { read { dm_km_trackpad($0) } == 1 }
    mutating func setTrackpadSwipe(_ on: Bool) { change { dm_km_set_trackpad($0, on ? 1 : 0) } }
    var motionHold: Int? { let t = read { dm_km_motion_hold($0) }; return t < 0 ? nil : Int(t) }
    mutating func setMotionHold(_ t: Int?) { change { dm_km_set_motion_hold($0, Int32(t ?? -1)) } }
    func inverted(_ o: Int) -> Bool { read { dm_km_mouse_inverted($0, Int32(o)) } != 0 }
    mutating func invert(_ o: Int, _ on: Bool) { change { dm_km_mouse_invert($0, Int32(o), on ? 1 : 0) } }

    /// A device's presets, the in-game panel's too: Default and the keymap files of that device in the presets folder (input_map.h), read now; the last read are the ones
    /// apply and isPreset name by index
    static func presets(_ d: InputDevice) -> [String] { (0..<dm_km_presets_load(d.rawValue)).map { String(cString: dm_km_preset_name($0)) } }
    mutating func apply(preset i: Int, _ d: InputDevice, _ pad: Int) { change { dm_km_preset_apply($0, Int32(i), d.rawValue, Int32(pad)) } }
    func isPreset(_ i: Int, _ d: InputDevice, _ pad: Int) -> Bool { read { dm_km_preset_is($0, Int32(i), d.rawValue, Int32(pad)) } != 0 }
    static var presetsFolder: URL { URL(fileURLWithPath: String(cString: dm_km_preset_dir())) }
    /// The view saved as a preset named name (one of that name and device replaced); the file's path, or nil
    func savePreset(_ name: String, _ d: InputDevice, _ pad: Int) -> String? {
        var path = [CChar](repeating: 0, count: 1024)
        let r = read { m in name.withCString { dm_km_preset_save(m, d.rawValue, Int32(pad), $0, &path, path.count) } }
        return r == 0 ? String(cString: path) : nil
    }

    /// The controller test's keyboard (ControllerTest.swift), as the game holds it (input_map.h km_state; keyState() to start): a key (or mouse button, 128 on) down or up
    /// with mods (1 Shift, 2 Control, 4 Option), and the buttons and sticks (lx, ly, rx, ry) it holds
    static func keyState() -> [UInt8] { [UInt8](repeating: 0, count: Int(dm_km_state_size())) }
    func key(_ st: inout [UInt8], _ code: Int, down: Bool, mods: Int) { read { m in st.withUnsafeMutableBytes { dm_km_key(m, $0.baseAddress!, Int32(code), down ? 1 : 0, Int32(mods)) } } }
    static func held(_ st: [UInt8]) -> (UInt64, [Int32]) { var s: [Int32] = [0, 0, 0, 0]; let b = st.withUnsafeBytes { dm_km_held($0.baseAddress!, &s) }; return (b, s) }
    /// Mouse movement through the map, a tick, as the game's mouse look (keymap_mouse.h): the filters' state (mouseState() to start), the movement since the last tick
    /// in points (y down) and the tick's length; the sticks (lx, ly, rx, ry), the buttons pressed, and while a direction turns the motion sensor its tilt, turn rate and yaw
    static func mouseState() -> [UInt8] { [UInt8](repeating: 0, count: Int(dm_km_mouse_state_size())) }
    func mouseStep(_ st: inout [UInt8], dx: Double, dy: Double, dt: Double) -> (sticks: [Int32], press: UInt64, motion: (tilt: Double, turnRate: Double, yaw: Double)?) {
        var sticks: [Int32] = [0, 0, 0, 0], press: UInt64 = 0, m: [Double] = [0, 0, 0]
        let on = read { k in st.withUnsafeMutableBytes { s in dm_km_mouse_step(k, s.baseAddress!, dx, dy, dt, &sticks, &press, &m) } }
        return (sticks, press, on != 0 ? (m[0], m[1], m[2]) : nil)
    }
    static func mouseStill(_ st: inout [UInt8]) { st.withUnsafeMutableBytes { dm_km_mouse_still($0.baseAddress!) } }   // the finger lifted: no flick after (km_mouse_still)
    /// A tick as mouseStep, with the mode shift (keymap_mouse.h km_mouse_tick): st2 the motion turns' filters while shifted, held the buttons the keys hold
    func mouseTick(_ st: inout [UInt8], _ st2: inout [UInt8], shifted: inout Bool, held: UInt64, dx: Double, dy: Double, dt: Double) -> (sticks: [Int32], press: UInt64, motion: (tilt: Double, turnRate: Double, yaw: Double)?) {
        var sticks: [Int32] = [0, 0, 0, 0], press: UInt64 = 0, m: [Double] = [0, 0, 0], sh: Int32 = shifted ? 1 : 0
        let on = read { k in st.withUnsafeMutableBytes { s in st2.withUnsafeMutableBytes { s2 in dm_km_mouse_tick(k, s.baseAddress!, s2.baseAddress!, &sh, held, dx, dy, dt, &sticks, &press, &m) } } }
        shifted = sh != 0
        return (sticks, press, on != 0 ? (m[0], m[1], m[2]) : nil)
    }
    /// A trackpad's finger as the game follows it (keymap_mouse.h km_tp): touchState to start (the finger stick and the edge spin each on or off), then each key,
    /// each touch of it (fresh: another touch than the one followed; x, y points of the trackpad, nx, ny 0 to 1, y up), its end (true: lifted), each tick (the edge spin's
    /// movement added to dx, dy; true: it turned out lifted), and the sticks it holds put over sticks
    static func touchState(stick: Bool, edge: Bool) -> [UInt8] {
        var st = [UInt8](repeating: 0, count: Int(dm_km_tp_size())); st.withUnsafeMutableBytes { dm_km_tp_init($0.baseAddress!, stick ? 1 : 0, edge ? 1 : 0) }; return st
    }
    static func touchKey(_ st: inout [UInt8], now: Double) { st.withUnsafeMutableBytes { dm_km_tp_key($0.baseAddress!, now) } }
    static func touch(_ st: inout [UInt8], fresh: Bool, x: Double, y: Double, nx: Double, ny: Double, now: Double) {
        _ = st.withUnsafeMutableBytes { dm_km_tp_touch($0.baseAddress!, fresh ? 1 : 0, x, y, nx, ny, now) }
    }
    static func touchEnd(_ st: inout [UInt8], now: Double) -> Bool { st.withUnsafeMutableBytes { dm_km_tp_end($0.baseAddress!, now) } != 0 }
    static func touchTick(_ st: inout [UInt8], dx: inout Double, dy: inout Double, dt: Double, now: Double) -> Bool { st.withUnsafeMutableBytes { dm_km_tp_tick($0.baseAddress!, &dx, &dy, dt, now) } != 0 }
    func touchSticks(_ st: [UInt8], _ sticks: inout [Int32]) { read { m in st.withUnsafeBytes { s in sticks.withUnsafeMutableBufferPointer { dm_km_tp_sticks(m, s.baseAddress!, $0.baseAddress!) } } } }
    /// A controller's state through controller map pad's remap (pad_map.h pm_apply), as the game gets it
    func remap(pad: Int, _ buttons: UInt64, _ axes: [Int32]) -> (UInt64, [Int32]) {
        var b = buttons, a = axes
        read { m in a.withUnsafeMutableBufferPointer { dm_km_pad_apply(m, Int32(pad), &b, $0.baseAddress!) } }
        return (b, a)
    }
    /// The controller maps (input_map.h km_pad_*): the kinds of controller with their own, by key; the one a controller of this key plays by (0 the default); its own,
    /// nil none; its own made (as the default), nil when all are used; its own dropped
    var padKeys: [String] { (1..<8).map { i in read { String(cString: dm_km_pad_name($0, Int32(i))) } }.filter { !$0.isEmpty } }
    func padFind(_ key: String) -> Int { Int(read { m in key.withCString { dm_km_pad_find(m, $0) } }) }
    func padOwn(_ key: String) -> Int? { let i = read { m in key.withCString { dm_km_pad_own(m, $0) } }; return i < 0 ? nil : Int(i) }
    mutating func padAdd(_ key: String) -> Int? { let i = change { m in key.withCString { dm_km_pad_add(m, $0) } }; return i < 0 ? nil : Int(i) }
    mutating func padRemove(_ key: String) { if let i = padOwn(key) { change { dm_km_pad_remove($0, Int32(i)) } } }

    static func label(target: Int) -> String { String(cString: dm_km_target_label(Int32(target))) }
    static func label(key slot: Int) -> String { String(cString: dm_km_slot_label(Int32(slot))) }   // ⇧↑ for a chord, Pad B (bottom), Mouse ←
    static func bindable(_ code: Int) -> Bool { dm_km_bindable(Int32(code)) != 0 }
    static func fits(_ target: Int, _ slot: Int) -> Bool { dm_km_fits(Int32(target), Int32(slot)) != 0 }
    static func motion(_ target: Int) -> Bool { dm_km_target_motion(Int32(target)) != 0 }   // takes mouse movement only

    /// The sheet's groups: input_map.h's (km_groups), the panel's and the keymap files' order
    static let groups: [(String, [Int])] = (0..<dm_km_groups()).map { g in
        var t = [Int32](repeating: 0, count: 32), n: Int32 = 0
        let title = String(cString: dm_km_group(g, &t, Int32(t.count), &n))
        return (title, t.prefix(Int(n)).map(Int.init))
    }
    /// A key pressed with the event's modifiers as a binding: the chord of a modifier held (input_map.h km_layer), else the key
    static func slot(_ code: Int, _ f: NSEvent.ModifierFlags) -> Int { Int(dm_km_slot(Int32(code), Int32(mods(f)))) }
    static func mods(_ f: NSEvent.ModifierFlags) -> Int { (f.contains(.shift) ? 1 : 0) | (f.contains(.control) ? 2 : 0) | (f.contains(.option) ? 4 : 0) }   // input_map.h KM_MOD_*
    /// flagsChanged of a Shift, Control or Option key: whether that very key, left or right, is down (the flags' NX_DEVICE*KEYMASK bits, as keyboard_mac.h kb_modifier_down)
    static let modifierBits: [Int: UInt] = [56: 0x2, 60: 0x4, 59: 0x1, 62: 0x2000, 58: 0x20, 61: 0x40]
}

/// The controllers as the host's default mapping reads them (dm/mac/pad_bridge.m, pad_apple.h dm_pad_state): the connected controllers of a kind (key "": every one), their
/// state ORed (buttons as DM_BTN_* bits, the sticks lx, ly, rx, ry in ±32767 each the most deflected), and the inputs held as pad sources (pad_map.h: bit s; a stick direction
/// past half), for press-to-bind; the connected controllers' names
@_silgen_name("dm_launcher_pads_of") private func dm_launcher_pads_of(_ key: UnsafePointer<CChar>?, _ buttons: UnsafeMutablePointer<UInt64>, _ axes: UnsafeMutablePointer<Int32>)
@_silgen_name("dm_launcher_pad_sources_of") private func dm_launcher_pad_sources_of(_ key: UnsafePointer<CChar>?) -> UInt32
@_silgen_name("dm_launcher_pad_name") private func dm_launcher_pad_name(_ i: Int32) -> UnsafePointer<CChar>?
@_silgen_name("dm_launcher_pad_letters") private func dm_launcher_pad_letters(_ on: Int32)
@_silgen_name("dm_launcher_motion_start") private func dm_launcher_motion_start()
@_silgen_name("dm_launcher_motion_stop") private func dm_launcher_motion_stop()
@_silgen_name("dm_launcher_motion") private func dm_launcher_motion(_ tilt: UnsafeMutablePointer<Double>, _ yaw: UnsafeMutablePointer<Double>, _ idle: UnsafeMutablePointer<Double>) -> Int32
enum PadInputs {
    /// The Buttons by letter choice (DM_PAD_LETTERS) as the window has it now (dmMacLauncher gives it the model's), handed to pad_bridge.m before each read, so a pad is
    /// read here as the game will read it; nil leaves the environment's
    static var letters: (() -> Bool)? = nil
    private static func sync() { if let l = letters { dm_launcher_pad_letters(l() ? 1 : 0) } }
    static func state(of key: String = "") -> (UInt64, [Int32]) { sync(); var b: UInt64 = 0, a: [Int32] = [0, 0, 0, 0]; key.withCString { dm_launcher_pads_of($0, &b, &a) }; return (b, a) }
    static func held(of key: String = "") -> UInt32 { sync(); return key.withCString { dm_launcher_pad_sources_of($0) } }
    /// The connected controllers, one per kind (two of a kind share a map), as devices
    static func controllers() -> [MapDevice] {
        var out: [MapDevice] = [], i: Int32 = 0
        while let n = dm_launcher_pad_name(i) { let d = MapDevice.controller(String(cString: n)); if !d.key!.isEmpty && !out.contains(where: { $0.key == d.key }) { out.append(d) }; i += 1 }
        return out
    }
    /// A controller's motion as the host turns it into an orientation (pad_bridge.m): read between motionStart and motionStop; nil while no controller's is live
    static func motionStart() { dm_launcher_motion_start() }
    static func motionStop() { dm_launcher_motion_stop() }
    static func motion() -> PadMotion? {
        var t = 0.0, y = 0.0, i = 0.0
        return dm_launcher_motion(&t, &y, &i) != 0 ? PadMotion(tilt: t, yaw: y, idle: i) : nil
    }
}
/// A controller's motion: its tilt (radians, up positive), its turn (radians, right negative) and the seconds since it last turned
struct PadMotion: Equatable { var tilt = 0.0, yaw = 0.0, idle = 0.0 }

/// The Controller mapping row on the main page, after the game's settings: its symbol tinted while the map is not the default one, "Set by an env file" when DM_KEYMAP is
/// fixed there, and the button that opens the sheet (KeyMapSheet)
struct ControllerMappingRow: View {
    @AppStorage("launcher.DM_KEYMAP") private var saved = ""
    private let fixed: String? = {
        let env = ProcessInfo.processInfo.environment
        let keys = ((env["DM_ENV_FILE_KEYS"] ?? "") + " " + (env["DM_ENV_LAUNCH_KEYS"] ?? "")).split(separator: " ")
        return keys.contains("DM_KEYMAP") || env["DM_KEYMAP"] != nil ? env["DM_KEYMAP"] : nil
    }()

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "gamecontroller", changed: fixed == nil && !saved.isEmpty, changedHelp: "Controller mapping changed") {
                HStack(spacing: 6) {
                    Text("Controller mapping")
                    InfoButton(title: "Controller mapping", text: "Which key, mouse button or movement, or controller input presses each of the Switch's buttons and sticks: for the keyboard and mouse, for every controller, or for one kind of controller. Also in the game's Window menu while playing.")
                }
                if fixed != nil { Text("Set by an env file").font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer(minLength: 8)
            Button("Customize…") { KeyMapWindow.show() }.disabled(fixed != nil)
        }
    }
}

/// The map in a window of its own, not a sheet: the settings window keeps one narrow width, and a sheet takes its parent's, so the map was one column with its
/// header squeezed. This one is sized from the screen and can be resized. It has no full screen, like the settings window, so tiling window managers (AeroSpace floats a window
/// without a full-screen button) leave it floating; the green button zooms it. Done or closing it ends it, the next Customize… opens a new one
enum KeyMapWindow {
    private static var window: NSWindow?
    static func show() {
        if let w = window { w.makeKeyAndOrderFront(nil); return }
        let screen = (NSApp.keyWindow?.screen ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: min(1060, screen.width - 80), height: min(780, screen.height - 80)),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        let host = NSHostingController(rootView: KeyMapSheet(onDone: { w.close() }))
        host.sizingOptions = []   // the window's size is the player's, not the view's ideal one
        w.contentViewController = host
        w.title = "Controller Mapping"; w.isReleasedWhenClosed = false; w.contentMinSize = NSSize(width: 460, height: 460)   // the header's narrow layout (KeyMapSheet: ViewThatFits)
        w.collectionBehavior.insert(.fullScreenNone)
        w.setContentSize(NSSize(width: min(1060, screen.width - 80), height: min(780, screen.height - 80)))
        w.center()
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: w, queue: .main) { _ in window = nil }
        window = w
        w.makeKeyAndOrderFront(nil)
    }
}

/// The map: the device menu, then a card per group of targets, each with its inputs on a button; click one, then press its input. A key pressed, or a button on a connected
/// controller, while no input is awaited shows that device
struct KeyMapSheet: View {
    @AppStorage("launcher.DM_KEYMAP") private var saved = ""
    let onDone: () -> Void   // Done closes the window (KeyMapWindow)
    @State private var map = KeyMap()
    @State private var device = MapDevice.keyboard
    @State private var connected: [MapDevice] = []   // the connected controllers, a kind each (PadInputs.controllers), read again each second
    @State private var capturing: Int?
    @State private var adding = false   // the input awaited joins the target's (Add Input…)
    @State private var status = ""
    @State private var monitor: Any?
    @State private var pickTimer: Timer?   // a controller's button newly pressed binds (while waiting) or shows its device; a key (pickMonitor) shows the keyboard
    @State private var pickMonitor: Any?
    @State private var presets: [String] = []
    @State private var width: CGFloat = 900   // the window's, as it is resized: the cards' columns follow it
    @State private var testing = false   // the controller test (ControllerTest.swift)

    /// The devices: the keyboard and mouse, the connected controllers, then the controller maps of ones not connected (and the one shown, if it went)
    private var devices: [MapDevice] {
        var d = [MapDevice.keyboard] + connected
        for k in map.padKeys where !d.contains(where: { $0.key == k }) { d.append(MapDevice(key: k, name: MapDevice.name(key: k))) }
        if !d.contains(device) { d.append(device) }
        return d
    }
    private func title(_ d: MapDevice) -> String {
        guard let k = d.key, !k.isEmpty else { return d.name }
        return connected.contains(where: { $0.key == k }) ? d.name : "\(d.name) (not connected)"
    }
    private var devicePicker: some View {
        Picker("", selection: Binding(get: { device }, set: { select($0) })) {
            ForEach(devices, id: \.self) { Text(title($0)).tag($0) }
        }
        .pickerStyle(.menu).labelsHidden().fixedSize()
    }
    private var testButton: some View {
        Button("Test…") { stop(); testing = true }.fixedSize()
            .help(device.key == nil ? "See what the game gets from the keyboard and the mouse" : "See what the game gets from the \(device.name)")
    }
    @ViewBuilder private var presetMenu: some View {
        Text("Preset:")
        Menu(activePreset) {
            ForEach(presets.indices, id: \.self) { i in
                Toggle(presets[i], isOn: Binding(get: { map.isPreset(i, view, pad) }, set: { _ in stop(); applyPreset(i) }))
            }
            Divider()
            Button("Save as Preset…") { savePreset() }
            Button("Show Presets Folder") {
                try? FileManager.default.createDirectory(at: KeyMap.presetsFolder, withIntermediateDirectories: true)
                NSWorkspace.shared.open(KeyMap.presetsFolder)
            }
        }
        .fixedSize()
    }
    private var view: InputDevice { device.view }
    /// The controller map shown: the controller's own, else the default (0; the keyboard's view: 0, unused)
    private var pad: Int { device.key.map { map.padFind($0) } ?? 0 }
    private var own: Bool { device.key.map { map.padOwn($0) != nil } ?? false }
    /// The controller map a change goes to: the controller's own, made at its first change; nil (and the status says so) when none is free
    private func editPad() -> Int? {
        guard let k = device.key else { return 0 }
        if let i = map.padAdd(k) { return i }
        NSSound.beep(); status = "7 kinds of controller have a mapping of their own already: set one back to Preset › Default first."
        return nil
    }
    /// A preset onto the view; Default on a controller drops its own mapping
    private func applyPreset(_ i: Int) {
        let what = "\(presets[i]) \(view == .keyboard ? "keyboard" : "controller") layout."
        if i == 0, let k = device.key { map.padRemove(k); save(what); return }
        guard let p = editPad() else { return }
        map.apply(preset: i, view, p); save(what)
    }

    var body: some View {
        VStack(spacing: 0) {
            ViewThatFits(in: .horizontal) {   // the device, the test and the presets: one row when wide, two when narrow
                HStack(spacing: 12) { devicePicker; Spacer(minLength: 12); testButton; presetMenu }
                VStack(spacing: 10) {
                    HStack(spacing: 12) { devicePicker; Spacer(minLength: 0) }
                    HStack(spacing: 12) { testButton; Spacer(minLength: 12); presetMenu }
                }
            }
            .padding(.horizontal, 20).padding(.top, 16)
            ScrollView {   // one scroll; the cards in as many columns as the width takes, each column filled top down
                let split = KeyMapSheet.columns(width, view)
                HStack(alignment: .top, spacing: 16) {
                    ForEach(split.indices, id: \.self) { c in
                        VStack(spacing: 16) {
                            ForEach(split[c], id: \.self) { g in
                                if let group = KeyMap.groups.first(where: { $0.0 == g }) {
                                    card { header(group.0); ForEach(group.1.filter { view == .keyboard || !KeyMap.motion($0) }, id: \.self) { t in row(t) } }
                                } else { card { mouse } }
                            }
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
                .padding(20)
            }
            Text(status.isEmpty ? footnote : status)
                .font(.footnote).foregroundStyle(status.isEmpty ? .secondary : .primary)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 20).padding(.top, 8)
            HStack {
                Spacer()
                Button("Done") { stop(); onDone() }.keyboardShortcut(.defaultAction).disabled(capturing != nil)
            }
            .padding(20)
        }
        .frame(minWidth: 460, maxWidth: .infinity, minHeight: 460, maxHeight: .infinity)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
        .background(Surface.ground)
        .sheet(isPresented: $testing) { ControllerTestSheet(map: map, device: device) }
        .onAppear { map = KeyMap(saved); presets = KeyMap.presets(view); connected = PadInputs.controllers(); startPicking() }
        .onDisappear { stop(); stopPicking() }
    }

    private func select(_ d: MapDevice) { stop(); status = ""; device = d; presets = KeyMap.presets(view) }

    /// While the window is open: the connected controllers read again each second, and their buttons 60 times a second (one held already binds nothing until let go and
    /// pressed again): a button newly pressed on the controller shown binds while an input is awaited, else one on another shows it; a key pressed in this window shows the
    /// keyboard (not while an input is awaited or the test is open)
    private func startPicking() {
        var held: [String: UInt32] = [:], tick = 0
        pickTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 60, repeats: true) { _ in
            tick += 1; if tick % 60 == 0 { let c = PadInputs.controllers(); if c != connected { connected = c } }
            for d in connected {
                let now = PadInputs.held(of: d.key!), fresh = now & ~(held[d.key!] ?? now); held[d.key!] = now
                guard fresh != 0, !testing else { continue }
                if let t = capturing { if view == .controller && device.key == d.key { bind(t, KeyMap.padSlot(fresh.trailingZeroBitCount)) } }
                else if device != d { select(d) }
            }
        }
        pickMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown]) { e in
            if capturing == nil && !testing && device.key != nil && e.window?.title == "Controller Mapping" && !e.modifierFlags.contains(.command) { select(.keyboard) }
            return e
        }
    }
    private func stopPicking() {
        pickTimer?.invalidate(); pickTimer = nil
        if let m = pickMonitor { NSEvent.removeMonitor(m) }; pickMonitor = nil
    }

    private static let mouseCard = "Mouse and trackpad"
    /// The cards, one per group (the buttons first, as the controller is read) and, for the keyboard, the mouse's, in as many columns as the width takes, each filled top down
    /// until it holds about its share of the rows
    private static func columns(_ width: CGFloat, _ d: InputDevice) -> [[String]] {
        let first = ["Buttons", "Left stick", "Right stick", "D-pad"]
        let order = first.filter { t in KeyMap.groups.contains { $0.0 == t } } + KeyMap.groups.map(\.0).filter { !first.contains($0) } + (d == .keyboard ? [mouseCard] : [])
        let rows = order.map { t in (KeyMap.groups.first { $0.0 == t }?.1.count ?? 7) + 1 }   // the mouse's: its output, the trackpad, the mode shift, speeds and a note
        let n = width >= 1032 ? 3 : width >= 696 ? 2 : 1, share = Double(rows.reduce(0, +)) / Double(n) * 1.1
        var cols: [[String]] = [[]], height = 0
        for (t, r) in zip(order, rows) {
            if !cols[cols.count - 1].isEmpty && Double(height + r) > share && cols.count < n { cols.append([]); height = 0 }
            cols[cols.count - 1].append(t); height += r
        }
        return cols
    }
    private var activePreset: String { presets.indices.first { map.isPreset($0, view, pad) }.map { presets[$0] } ?? "Custom" }

    /// What mouse movement moves: its four directions on one output (Custom while they are bound otherwise: a row's menu binds one), then each output's speed and Invert Y
    @ViewBuilder private var mouse: some View {
        header(KeyMapSheet.mouseCard)
        line("Moves") {
            Menu(map.mouseDest.map { $0 < 0 ? "Custom" : KeyMap.outputs[$0] } ?? "None") {
                Button("None") { map.useMouse(nil); save("The mouse moves nothing.") }
                ForEach(0..<KeyMap.outs, id: \.self) { o in
                    Button(KeyMap.outputs[o]) { map.useMouse(o); save("The mouse or a trackpad finger moves the \(KeyMap.outputs[o]); in the game a click captures the pointer.") }
                }
            }
            .frame(width: 150)
        }
        if map.mouseMoves(0) || map.mouseMoves(1) {   // the mouse on a stick: how a trackpad moves it, and the button that turns it to the motion controls while held
            line("Trackpad") {
                Picker("", selection: Binding(get: { map.trackpadSwipe }, set: { v in map.setTrackpadSwipe(v)
                    save(v ? "A trackpad moves the stick by its speed, as a mouse does." : "A trackpad finger holds the stick by where it is from where it landed, as a thumb.") })) {
                    Text("Stick").tag(false); Text("Swipe").tag(true)
                }
                .pickerStyle(.segmented).labelsHidden().frame(width: 150)
            }
            line("Motion while holding") {
                Menu(map.motionHold.map { KeyMap.label(target: $0) } ?? "None") {
                    Button("None") { map.setMotionHold(nil); save("No button turns the mouse to the motion controls.") }
                    ForEach(KeyMap.holdButtons, id: \.self) { t in
                        Button(KeyMap.label(target: t)) { map.setMotionHold(t); save("While \(KeyMap.label(target: t)) is held, the mouse and the trackpad turn the motion controls (a game's motion aiming).") }
                    }
                }
                .frame(width: 150)
            }
        }
        ForEach(0..<KeyMap.outs, id: \.self) { o in   // each output the mouse moves: its sensitivity and Invert Y axis, a row each (named for the output when the mouse moves several)
            if map.mouseMoves(o) {
                let name = map.mouseDest == o ? "" : "\(KeyMap.outputs[o]): "
                line("\(name)Sensitivity") { speedSlider(o) }
                if map.mouseDest == o {
                    line("\(name)Invert Y axis") {
                        Toggle("", isOn: Binding(get: { map.inverted(o) }, set: { map.invert(o, $0); save("\(KeyMap.outputs[o]): Invert Y axis \(map.inverted(o) ? "on" : "off").") }))
                            .labelsHidden()
                    }
                }
            }
        }
        Text("In the game a click captures the pointer; Esc lets it go. Right-click a row for a single mouse direction (on a button, a quick flick that way presses it).")
            .font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }

    private func header(_ title: String) -> some View { Text(title).font(.headline).padding(.top, 6) }
    /// A card of the grid: rows on the settings window's box colour and corners (Box in LauncherRow.swift), on its ground
    private func card<C: View>(@ViewBuilder _ content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 8) { content() }
            .padding(14).frame(maxWidth: .infinity, alignment: .leading)
            .background(Surface.box, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
    /// A row: its label at the left, its control at the right
    private func line<C: View>(_ label: String, @ViewBuilder _ control: () -> C) -> some View {
        HStack { Text(label); Spacer(minLength: 8); control() }
    }

    private var footnote: String {
        let whose = device.key == nil ? "" : own ? "The \(device.name)'s own mapping (Preset › Default sets it back). " : "The \(device.name) has the default mapping; a change gives it its own. "
        return whose + (view == .keyboard ? "Click a button, then press its key (or hold Shift, Control or Option and press a key), or click a mouse button; right-click for Clear, Add Input… or a mouse direction."
                          : "Click a button, then press a controller's button or push its stick; right-click for Clear or Add Input…. A controller's buttons are named for where they are, as on any controller.")
    }

    @ViewBuilder private func row(_ t: Int) -> some View {
        let keys = map.inputs(view, pad, t), title = keys.isEmpty ? "None" : keys.map { KeyMap.label(key: $0) }.joined(separator: ", ")
        line(KeyMap.label(target: t)) {
            if KeyMap.motion(t) {   // mouse movement only: the directions to pick
                Menu(title) { rowMenu(t) }.frame(minWidth: 140, alignment: .trailing)
            } else {
                Button(capturing == t ? (view == .keyboard ? "Press a key…" : "Press a button…") : title) { capturing == t ? stop() : start(t) }
                    .frame(minWidth: 140, alignment: .trailing)
                    .foregroundStyle(keys.isEmpty && capturing != t ? .secondary : .primary)
                    .contextMenu { rowMenu(t) }
            }
        }
    }
    /// A row's menu: Clear, Add Input… (not on a motion turn), and for the keyboard the mouse's four directions, added to its inputs
    @ViewBuilder private func rowMenu(_ t: Int) -> some View {
        let name = KeyMap.label(target: t)
        Button("Clear") { guard let p = editPad() else { return }; map.clear(view, p, t); save("\(name) has no input.") }
        if !KeyMap.motion(t) { Button("Add Input…") { start(t, add: true) } }
        if view == .keyboard {
            Divider()
            ForEach(KeyMap.mouseDirs, id: \.self) { d in
                Button(KeyMap.label(key: d)) {
                    let was = map.bind(.keyboard, 0, t, d, add: true)
                    save(was.map { "\(KeyMap.label(key: d)) is \(name) now, no longer \(KeyMap.label(target: $0)); in the game a click captures the pointer." } ?? "\(KeyMap.label(key: d)) is \(name) too; in the game a click captures the pointer.")
                }
            }
        }
    }

    /// A speed slider (0.2 to 10, tenths) with its value beside it, saved when the drag ends
    private func speedSlider(_ o: Int) -> some View {
        HStack {
            Slider(value: Binding(get: { Double(map.speed(o)) }, set: { map.setSpeed(o, Float(($0 * 10).rounded() / 10)) }), in: 0.2...10) { editing in
                if !editing { save(String(format: "%@: speed %.1f.", KeyMap.outputs[o], map.speed(o))) }
            }
            .frame(width: 110)
            Text(String(format: "%.1f", map.speed(o))).monospacedDigit().frame(width: 30)
        }
    }

    /// The view as a preset of its device in the presets folder, under a name the player types
    private func savePreset() {
        stop()
        let a = NSAlert()
        a.messageText = view == .keyboard ? "Save Keyboard Preset" : "Save Controller Preset"
        a.informativeText = "A preset in the presets folder, for every game. A preset of the same name is replaced."
        let f = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24)); f.placeholderString = "Name"
        a.accessoryView = f; a.addButton(withTitle: "Save"); a.addButton(withTitle: "Cancel")
        a.window.initialFirstResponder = f
        guard a.runModal() == .alertFirstButtonReturn else { return }
        let typed = f.stringValue.trimmingCharacters(in: .whitespaces)
        guard !typed.isEmpty else { return }
        if let path = map.savePreset(typed, view, pad) { status = "Saved as \(typed) (\((path as NSString).lastPathComponent))."; presets = KeyMap.presets(view) }
        else { status = "Could not save the preset." }
    }

    /// The map as launcher.DM_KEYMAP: removed while it is the default, so the default of a later build applies
    private func save(_ note: String) {
        let s = map.string   // "" for the default
        if s.isEmpty { UserDefaults.standard.removeObject(forKey: "launcher.DM_KEYMAP") } else { saved = s }
        status = note
    }

    /// Wait for the row's input: a key or a mouse button (the keyboard's view), or a controller's button or stick (a controller's view: one of that kind)
    private func start(_ t: Int, add: Bool = false) {
        stop()
        capturing = t; adding = add
        let d = view
        status = d == .keyboard ? "Press \(add ? "another" : "a") key or click a mouse button for \(KeyMap.label(target: t)) (Esc stops)."
                                : "Press \(add ? "another" : "a") button or push a stick on the \(device.name) for \(KeyMap.label(target: t)) (Esc stops)."
        // a controller's view: its buttons and sticks bind through startPicking's timer
        var pending: Int?   // a modifier pressed: bound alone if let go before a key
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged, .leftMouseDown, .rightMouseDown, .otherMouseDown]) { e in
            guard let t = capturing else { return e }
            let f = e.modifierFlags, code = Int(e.keyCode)
            if e.type == .keyDown && code == 53 && !f.contains(.shift) && !f.contains(.control) && !f.contains(.option) { stop(); status = ""; return nil }   // Esc: no change
            if d == .controller { return e.type == .keyDown && !f.contains(.command) ? nil : e }   // a controller's view takes no key or click
            if e.type == .leftMouseDown || e.type == .rightMouseDown || e.type == .otherMouseDown {   // a mouse button is an input as a key is (the click that started this has ended)
                pending = nil
                if let k = KeyMap.mouseKey(Int(e.buttonNumber)) { bind(t, KeyMap.slot(k, f)) } else { NSSound.beep() }
                return nil
            }
            if e.type == .flagsChanged {
                // a Shift, Control or Option key: down, it may start a chord; up with no key between, it is the binding. ⌘, Caps Lock and fn are not bindable
                guard let bit = KeyMap.modifierBits[code] else { return e }
                let down = f.rawValue & bit != 0
                if down { pending = code } else if pending == code { pending = nil; bind(t, code) }
                return nil
            }
            pending = nil
            if e.isARepeat { return nil }
            if f.contains(.command) { return e }   // ⌘ shortcuts stay the menus'
            let slot = KeyMap.slot(code, f)
            if KeyMap.bindable(slot) { bind(t, slot) } else { NSSound.beep() }
            return nil
        }
    }

    private func bind(_ t: Int, _ code: Int) {
        guard KeyMap.fits(t, code) else { NSSound.beep(); return }
        let also = adding, v = view
        guard let p = editPad() else { stop(); return }
        let was = map.bind(v, p, t, code, add: also)
        stop()
        let key = KeyMap.label(key: code), name = KeyMap.label(target: t)
        save(was.map { "\(key) is \(name)\(also ? " too" : "") now; \(KeyMap.label(target: $0)) \(map.inputs(v, p, $0).isEmpty ? "has no input" : "keeps its other inputs")." } ?? "\(key) is \(name)\(also ? " too" : "").")
    }

    private func stop() {
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil; capturing = nil; adding = false
    }
}
