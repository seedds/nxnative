// Mac app launcher: the settings window shown before the game starts, in the launcher's own process (launcher.c calls dm_mac_launcher before it starts the host). Its settings come from the
// app's Resources/dm/launcher.json (dm/games/settings.py with SETTINGS_PLATFORM=mac); the model and the rows are the iOS launcher's (dm/ios/Sources/LauncherSettings.swift, LauncherRow.swift),
// and so is the store: launcher.<VAR> in the app's preferences, which launcher.c reads when the window is not shown (docs/frontends.md, Saved choices). Basic settings (level basic) come
// first, the others under Advanced settings, each in the list's sections. Play puts the settings into this process's environment, which the host inherits; Quit and closing the window end the
// app without the game. "Show this window at launch" off: no window unless Option is held at launch, and launcher.c applies the saved choices. The window never takes focus by itself: an app
// opened in the background (open -g) keeps its window behind until the player switches to it
import AppKit
import QuartzCore
import SwiftUI
import MetalFX
import GameController
import CoreAudio

private struct DesktopControls: View {
    // Physical ANSI positions. Command, Option, Fn and Caps Lock stay with macOS.
    static let actions = ["A","B","X","Y","Left stick click","Right stick click","L","R","ZL","ZR",
                          "Plus","Minus","D-pad left","D-pad up","D-pad right","D-pad down",
                          "Move up","Move down","Move left","Move right","Camera up","Camera down",
                          "Camera left","Camera right","SL","SR","Shake"]
    static let defaults: [Int:Int] = [
        13:16,1:17,0:18,2:19,38:0,40:1,32:2,34:3,3:4,5:5,12:6,14:7,6:8,8:9,36:10,48:11,
        123:12,126:13,124:14,125:15,33:24,30:25,49:0,53:10,56:8,60:8,18:2,19:3,20:6,21:9,
        128:1,129:7,130:8,131:14,132:12
    ]
    static let names: [Int:String] = {
        var names = [Int:String]()
        let labels = "A S D F H G Z X C V § B Q W E R Y T 1 2 3 4 6 5 = 9 7 - 8 0 ] O U [ I P Return L J ' K ; \\ , / N M . Tab Space ` Delete".split(separator:" ")
        for (code, label) in labels.enumerated() { names[code] = String(label) }
        names.merge([53:"Escape",56:"Left Shift",60:"Right Shift",59:"Left Control",62:"Right Control",
                     123:"←",124:"→",125:"↓",126:"↑",128:"Left click",129:"Right click",130:"Middle click",
                     131:"Scroll up",132:"Scroll down"]) { _, b in b }
        return names
    }()
    @AppStorage("AscDesktopEnabled") private var enabled = true
    @AppStorage("AscPointerGain") private var gain = 100.0
    @AppStorage("AscPointerX") private var flipX = false
    @AppStorage("AscPointerY") private var flipY = false
    @AppStorage("AscDesktopBindings") private var saved = ""
    private static func bindings(_ text: String) -> [Int:Int] {
        guard let map = try? JSONDecoder().decode([Int:Int].self, from: Data(text.utf8)) else { return defaults }
        guard map.allSatisfy({ names[$0.key] != nil && (-1..<actions.count).contains($0.value) }) else { return defaults }
        return defaults.merging(map) { _, newValue in newValue }
    }
    @AppStorage("AscGamepadBindings") private var pad = ""
    static let padNames = ["A","B","X","Y","LS","RS","L","R","ZL","ZR","Plus","Minus","Left","Up","Right","Down"]
    static let dualShock = ["Circle","Cross","Triangle","Square","L3","R3","L1","R1","L2","R2","Options","Share","←","↑","→","↓"]
    static func padBindings(_ raw: String) -> [Int] {
        if let values = try? JSONDecoder().decode([Int].self, from:Data(raw.utf8)),
           values.count == 16, values.allSatisfy({ (-1...15).contains($0) }) { return values }
        return Array(0..<16)
    }
    static func apply() {
        let p = UserDefaults.standard
        let buttons = padBindings(p.string(forKey:"AscGamepadBindings") ?? "")
        let overrides = buttons.enumerated().compactMap { index, target -> String? in
            if index == target { return nil }
            return padNames[index] + "=" + (target < 0 ? "none" : padNames[target])
        }
        if !overrides.isEmpty { setenv("DM_PAD_MAP", overrides.joined(separator:","), 0) }
        guard (p.object(forKey:"AscDesktopEnabled") as? Bool ?? true) else { return }
        let map = bindings(p.string(forKey:"AscDesktopBindings") ?? "")
        let savedGain = p.object(forKey:"AscPointerGain") as? Double ?? 100
        let gain = savedGain.isFinite ? min(400, max(10, savedGain)) : 100
        let options = [Int(gain), p.bool(forKey:"AscPointerX") ? 1 : 0, p.bool(forKey:"AscPointerY") ? 1 : 0]
        let codes = (0..<133).map { map[$0] ?? -1 }
        setenv("DM_ASC_DESKTOP", (options + codes).map(String.init).joined(separator:","), 0)
    }
    private func row(_ code: Int) -> some View {
        Picker(Self.names[code] ?? "Key", selection: Binding<Int>(get: {
            Self.bindings(saved)[code] ?? -1
        }, set: { value in
            var map = Self.bindings(saved)
            map[code] = value
            if let data = try? JSONEncoder().encode(map) { saved = String(decoding:data, as:UTF8.self) }
        })) {
            Text("Unbound").tag(-1)
            ForEach(Self.actions.indices, id: \.self) { index in Text(Self.actions[index]).tag(index) }
        }
    }
    private func padRow(_ index: Int) -> some View {
        Picker(Self.dualShock[index], selection: Binding<Int>(get: {
            Self.padBindings(pad)[index]
        }, set: { value in
            var map = Self.padBindings(pad)
            map[index] = value
            if let data = try? JSONEncoder().encode(map) { pad = String(decoding:data, as:UTF8.self) }
        })) {
            Text("Unbound").tag(-1)
            ForEach(0..<16, id: \.self) { i in Text(Self.actions[i]).tag(i) }
        }
    }
    var body: some View {
        Section("Mouse and keyboard") {
            Toggle("Automatic switching with controller", isOn: $enabled)
            if enabled {
                Text("Set Keyboard mode to Shared for automatic switching. Click or use WASD to capture the pointer. Option releases it. Press a controller button or move a stick to switch back.").foregroundStyle(.secondary)
                Slider(value: $gain, in: 10...400, step: 5) { Text("Camera \(Int(gain))%") }
                Toggle("Invert horizontal camera", isOn: $flipX)
                Toggle("Invert vertical camera", isOn: $flipY)
                DisclosureGroup("Mouse and trackpad") {
                    ForEach(128...132, id: \.self) { row($0) }
                    Text("Scrolling or a two-finger swipe sends button taps. The game decides which items or menus respond.").foregroundStyle(.secondary)
                }
                DisclosureGroup("Keyboard bindings") {
                    Text("Bindings use physical key positions. Option always releases the pointer. The game receives Nintendo button names.").foregroundStyle(.secondary)
                    ForEach(Self.names.keys.filter { $0 < 128 }.sorted { Self.names[$0]! < Self.names[$1]! }, id: \.self) { row($0) }
                }
                Button("Reset desktop bindings and camera") { saved = ""; gain = 100; flipX = false; flipY = false }
            } else {
                Text("Classic keyboard and touch emulation. Your gamepad remains available.").foregroundStyle(.secondary)
            }
        }
        Section("Controller buttons") {
            DisclosureGroup("Remap gamepad") {
                Text("Labels assume a DualShock 4 using position mapping. Changes apply to all gamepads.").foregroundStyle(.secondary)
                ForEach(0..<16, id: \.self) { padRow($0) }
                Button("Restore controller buttons") { pad = "" }
            }
        }
    }
}

private enum TVProfile {
    static var interpolation: Bool {
        guard let gpu = MTLCreateSystemDefaultDevice() else { return false }
        return gpu.supportsFamily(.metal4) && MTLFXFrameInterpolatorDescriptor.supportsMetal4FX(gpu)
    }
    static let autoKey = "AscensionAutomaticDisplay161"
    static var automatic: Bool { UserDefaults.standard.object(forKey: autoKey) as? Bool ?? true }
    static var quality: String { UserDefaults.standard.string(forKey: "AscensionQuality20") ?? "balanced" }
    static let floorKey = "AscensionFullScene27"
    static let fullScene = ["DM_OPMODE":"1", "DM_GFX_SCALE":"0", "DM_RENDER_SCALE":"1.00", "DM_DYNAMIC_RESOLUTION":"0"]
    static var lockScene: Bool { UserDefaults.standard.bool(forKey: floorKey) }
    static let fullScaleKey = "AscensionFullScaleOnMacBook"
    static var fullScale: Bool { UserDefaults.standard.object(forKey: fullScaleKey) as? Bool ?? true }
    static func applyFilters() {
        guard info("DMAscensionProfile") == "ascension" else { return }
        let prefs = UserDefaults.standard
        DesktopControls.apply()
        setenv("DM_ASC_RETINA", (prefs.object(forKey: "AscensionRetina27") as? Bool ?? true) ? "1" : "0", 0)
        setenv("DM_ASC_AA", prefs.string(forKey: "AscensionEdges20") ?? "temporal", 0)
        if let root = Bundle.main.resourceURL?.appendingPathComponent("AscensionScene") {
            func enabled(_ key: String) -> Bool { prefs.object(forKey: key) as? Bool ?? true }
            let mask = (enabled("AscensionShadows14") ? 1 : 0) + (enabled("AscensionWater14") ? 2 : 0)
            var paths = getenv("DM_ROMFS_OVERLAY").map { String(cString: $0).split(separator: ":").map(String.init) } ?? []
            var groups = (prefs.object(forKey: "AscensionFoliage14") as? Bool ?? false) ? ["foliage"] : []
            if !(prefs.object(forKey: "AscensionFieldDof17") as? Bool ?? false) { groups.append("focus") }
            if mask != 0 { groups.append("scene" + String(mask)) }
            for group in groups {
                let path = root.appendingPathComponent(group).path
                if FileManager.default.fileExists(atPath: path), !paths.contains(path) { paths.append(path) }
            }
            if !paths.isEmpty { setenv("DM_ROMFS_OVERLAY", paths.joined(separator: ":"), 1) }
        }
        setenv("DM_ASC_HDR_ROLL", prefs.string(forKey: "AscensionHighlights20") ?? "natural", 0)
    }
    static func settings(builtIn: Bool, hz: Int, preset: String = quality, fullScaleOnMacBook: Bool = fullScale) -> [String:String] {
        let fast = builtIn && hz >= 119
        let full = builtIn && fullScaleOnMacBook
        let scale: String
        switch preset {
        case "light": scale = fast ? "0.70" : "0.80"
        case "quality": scale = full ? "1.00" : (fast ? "0.90" : "0.95")
        case "ultra": scale = "1.00"
        default: scale = full ? "1.00" : (fast ? "0.80" : "0.90")
        }
        return ["DM_FPS_TARGET":fast ? "40" : "30", "DM_FRAMEGEN":"0",
                "DM_UPSCALER":"metalfx", "DM_PRESENT_UPSCALE":"off",
                "DM_SCREEN_ASPECT":builtIn ? "auto" : "0",
                "DM_NVN_ANISO":preset == "light" ? "8" : "16", "DM_RENDER_SCALE":scale,
                "DM_UPSCALER_SHARPNESS":preset == "ultra" ? "0.80" : "0.70", "DM_DYNAMIC_RESOLUTION":"0", "DM_FPS_HOLD":"on"]
    }
    static func plan(_ screen: NSScreen?) -> [String:String] {
        let id = screen?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? UInt32 ?? CGMainDisplayID()
        let fixed = CGDisplayCopyDisplayMode(id)?.refreshRate ?? 0
        let hz = fixed > 0 ? Int(fixed.rounded()) : screen?.maximumFramesPerSecond ?? 60
        var values = automatic ? settings(builtIn: CGDisplayIsBuiltin(id) != 0, hz: hz) : [:]
        if lockScene { values.merge(fullScene) { _, pinned in pinned } }
        return values
    }
    static func configure(_ model: LauncherModel, _ screen: NSScreen?) {
        guard automatic || lockScene, info("DMAscensionProfile") == "ascension" else { return }
        let values = plan(screen)
        for s in model.settings where !model.fixed.contains(s.env) {
            if let value = values[s.env], s.accepts(value) { model.values[s.env] = value }
        }
    }
    static func outputName() -> String {
        var d = AudioDeviceID(0), n = UInt32(MemoryLayout<AudioDeviceID>.size)
        var a = AudioObjectPropertyAddress(mSelector:kAudioHardwarePropertyDefaultOutputDevice,
            mScope:kAudioObjectPropertyScopeGlobal, mElement:kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &a, 0, nil, &n, &d) == 0 else { return "System default" }
        a.mSelector = kAudioObjectPropertyName
        var name: Unmanaged<CFString>?
        n = UInt32(MemoryLayout.size(ofValue:name))
        guard AudioObjectGetPropertyData(d, &a, 0, nil, &n, &name) == 0, let name else { return "System default" }
        return name.takeRetainedValue() as String
    }
}

private func info(_ key: String) -> String? { Bundle.main.object(forInfoDictionaryKey: key) as? String }

/// The host's comparison of the two saves (dm/host/save_sync.c). This launcher links save_sync.o but imports no C header (pack_app.py builds it with swiftc and no bridging
/// header), so the symbol is declared here.
@_silgen_name("save_sync_report")
private func save_sync_report(_ save: UnsafePointer<CChar>, _ title: UnsafePointer<CChar>, _ folder: UnsafePointer<CChar>?, _ waitMs: Int32,
                              _ out: UnsafeMutablePointer<CChar>, _ n: Int) -> Int32

/// Cloud saves before Play: this Mac's save against the cloud's (SaveSyncReport, shared with the iPhone launcher), and the question it needs, as alerts.
/// It runs with the window's Play and, with the window off, before dmMacLauncher returns; DM_LAUNCHER=0 asks nothing (the host takes the newer save).
enum SaveCheck {
    enum Outcome { case play(String?), retry, cancel }

    /// Blocks while the cloud's file comes (SaveSyncReport.waitMs at most): call it off the main thread. nil: no report (sync is then left to the host as before)
    static func report(wait: Int32 = SaveSyncReport.waitMs) -> SaveSyncReport? {
        // getenv, not ProcessInfo.environment: launcher.c sets DM_SAVE and applies the env files in this process before the window
        guard let save = getenv("DM_SAVE") else { fputs("launcher: save sync: no DM_SAVE\n", stderr); return nil }
        guard let id = info("DMTitleID"), !id.isEmpty else { fputs("launcher: save sync: no DMTitleID\n", stderr); return nil }
        // the folder as launcher.c will pass it (cloud_saves_folder): DM_SAVE_SYNC from the launch environment or an env file, else the window's choice; "0" = off
        let folder = getenv("DM_SAVE_SYNC").map { String(cString: $0) } ?? (UserDefaults.standard.string(forKey: "cloudSaves.folder") ?? "")
        var buf = [CChar](repeating: 0, count: 1024)
        let r = (folder.isEmpty ? "0" : folder).withCString { save_sync_report(save, id, $0, wait, &buf, buf.count) }
        let line = String(decoding: buf.prefix { $0 != 0 }.map { UInt8(bitPattern: $0) }, as: UTF8.self)
        guard r == 0 else { fputs("launcher: save sync: no report on \(String(cString: save))\n", stderr); return nil }
        fputs("launcher: save sync: \(line)\n", stderr)
        var report = SaveSyncReport(line: line)
        if folder == "icloud", let file = cloudFile(id) {
            // An invalid file is reported as absent by the generic engine.
            // Do not turn an unreadable or conflicted cloud save into a first upload.
            let fm = FileManager.default
            let flags = driveFlags(file)
            if flags?.ubiquitousItemUploadingError != nil || flags?.ubiquitousItemDownloadingError != nil {
                // A stale provider copy cannot safely authorize a pull or overwrite.
                report?.sync = false
            }
            if flags?.ubiquitousItemHasUnresolvedConflicts == true || flags?.ubiquitousItemDownloadingError != nil ||
                report?.sameTitle == false ||
                (report?.cloud == 0 && fm.fileExists(atPath: file.path)) {
                report?.cloud = -1
            }
        }
        return report
    }

    static func cloudFile(_ id: String) -> URL? {
        guard !id.isEmpty, !id.contains("/") else { return nil }
        return FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Library/Mobile Documents/com~apple~CloudDocs/nxnative Saves")
            .appending(component: id.uppercased()).appending(component: "save.dmsync")
    }

    // File Provider may expose a per-item upload error only via directory enumeration.
    static func driveFlags(_ file: URL) -> URLResourceValues? {
        let keys: Set<URLResourceKey> = [.isUbiquitousItemKey, .ubiquitousItemIsUploadedKey,
            .ubiquitousItemIsUploadingKey, .ubiquitousItemUploadingErrorKey, .ubiquitousItemDownloadingErrorKey,
            .ubiquitousItemDownloadingStatusKey, .ubiquitousItemHasUnresolvedConflictsKey]
        let siblings = try? FileManager.default.contentsOfDirectory(at: file.deletingLastPathComponent(),
            includingPropertiesForKeys: Array(keys))
        let item = siblings?.first { $0.lastPathComponent == file.lastPathComponent } ?? file
        return try? item.resourceValues(forKeys: keys)
    }

    static func status() -> AscensionSyncStatus {
        guard let id = info("DMTitleID"), let file = cloudFile(id),
              let r = report(wait: 2500) else { return .unavailable }
        let flags = driveFlags(file)
        let current = flags?.isUbiquitousItem == true && flags?.ubiquitousItemIsUploaded == true &&
            flags?.ubiquitousItemDownloadingStatus == .current && flags?.ubiquitousItemIsUploading != true
        let failed = flags?.ubiquitousItemUploadingError != nil || flags?.ubiquitousItemDownloadingError != nil
        return AscensionSyncStatus.resolve(r, current: current, failed: failed,
            fileConflict: flags?.ubiquitousItemHasUnresolvedConflicts == true)
    }

    /// The question the report needs, as a modal alert; `cancel` names the way back ("Cancel" to the window, "Quit" without one)
    static func ask(_ r: SaveSyncReport?, cancel: String) -> Outcome {
        if let mode = getenv("DM_SAVE_SYNC"), String(cString: mode) == "icloud",
           r == nil || r?.sync == false { return .play("offline") }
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
        case .unreadable:
            let a = NSAlert()
            a.messageText = "Couldn’t verify the iCloud save"
            a.informativeText = "You can keep playing on this Mac. Your progress will stay here until Ascension can compare both saves."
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
    static func withoutWindow() -> Bool {
        final class Box: @unchecked Sendable { let lock = NSLock(); var report: SaveSyncReport?; var waiting = false }
        let app = NSApplication.shared
        defer { app.setActivationPolicy(.prohibited) }
        while true {
            let box = Box(), sem = DispatchSemaphore(value: 0)
            DispatchQueue.global(qos: .userInitiated).async {
                let r = report()
                box.lock.lock(); box.report = r; box.lock.unlock()
                sem.signal()
                DispatchQueue.main.async { if box.waiting { app.abortModal() } }   // runs inside the waiting alert's modal loop, if there is one
            }
            if sem.wait(timeout: .now() + 0.5) == .timedOut {   // a cloud file to download: say so, and let the player go on without it
                app.setActivationPolicy(.regular); app.activate()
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
            if case .play = SaveSyncReport.step(r), case .play(let choice) = ask(r, cancel: "Quit") { apply(choice); return true }
            app.setActivationPolicy(.regular); app.activate()
            switch ask(r, cancel: "Quit") {
            case .play(let choice): apply(choice); return true
            case .retry: continue
            case .cancel: return false
            }
        }
    }
}

private enum AscensionPage: String, CaseIterable {
    case display = "Display", graphics = "Graphics", performance = "Performance", controls = "Controls", audio = "Audio", diagnostics = "Diagnostics"

    var icon: String {
        switch self {
        case .display: return "display"
        case .graphics: return "sparkles"
        case .performance: return "speedometer"
        case .controls: return "gamecontroller"
        case .audio: return "speaker.wave.2"
        case .diagnostics: return "waveform.path.ecg"
        }
    }

    static func page(for setting: Setting) -> Self {
        switch setting.env {
        case "DM_AUDIO_MUTE", "DM_MIC", "DM_MIC_GAIN": return .audio
        case "DM_RUMBLE", "DM_RUMBLE_GAIN", "DM_RUMBLE_MIN", "DM_PAD_PRESS_TO_JOIN", "DM_PAD_LETTERS", "DM_KBD_PLAYER", "DM_PAD_BACKGROUND", "DM_STICK_DEADZONE_L", "DM_STICK_DEADZONE_R", "DM_SW2": return .controls
        case "DM_PSO_WARM_MAX", "DM_PAUSE_ON_FOCUS_LOSS": return .performance
        case "DM_NVN_ANISO": return .graphics
        case "DM_OPMODE", "DM_FULLSCREEN", "DM_EXPERIMENTAL_HDR", "DM_SCREEN_ASPECT": return .display
        case "DM_RENDER_SCALE", "DM_GFX_SCALE", "DM_PRESENT_UPSCALE", "DM_PRESENT_SHARPEN", "DM_DYNAMIC_RESOLUTION", "DM_UPSCALER", "DM_UPSCALER_SHARPNESS": return .graphics
        case "DM_FG_METHOD", "DM_FRAMEGEN", "DM_FPS_TARGET", "DM_PRESENT_SNAP", "DM_PSO_MTL4", "DM_PSO_PREBUILD", "DM_NVN_ENC_THREAD", "DM_FPS_HOLD": return .performance
        default: return .diagnostics
        }
    }
}

private struct AscensionSidebar: NSViewRepresentable {
    @Binding var page: AscensionPage

    func makeCoordinator() -> Coordinator { Coordinator(page: $page) }

    func makeNSView(context: Context) -> NSVisualEffectView {
        let material = NSVisualEffectView()
        material.material = .sidebar
        material.blendingMode = .behindWindow
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 5
        stack.translatesAutoresizingMaskIntoConstraints = false
        let glass = NSGlassEffectView()
        glass.cornerRadius = 16
        glass.translatesAutoresizingMaskIntoConstraints = false
        glass.contentView = stack
        material.addSubview(glass)
        NSLayoutConstraint.activate([
            glass.leadingAnchor.constraint(equalTo: material.leadingAnchor, constant: 12),
            glass.trailingAnchor.constraint(equalTo: material.trailingAnchor, constant: -12),
            glass.topAnchor.constraint(equalTo: material.topAnchor, constant: 18),
            stack.leadingAnchor.constraint(equalTo: glass.leadingAnchor, constant: 8),
            stack.trailingAnchor.constraint(equalTo: glass.trailingAnchor, constant: -8),
            stack.topAnchor.constraint(equalTo: glass.topAnchor, constant: 8),
            stack.bottomAnchor.constraint(equalTo: glass.bottomAnchor, constant: -8)
        ])
        for (index, page) in AscensionPage.allCases.enumerated() {
            let button = NSButton(title: page.rawValue, target: context.coordinator, action: #selector(Coordinator.select(_:)))
            button.image = NSImage(systemSymbolName: page.icon, accessibilityDescription: nil)
            button.imagePosition = .imageLeading
            button.bezelStyle = .recessed
            button.setButtonType(.pushOnPushOff)
            button.alignment = .left
            button.tag = index
            stack.addArrangedSubview(button)
            button.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
            button.heightAnchor.constraint(greaterThanOrEqualToConstant: 30).isActive = true
            context.coordinator.buttons.append(button)
        }
        return material
    }

    func updateNSView(_ view: NSVisualEffectView, context: Context) {
        for (index, button) in context.coordinator.buttons.enumerated() {
            button.state = AscensionPage.allCases[index] == page ? .on : .off
        }
    }

    final class Coordinator: NSObject {
        var buttons: [NSButton] = []
        var page: Binding<AscensionPage>
        init(page: Binding<AscensionPage>) { self.page = page }
        @objc func select(_ sender: NSButton) {
            page.wrappedValue = AscensionPage.allCases[sender.tag]
            sender.state = .on
        }
    }
}

private func launcherAppearance(_ choice: String) -> NSAppearance? {
    switch choice {
    case "light": return NSAppearance(named: .aqua)
    case "dark": return NSAppearance(named: .darkAqua)
    default: return nil
    }
}

struct LauncherView: View {
    @ObservedObject var m: LauncherModel
    let done: (Bool) -> Void
    let fit: (CGFloat) -> Void
    @AppStorage("window.show") private var show = true
    @AppStorage("window.appearance") private var appearance = "system"
    @AppStorage("window.advanced") private var advanced = false
    @State private var checking = false
    @State private var check = 0   // which Play the running check is for: one the player went on from without it is dropped

    @State private var cloudStatus = AscensionSyncStatus.checking
    @State private var refreshing = false
    private var cloudEnabled: Bool { info("DMAscensionProfile") == "ascension" &&
        (Bundle.main.object(forInfoDictionaryKey: "DMSaveSyncChoice") as? Bool) == true }

    @AppStorage(TVProfile.floorKey) private var lockScene = false
    @AppStorage("AscensionRetina27") private var retinaDetail = true
    @AppStorage(TVProfile.fullScaleKey) private var fullScaleOnMacBook = true
    @AppStorage("AscensionQuality20") private var sceneQuality = "balanced"
    @AppStorage("AscensionEdges20") private var edges = "temporal"
    @AppStorage("AscensionFoliage14") private var foliage = false
    @AppStorage("AscensionFieldDof17") private var fieldDof = false
    @AppStorage("AscensionShadows14") private var shadows = true
    @AppStorage("AscensionWater14") private var water = true
    @AppStorage("AscensionHighlights20") private var highlights = "natural"
    @AppStorage("AscensionAutomaticDisplay161") private var automaticDisplay = true

    private func refreshCloud() {
        guard cloudEnabled, !refreshing, !checking else { return }
        refreshing = true
        DispatchQueue.global(qos: .utility).async {
            let result = SaveCheck.status()
            DispatchQueue.main.async {
                refreshing = false
                if !checking { cloudStatus = result }
            }
        }
    }

    @State private var page = AscensionPage.display
    @AppStorage("DMSpatialAudioRouteV2") private var audioMode = 0
    @AppStorage("DMSpeakerOutputPreference") private var speakerMode = 0
    private var ascension: Bool { Bundle.main.bundleIdentifier?.hasPrefix("org.nxnative.oot.ascension.") == true }

    var body: some View {
        if ascension { ascensionBody } else { legacyBody }
    }

    private var ascensionBody: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                AscensionSidebar(page: $page).frame(width: 172)
                Divider()
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 14) {
                        Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 48, height: 48).accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Ascension").font(.title2.weight(.semibold))
                            Text("Ocarina of Time · Apple Silicon Edition").foregroundStyle(.secondary)
                        }
                        if cloudEnabled {
                            Spacer(minLength: 8)
                            Button { refreshCloud() } label: {
                                VStack(alignment: .trailing, spacing: 4) {
                                    Label("iCloud Saves", systemImage: cloudStatus.symbol)
                                        .font(.subheadline.weight(.medium))
                                    Text(checking || refreshing ? "Checking…" : cloudStatus.rawValue)
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                            .buttonStyle(.plain)
                            .help("Check iCloud Drive again. Changes are compared before play.")
                            .accessibilityLabel("iCloud Saves, " + cloudStatus.rawValue)
                            .onAppear { refreshCloud() }
                            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didChangeScreenNotification)) { note in
                                if let window = note.object as? NSWindow, window.isKeyWindow {
                                    TVProfile.configure(m, window.screen)
                                }
                            }
                            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didChangeScreenParametersNotification)) { _ in
                                TVProfile.configure(m, NSApp.keyWindow?.screen ?? NSScreen.main)
                            }
                            .onReceive(Timer.publish(every: 20, on: .main, in: .common).autoconnect()) { _ in
                                if cloudStatus == .pending || cloudStatus == .unavailable { refreshCloud() }
                            }
                            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in refreshCloud() }
                        }
                    }.padding(22)
                    Divider()
                    Form {
                        Section {
                            if page == .graphics, let tier = m.settings.first(where: { $0.env == "DM_GFX_SCALE" }) {
                                preset(tier)
                            }
                            ForEach(m.settings.filter { AscensionPage.page(for: $0) == page && m.visible($0) && $0.env != "DM_GFX_SCALE" }) {
                                SettingRow(s: $0, m: m)
                                    .disabled((lockScene && TVProfile.fullScene[$0.env] != nil) ||
                                              (cloudEnabled && automaticDisplay && TVProfile.settings(builtIn: false, hz: 60)[$0.env] != nil))
                            }
                        } header: { Text(page.rawValue).accessibilityAddTraits(.isHeader) }
                        availability
                    }.formStyle(.grouped).id(page)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            }.frame(maxHeight: .infinity)
            Divider()
            HStack {
                Toggle("Show this window at launch", isOn: $show).toggleStyle(.checkbox)
                Spacer()
                Button("Quit") { done(false) }
                if checking {
                    ProgressView().controlSize(.small)
                    Button("Play Offline") { checking = false; SaveCheck.apply("offline"); done(true) }
                }
                Button("Launch Game") { if cloudEnabled { start() } else { done(true) } }
                    .disabled(checking)
                    .buttonStyle(.borderedProminent).controlSize(.large).keyboardShortcut(.defaultAction)
            }.padding(16)
        }
        .onChange(of: appearance) { _, choice in
            NSApp.keyWindow?.appearance = launcherAppearance(choice)
        }
    }

    private func preset(_ setting: Setting) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Graphics quality").font(.headline)
            HStack(spacing: 12) {
                ForEach(setting.options ?? [], id: \.[0]) { option in
                    let selected = m.values[setting.env] == option[0]
                    Button {
                        m.edit(setting, option[0])
                    } label: {
                        HStack {
                            Image(systemName: option[0] == "1" ? "bolt.fill" : "sparkles")
                            VStack(alignment: .leading, spacing: 3) {
                                Text(option[1]).font(.headline)
                                Text((option[0] == "1" ? "1536 × 864" : "1920 × 1080") +
                                     (m.values["DM_SCREEN_ASPECT"] == "auto" ? " · 16:9 baseline" : " docked"))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer(minLength: 0)
                            if selected { Image(systemName: "checkmark.circle.fill").foregroundStyle(Color.accentColor) }
                        }.padding(9).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.bordered)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                    .disabled(lockScene || m.fixed.contains(setting.env))
                }
            }
            Text(m.fixed.contains(setting.env) ? "Graphics quality is set by a launch override." : lockScene ? "Full resolution locks the docked Quality tier." : "Base sizes shown before render scale and dynamic resolution.")
                .font(.footnote).foregroundStyle(.secondary)
            if m.values["DM_SCREEN_ASPECT"] == "auto" {
                Text("Matching a taller window keeps the scene width and increases its height. At 16:10, docked Performance is 1536 × 960 and Quality is 1920 × 1200. More pixels may increase GPU time.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
        }.padding(.vertical, 4)
    }

    @ViewBuilder private var availability: some View {
        switch page {
        case .display:
            let screen = NSApp.keyWindow?.screen ?? NSScreen.main
            Section("Appearance") {
                Picker("Appearance", selection: $appearance) {
                    Text("System").tag("system")
                    Text("Light").tag("light")
                    Text("Dark").tag("dark")
                }.pickerStyle(.segmented)
            }
            if info("DMAscensionProfile") == "ascension" {
                Section("HDR highlights") {
                    Picker("Highlight roll-off", selection: $highlights) {
                        Text("Original").tag("off")
                        Text("Natural").tag("natural")
                        Text("Soft").tag("soft")
                    }
                    Text("Natural and Soft smooth the brightest tones using the active display’s HDR headroom. SDR is unchanged.").foregroundStyle(.secondary)
                }
            }
            Section("Display status") {
                LabeledContent("Launcher display", value: screen?.localizedName ?? "Unavailable")
                if let screen {
                    let mode = screen.maximumPotentialExtendedDynamicRangeColorComponentValue > 1
                    LabeledContent("Display capability", value: mode ? "Extended dynamic range" : "Standard dynamic range")
                }
                if let display = screen?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? UInt32,
                   let mode = CGDisplayCopyDisplayMode(display) {
                    LabeledContent("Output pixels", value: "\(mode.pixelWidth) × \(mode.pixelHeight)")
                    if mode.refreshRate > 0 { LabeledContent("Refresh rate", value: String(format: "%.2f Hz", mode.refreshRate)) }
                }
                LabeledContent("Effective output", value: "Reported by the game after launch")
                if m.settings.contains(where: { $0.env == "DM_SCREEN_ASPECT" }) {
                    Text("Match Display / Window uses the actual game window’s safe area, including native fullscreen. The effective picture shape is reported in Display and Diagnostics after launch. Resize changes take effect on the next launch.")
                        .foregroundStyle(.secondary)
                }
                Text("Docked mode uses the game’s HDR10 signal on an HDR display. The Mac adapts it to the active screen.").foregroundStyle(.secondary)
            }
        case .graphics:
            if info("DMAscensionProfile") == "ascension" {
                Section("Scene detail") {
                    Toggle("Keep 3D at full resolution", isOn: $lockScene)
                        .onChange(of: lockScene) { _, _ in
                            TVProfile.configure(m, NSApp.keyWindow?.screen ?? NSScreen.main)
                        }
                        .disabled(TVProfile.fullScene.keys.contains { m.fixed.contains($0) })
                    if lockScene {
                        Text("Targets 1920 × 1080 at 16:9 or 1920 × 1200 at 16:10 before upscaling. Uses docked Quality at 100% with dynamic resolution off. Frame rate may drop in demanding areas.").foregroundStyle(.secondary)
                    }
                    Toggle("Preserve detail on Retina displays", isOn: $retinaDetail)
                    if automaticDisplay {
                        Picker("Rendering budget", selection: $sceneQuality) {
                            Text("Performance").tag("light")
                            Text("Balanced").tag("balanced")
                            Text("Quality").tag("quality")
                            Text("Ultra").tag("ultra")
                        }.onChange(of: sceneQuality) { _, _ in
                            TVProfile.configure(m, NSApp.keyWindow?.screen ?? NSScreen.main)
                        }
                        if !lockScene && (sceneQuality == "balanced" || sceneQuality == "quality") {
                            Toggle("100% render scale on MacBook", isOn: $fullScaleOnMacBook)
                                .onChange(of: fullScaleOnMacBook) { _, _ in
                                    TVProfile.configure(m, NSApp.keyWindow?.screen ?? NSScreen.main)
                                }
                        }
                        Text("Targets 30 FPS on TV and 40 FPS on 120 Hz ProMotion. Higher scales can reduce frame rate.").foregroundStyle(.secondary)
                    }
                    Toggle("Depth of field during gameplay", isOn: $fieldDof)
                    Toggle("Extend existing vegetation distances", isOn: $foliage)
                    Toggle("Higher resolution shadows", isOn: $shadows)
                    Toggle("Enhanced water reflections", isOn: $water)
                    Picker("Edge smoothing", selection: $edges) {
                        Text("Off").tag("off")
                        Text("Spatial").tag("spatial")
                        Text("Stabilized").tag("stable")
                        Text("Temporal AA").tag("temporal")
                    }
                    if m.values["DM_UPSCALER"] != "metalfx" {
                        Text("Choose MetalFX for scene edge smoothing.").foregroundStyle(.secondary)
                    } else if edges != "off" && (m.values["DM_FRAMEGEN"] == "1" || Double(m.values["DM_UPSCALER_SHARPNESS"] ?? "1") == 1) {
                        Text("Spatial smoothing is active before MetalFX. Temporal modes use spatial smoothing with frame generation or maximum sharpness.").foregroundStyle(.secondary)
                    } else {
                        Text("Temporal AA tracks moving edges with motion vectors and depth. It keeps the same edge filter when camera or depth data is missing. Choose Spatial if moving edges leave trails.").foregroundStyle(.secondary)
                    }
                }
            }
        case .controls:
            DesktopControls()
        case .audio:
            Section("Game audio") {
                Picker("Requested output", selection: Binding(get: { audioMode }, set: { mode in
                    if (0...2).contains(mode) {
                        speakerMode = mode
                    } else if (0...2).contains(audioMode) {
                        speakerMode = audioMode
                    }
                    audioMode = mode
                })) {
                    ForEach(Array(audioModes.enumerated()), id: \.offset) { index, label in
                        Text(label).tag(index)
                    }
                }
                Text("Change routing in the in-game Sound menu. Effective output, personalization and head tracking are reported there after playback starts.")
                    .foregroundStyle(.secondary)
                Text("Automatic requests tracking on supported AirPods. For direct motion control, face the screen and choose Sound → Center Head Tracking during play.")
                    .foregroundStyle(.secondary)
            }
        case .diagnostics:
            Section("System status") {
                TimelineView(.periodic(from: .now, by: 3)) { _ in
                    let screen = NSApp.keyWindow?.screen ?? NSScreen.main
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Screen", value: screen?.localizedName ?? "Default")
                        LabeledContent("GPU", value: MTLCreateSystemDefaultDevice()?.name ?? "Unknown")
                        LabeledContent("MetalFX interpolation", value: TVProfile.interpolation ? "Supported" : "Unavailable")
                        LabeledContent("Audio", value: TVProfile.outputName())
                        LabeledContent("Controller", value: GCController.controllers().first?.vendorName ?? "None connected")
                        LabeledContent("iCloud", value: cloudStatus.rawValue)
                    }
                }
            }
            Section("Runtime status") {
                if cloudStatus == .unavailable {
                    Text("Playing locally. iCloud Drive must confirm access before Ascension can compare or replace progress.")
                }
                Text("Frame timing and audio counters become available during gameplay. The Performance HUD can be enabled above.")
                    .foregroundStyle(.secondary)
                Button("Reset to tested defaults") { m.reset() }.disabled(!m.changed)
            }
        case .performance:
            Section("Display profile") {
                Toggle("Automatic display profile", isOn: $automaticDisplay)
                    .onChange(of: automaticDisplay) { _, enabled in
                        if enabled { TVProfile.configure(m, NSApp.keyWindow?.screen ?? NSScreen.main) }
                    }
                if automaticDisplay {
                    LabeledContent("Target", value: (m.values["DM_FPS_TARGET"] ?? "30") + " FPS")
                    Text("TV 30 FPS • Built-in ProMotion 40 FPS. Turn off Automatic to customize frame pacing.").foregroundStyle(.secondary)
                }
            }
            Section("Frame pacing") {
                let match = ["DM_FULLSCREEN":"1", "DM_FPS_TARGET":"30", "DM_FRAMEGEN":"1",
                             "DM_UPSCALER":"metalfx", "DM_PRESENT_UPSCALE":"off", "DM_SCREEN_ASPECT":"auto",
                             "DM_UPSCALER_SHARPNESS":"0.80"].merging(TVProfile.fullScene) { _, pinned in pinned }
                if match.allSatisfy({ key, value in
                    !m.fixed.contains(key) && m.settings.contains { $0.env == key && $0.accepts(value) }
                }) {
                    Button("Match Display + Frame Generation") {
                        automaticDisplay = false
                        lockScene = true
                        for (key, value) in match { m.values[key] = value }
                    }.disabled(!TVProfile.interpolation)
                    Text("Uses full docked resolution, fullscreen, MetalFX and a 30 FPS base. Interpolation depends on GPU headroom.").foregroundStyle(.secondary)
                }
                Text("The frame-rate target is a request. Enable the Performance HUD in Diagnostics to check actual pacing.").foregroundStyle(.secondary)
            }
        }
    }

    private let audioModes = ["Automatic", "Stereo", "Prefer discrete 5.1", "Fixed binaural", "Apple SpatialMixer fixed", "AirPods head tracking"]

    private var legacyBody: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 64, height: 64).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(info("CFBundleName") ?? "Game").font(.title2.weight(.semibold))
                    Text("Version \(info("CFBundleShortVersionString") ?? "1.0")").foregroundStyle(.secondary)
                }
                Spacer()
            }
            .padding([.horizontal, .top], 20)
            Form {
                settingSections(basic: true)
                if (Bundle.main.object(forInfoDictionaryKey: "DMSaveSyncChoice") as? Bool) != false {
                    CloudSavesSection()
                }
                Section {
                    DisclosureGroup("Advanced settings", isExpanded: $advanced) {}
                }
                if advanced {
                    settingSections(basic: false)
                    Section {
                        Button("Reset to tested defaults") { m.reset() }
                            .disabled(!m.changed)
                    } footer: {
                        Text("Brings back all settings this game was tested with.")
                    }
                }
            }
            .formStyle(.grouped)
            .onScrollGeometryChange(for: CGFloat.self) {
                $0.contentSize.height + $0.contentInsets.top + $0.contentInsets.bottom - $0.containerSize.height
            } action: { _, extraHeight in
                fit(extraHeight)
            }
            HStack {
                Toggle("Show this window at launch", isOn: $show).toggleStyle(.checkbox)
                Spacer()
                if checking {
                    ProgressView().controlSize(.small)
                    Text("Checking the cloud save…").foregroundStyle(.secondary)
                    Button("Play Without It") { checking = false; SaveCheck.apply("offline"); done(true) }
                }
                Button("Quit") { done(false) }
                Button("Play") { start() }.keyboardShortcut(.defaultAction).disabled(checking)
            }
            .padding(20)
        }
        .frame(minWidth: 520, idealWidth: 560)
    }

    /// Play, once the cloud's save is compared with this Mac's: a save that changed on both sides is the player's pick, not the newer file's (SaveCheck)
    private func start() {
        check += 1; checking = true
        let mine = check
        DispatchQueue.global(qos: .userInitiated).async {
            let r = SaveCheck.report()
            DispatchQueue.main.async {
                guard checking, check == mine else { return }   // the player played without it
                checking = false
                switch SaveCheck.ask(r, cancel: "Cancel") {
                case .play(let choice): SaveCheck.apply(choice); done(true)
                case .retry: start()
                case .cancel: break   // back to the window, nothing chosen
                }
            }
        }
    }

    @ViewBuilder private func settingSections(basic: Bool) -> some View {
        ForEach(m.sections(basic: basic), id: \.self) { section in
            let rows = m.rows(in: section, basic: basic)
            if !rows.isEmpty {
                Section(section) {
                    ForEach(rows) { SettingRow(s: $0, m: m) }
                }
            }
        }
    }
}

/// Cloud saves: a folder the save is synced through (dm/host/save_sync.h), the one the iPhone app picks in its launcher's Cloud saves section. It is kept in this app's
/// preferences as cloudSaves.folder, which launcher.c puts into DM_SAVE_SYNC before the host starts; a DM_SAVE_SYNC an env file or the launch environment set wins, and is shown here.
struct CloudSavesSection: View {
    @AppStorage("cloudSaves.folder") private var folder = ""
    private let fixed: String? = {
        let env = ProcessInfo.processInfo.environment
        let keys = ((env["DM_ENV_FILE_KEYS"] ?? "") + " " + (env["DM_ENV_LAUNCH_KEYS"] ?? "")).split(separator: " ")
        return keys.contains("DM_SAVE_SYNC") || env["DM_SAVE_SYNC"] != nil ? env["DM_SAVE_SYNC"] : nil
    }()

    var body: some View {
        Section {
            LabeledContent("Cloud saves") {
                Text(fixed.map { "\(Self.shown($0)) (env.txt)" } ?? (folder.isEmpty ? "Off" : Self.shown(folder)))
                    .foregroundStyle(.secondary).lineLimit(1).truncationMode(.head)
            }
            if fixed == nil {
                HStack {
                    Button(folder.isEmpty ? "Choose a folder…" : "Choose a different folder…", action: choose)
                    if !folder.isEmpty { Button("Turn off") { folder = "" } }
                }
            }
        } footer: {
            Text("Choose the iCloud Drive folder the iPhone app uses for this game. The save comes in when the game starts and goes out after each save; a save that is replaced is kept in the save's -backups folder.")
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

    /// A path under iCloud Drive as the Finder and the Files app name it: iCloud Drive › Documents › dev › Zelda; any other path as it is
    static func shown(_ path: String) -> String {
        guard path == drive || path.hasPrefix(drive + "/") else { return path }
        return (["iCloud Drive"] + path.dropFirst(drive.count).split(separator: "/").map(String.init)).joined(separator: " › ")
    }
}

private final class Launcher: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let model: LauncherModel
    var window: NSWindow?
    var playScreen: NSScreen?
    var play = false

    init(_ model: LauncherModel) { self.model = model }

    func applicationDidFinishLaunching(_ n: Notification) {
        let name = info("CFBundleName") ?? "Game"
        let menu = NSMenu(), item = NSMenuItem(), app = NSMenu()
        app.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        app.addItem(withTitle: "Quit \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.submenu = app; menu.addItem(item); NSApp.mainMenu = menu
        let ascension = Bundle.main.bundleIdentifier?.hasPrefix("org.nxnative.oot.ascension.") == true
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: ascension ? 810 : 560, height: ascension ? 610 : 660), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        w.title = name; w.isReleasedWhenClosed = false; w.delegate = self
        w.contentMinSize = ascension ? NSSize(width: 680, height: 460) : NSSize(width: 520, height: 0)
        window = w
        if ascension {
            w.appearance = launcherAppearance(UserDefaults.standard.string(forKey: "window.appearance") ?? "system")
            w.center()
        }
        else if let screen = w.screen ?? NSScreen.main {
            w.setFrameTopLeftPoint(NSPoint(x: screen.visibleFrame.midX - w.frame.width / 2, y: screen.visibleFrame.maxY))
        }
        let host = NSHostingView(rootView: LauncherView(m: model, done: { [weak self] in self?.finish($0) }, fit: { [weak self] in self?.fit($0) }))
        host.sizingOptions = []   // the Form's measured scroll content owns the height, including after collapse
        w.contentView = host
        host.layoutSubtreeIfNeeded()
        // no activation and no ordering in front of another app's windows: LaunchServices activates an app opened from Finder or the Dock (applicationDidBecomeActive), open -g does not
        if NSApp.isActive { w.makeKeyAndOrderFront(nil) } else { w.orderBack(nil) }
    }
    func applicationDidBecomeActive(_ n: Notification) { window?.makeKeyAndOrderFront(nil) }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {   // ⌘Q, or a logout or restart: the app ends without the game (exit 0, as Quit)
        fputs("launcher: quit without starting the game\n", stderr)
        return .terminateNow   // not terminateCancel, which a logout or restart takes as a refusal and stops
    }
    func windowWillClose(_ n: Notification) { finish(false) }

    func fit(_ extraHeight: CGFloat) {
        guard let w = window, let screen = w.screen else { return }
        let frame = LauncherWindowLayout.fitted(w.frame, extraHeight: extraHeight, visible: screen.visibleFrame)
        if abs(frame.height - w.frame.height) > 0.5 { w.setFrame(frame, display: true) }
    }

    func finish(_ play: Bool) {
        guard let w = window else { return }
        playScreen = w.screen
        window = nil; self.play = play
        // The main thread blocks in launcher.c's waitpid once run() returns, so the window must leave the screen now: no fade-out (it runs on later run-loop passes),
        // and dmMacLauncher flushes the order-out (AppKit commits it at the end of a pass). Without both, the window stayed on screen, not responding, until the game ended
        w.animationBehavior = .none
        w.delegate = nil; w.orderOut(nil)
        NSApp.stop(nil)
        NSApp.postEvent(NSEvent.otherEvent(with: .applicationDefined, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: 0, context: nil, subtype: 0, data1: 0, data2: 0)!, atStart: true)   // run returns at the next event
    }
}

enum LauncherWindowLayout {
    static func fitted(_ frame: NSRect, extraHeight: CGFloat, visible: NSRect) -> NSRect {
        let top = min(frame.maxY, visible.maxY)
        let height = min(frame.height + extraHeight, top - visible.minY)
        return NSRect(x: frame.minX, y: top - height, width: frame.width, height: height)
    }
}

// 1: Play (the window's settings are in the environment), 0: the player quit, 2: no window (no launcher.json, or "Show this window at launch" off): launcher.c applies the saved choices
@_cdecl("dm_ascension_migrate_preferences")
func migrateAscensionPreferences() {
    guard let domain = Bundle.main.bundleIdentifier,
          domain.hasPrefix("org.nxnative.oot.ascension.framegen") else { return }
    let defaults = UserDefaults.standard
    let marker = "ascension.preferencesMigrated.v1"
    guard !defaults.bool(forKey: marker) else { return }
    let allowed = Set(["window.appearance", "window.advanced", "window.show",
                       "DMSpatialAudioRouteV2", "DMSpeakerOutputPreference",
                       "DMShowFPS", "DMShowFPSOverlay"])
    guard let url = Bundle.main.resourceURL?.appendingPathComponent("dm/launcher.json"),
          let data = try? Data(contentsOf: url),
          let file = try? JSONDecoder().decode(SettingsFile.self, from: data) else { return }
    let settings = Dictionary(uniqueKeysWithValues: file.settings.map { ("launcher." + $0.env, $0) })
    // A fresh consolidation candidate inherits the latest playable choices;
    // only its own domain is written, and already-saved choices always win.
    let priorDomains = domain == "org.nxnative.oot.ascension.framegen.aspect20261114"
        ? ["org.nxnative.oot.ascension.framegen.final20261114", "org.nxnative.oot.ascension.framegen.finalcandidate",
           "org.nxnative.oot.ascension.framegen.consolidation", "org.nxnative.oot.ascension.framegen.gpustartup",
           "org.nxnative.oot.ascension.framegen.ultra", "org.nxnative.oot.ascension.release", "org.nxnative.oot.ascension.final"]
        : domain == "org.nxnative.oot.ascension.framegen.final20261114"
        ? ["org.nxnative.oot.ascension.framegen.finalcandidate", "org.nxnative.oot.ascension.framegen.consolidation",
           "org.nxnative.oot.ascension.framegen.gpustartup", "org.nxnative.oot.ascension.framegen.ultra",
           "org.nxnative.oot.ascension.release", "org.nxnative.oot.ascension.final"]
        : domain == "org.nxnative.oot.ascension.framegen.finalcandidate"
        ? ["org.nxnative.oot.ascension.framegen.consolidation", "org.nxnative.oot.ascension.framegen.gpustartup",
           "org.nxnative.oot.ascension.framegen.ultra", "org.nxnative.oot.ascension.release", "org.nxnative.oot.ascension.final"]
        : domain == "org.nxnative.oot.ascension.framegen.consolidation"
        ? ["org.nxnative.oot.ascension.framegen.gpustartup", "org.nxnative.oot.ascension.framegen.ultra",
           "org.nxnative.oot.ascension.release", "org.nxnative.oot.ascension.final"]
        : ["org.nxnative.oot.ascension.release", "org.nxnative.oot.ascension.final"]
    for oldDomain in priorDomains {
        for (key, value) in defaults.persistentDomain(forName: oldDomain) ?? [:] {
            guard defaults.object(forKey: key) == nil else { continue }
            if let setting = settings[key], let value = value as? String, setting.accepts(value) {
                defaults.set(value, forKey: key)
            } else if allowed.contains(key) {
                defaults.set(value, forKey: key)
            }
        }
    }
    defaults.set(true, forKey: marker)
}

@_cdecl("dm_mac_launcher")
public func dmMacLauncher() -> Int32 {
    guard let url = Bundle.main.resourceURL?.appendingPathComponent("dm/launcher.json"), let data = try? Data(contentsOf: url) else { return 2 }
    guard let file = try? JSONDecoder().decode(SettingsFile.self, from: data), !file.settings.isEmpty else { fputs("[RED] launcher: dm/launcher.json cannot be read; starting the game\n", stderr); return 2 }
    if (UserDefaults.standard.object(forKey: "window.show") as? Bool) == false && !NSEvent.modifierFlags.contains(.option) {
        fputs("launcher: settings window off (hold Option at launch to show it)\n", stderr)
        return SaveCheck.withoutWindow() ? 2 : 0
    }
    let model = LauncherModel(file.settings)
    TVProfile.configure(model, NSScreen.main)
    let app = NSApplication.shared, launcher = Launcher(model)
    app.setActivationPolicy(.regular)
    app.delegate = launcher
    fputs("launcher: \(file.settings.count) settings shown\n", stderr)
    app.run()
    CATransaction.flush()   // finish's order-out
    app.setActivationPolicy(.prohibited)   // the host is the game's app from here on
    guard launcher.play else { fputs("launcher: quit without starting the game\n", stderr); return 0 }
    TVProfile.configure(model, launcher.playScreen ?? NSScreen.main)
    TVProfile.applyFilters()
    model.apply()
    return 1
}

@_cdecl("dm_ascension_display_defaults")
public func dmAscensionDisplayDefaults() {
    TVProfile.applyFilters()
    guard TVProfile.automatic || TVProfile.lockScene else { return }
    var fixed = Set<String>()
    for key in ["DM_ENV_LAUNCH_KEYS", "DM_ENV_FILE_KEYS"] {
        if let raw = getenv(key) {
            for name in String(cString: raw).split(separator: " ") { fixed.insert(String(name)) }
        }
    }
    for (key, value) in TVProfile.plan(NSScreen.main) where !fixed.contains(key) {
        setenv(key, value, 1)
    }
}
