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
            + (m.audioDeviceChanged ? 1 : 0)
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
                if m.values["DM_MIC"] == "1" { MicrophoneDeviceRow(m: m) }
                AccountUserRow(checking: checking)
                CloudSavesRow(checking: checking)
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

/// The microphone's input device, a row of the basic box while Microphone is on. Held in LauncherModel so DM_SAVED_CHOICES=0 and Quit leave launcher.DM_MIC_DEVICE
/// intact while Play exports DM_MIC_DEVICE for the run; a DM_MIC_DEVICE set at launch or by an env file wins, and is shown here.
private struct MicrophoneDeviceRow: View {
    @ObservedObject var m: LauncherModel
    @State private var devices = MicrophoneInputDevices.list()

    private var locked: Bool { m.micDeviceFixed }
    private var fixedBy: String? {
        locked ? (m.fromLaunch.contains("DM_MIC_DEVICE") ? "Set at launch" : "Set by an env file") : nil
    }

    private var options: [[String]] {
        let value = m.micDevice
        return [["default", "System Default"]]
            + (value != "default" && !devices.contains { $0.uid == value } ? [[value, "Selected device unavailable"]] : [])
            + devices.map { [$0.uid, $0.name] }
    }

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "waveform.badge.mic") {
                Text("Microphone input").opacity(locked ? 0.5 : 1)
                if let fixedBy { Text(fixedBy).font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer(minLength: 8)
            MenuChoice(title: "Microphone input", options: options, value: m.micDevice, set: { m.micDevice = $0 })
                .disabled(locked)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            devices = MicrophoneInputDevices.list()
        }
    }
}

/// The game's audio output device, a row of Advanced settings on Mac. Held in LauncherModel so DM_SAVED_CHOICES=0 and Quit leave launcher.DM_AUDIO_DEVICE
/// intact while Play exports DM_AUDIO_DEVICE (UID) for the run; a DM_AUDIO_DEVICE set at launch or by an env file wins, and is shown here.
struct AudioOutputDeviceRow: View {
    @ObservedObject var m: LauncherModel
    @State private var devices = AudioOutputDevices.list()

    private var locked: Bool { m.audioDeviceFixed }
    private var fixedBy: String? {
        locked ? (m.fromLaunch.contains("DM_AUDIO_DEVICE") ? "Set at launch" : "Set by an env file") : nil
    }

    private var options: [[String]] {
        let value = m.audioDevice
        let matched = devices.contains { $0.uid == value }
        return [["default", "System Default"]]
            + (value != "default" && !matched ? [[value, "Selected device unavailable"]] : [])
            + devices.map { [$0.uid, $0.name] }
    }

    var body: some View {
        HStack(spacing: 12) {
            RowLabel(icon: "speaker.wave.2", changed: m.audioDeviceChanged, changedHelp: "Changed from System Default") {
                HStack(spacing: 6) {
                    Text("Audio output").opacity(locked ? 0.5 : 1)
                    InfoButton(title: "Audio output", text: "Sends the game's audio to a specific output device instead of the system default (for example, to a TV while you use headphones on your Mac).")
                }
                if let fixedBy { Text(fixedBy).font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer(minLength: 8)
            MenuChoice(title: "Audio output", options: options, value: m.audioDevice, set: { m.audioDevice = $0 })
                .disabled(locked)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            devices = AudioOutputDevices.list()
        }
    }
}

private struct AudioOutputDevice: Identifiable, Hashable {
    let uid: String
    let name: String
    var id: String { uid }
}

private enum AudioOutputDevices {
    static func list() -> [AudioOutputDevice] {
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
            guard hasOutput(device), let uid = string(device, selector: kAudioDevicePropertyDeviceUID),
                  let name = string(device, selector: kAudioObjectPropertyName), !uid.isEmpty else { return nil }
            return AudioOutputDevice(uid: uid, name: name)
        }.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    private static func hasOutput(_ device: AudioDeviceID) -> Bool {
        var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                                 mScope: kAudioDevicePropertyScopeOutput,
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
/// The folder stays as it is while Play checks it (`checking`): the check and its question are about the folder the game then starts with.
struct CloudSavesRow: View {
    let checking: Bool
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
                    Button("Choose Folder…", action: choose).disabled(checking)
                } else {
                    Menu("Change…") {
                        Button("Choose Another Folder…", action: choose)
                        Button("Show in Finder") { NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: folder) }
                        Divider()
                        Button("Turn Off Cloud Saves") { folder = "" }
                    }
                    .fixedSize()
                    .disabled(checking)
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
    if getenv("DM_MIC_DEVICE") != nil && !keys.contains("DM_MIC_DEVICE") { keys.append("DM_MIC_DEVICE") }
    if getenv("DM_AUDIO_DEVICE") != nil && !keys.contains("DM_AUDIO_DEVICE") { keys.append("DM_AUDIO_DEVICE") }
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
