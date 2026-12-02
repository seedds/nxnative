// One launcher setting as a row (a menu, a slider with its percentage, a toggle), shared by the iOS launcher (Launcher.swift) and the Mac app's settings window (dm/mac/Launcher.swift).
// A row whose setting is fixed by an env file or by the launch environment is shown but disabled.
import SwiftUI

extension LauncherModel {
    func binding(_ s: Setting) -> Binding<String> { Binding(get: { self.values[s.env] ?? s.def }, set: { self.values[s.env] = $0 }) }
}

struct SettingRow: View {
    let s: Setting
    @ObservedObject var m: LauncherModel

    private var locked: Bool { m.fixed.contains(s.env) }
    private var note: String {
        guard locked else { return s.note }
        return (s.note.isEmpty ? "" : s.note + " · ") + (m.fromLaunch.contains(s.env) ? "Set at launch" : "Set by an env file")
    }

    private var settingLabel: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(s.label)
            if !note.isEmpty { Text(note).font(.footnote).foregroundStyle(.secondary) }
        }
    }

    var body: some View {
        Group {
            switch s.kind {
            case "choice":
                Picker(selection: m.binding(s)) {
                    ForEach(offeredOptions(s, current: m.values[s.env]), id: \.[0]) { Text($0[1]).tag($0[0]) }
                } label: {
                    settingLabel
                }
                .pickerStyle(.menu)
            case "range":
                switch m.rangeDisplay(s) {
                case .slider(let value, let bounds, let step, let label):
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            settingLabel
                            Spacer()
                            Text(label).monospacedDigit().foregroundStyle(.secondary)
                        }
                        Slider(value: Binding(get: { s.validRangeValue(m.values[s.env] ?? s.def) ?? value },
                                              set: { m.values[s.env] = String(format: "%.2f", $0) }),
                               in: bounds, step: step)
                            .accessibilityLabel(s.label)
                            .accessibilityValue(label)
                    }
                case .raw(let text):
                    HStack {
                        settingLabel
                        Spacer()
                        Text(text).monospacedDigit().foregroundStyle(.secondary)
                    }
                }
            default:
                Toggle(isOn: Binding(get: { (m.values[s.env] ?? s.def) == s.onValue }, set: { m.values[s.env] = $0 ? s.onValue : s.offValue })) {
                    settingLabel
                }
            }
        }
        .disabled(locked)
    }
}

@_silgen_name("dm_lan_discovery_start")
private func dm_lan_discovery_start()
@_silgen_name("dm_lan_request_access")
private func dm_lan_request_access()
@_silgen_name("dm_lan_discovery_stop")
private func dm_lan_discovery_stop()
@_silgen_name("dm_lan_apply_saved_peers")
private func dm_lan_apply_saved_peers()

// LAN play is off until DM_NETWORK=lan. Turning it on starts discovery, which is what asks for local network access.
// The system alert can reject that first attempt. Discovery keeps waiting, and the player's choice stays lan.
enum LanPlay {
    /// Saved peers, then discovery. The Mac launcher only asks for permission. The game process is the one that advertises, so the two do not look like two consoles.
    static func enable() {
        dm_lan_apply_saved_peers()
        #if os(macOS)
        dm_lan_request_access()
        #else
        dm_lan_discovery_start()
        #endif
    }


    static func follow(_ model: LauncherModel) {
        let on = model.values["DM_NETWORK"] == "lan"
        if on {
            if !model.fixed.contains("DM_NETWORK") { setenv("DM_NETWORK", "lan", 1) }
            enable()
        } else {
            if !model.fixed.contains("DM_NETWORK") { setenv("DM_NETWORK", "off", 1) }
            dm_lan_discovery_stop()
        }
    }


    /// Play does not wait on the system prompt. The player's choice stays lan while access is still unavailable.
    static func finish() {
        guard let v = getenv("DM_NETWORK"), String(cString: v) == "lan" else { return }
        enable()
    }
}

struct LanPeersField: View {
    @ObservedObject var m: LauncherModel
    @AppStorage("launcher.DM_LAN_PEERS") private var saved = ""
    @State private var text = ""

    private var locked: Bool { m.fixed.contains("DM_LAN_PEERS") }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Players on this network")
            Text("Addresses of the other players, separated by commas, when they do not appear on their own. Each must be on this Wi-Fi or Ethernet.")
                .font(.footnote).foregroundStyle(.secondary)
            TextField("192.168.0.101, 192.168.0.102", text: $text)
                .disabled(locked)
                .onChange(of: text) { _, new in
                    guard !locked else { return }   // a launch override or an env file stays
                    if !m.ignoreSaved { saved = new }   // DM_SAVED_CHOICES=0 applies to this launch and leaves the stored choice
                    if new.isEmpty { unsetenv("DM_LAN_PEERS") } else { setenv("DM_LAN_PEERS", new, 1) }
                    dm_lan_apply_saved_peers()
                }
        }
        .onAppear {
            if locked, let v = getenv("DM_LAN_PEERS") { text = String(cString: v) }
            else if m.ignoreSaved { if let v = getenv("DM_LAN_PEERS") { text = String(cString: v) } }
            else { text = saved }
        }
    }
}
