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
