// Launcher settings, validation and persistence. Shared by the iOS UI, the Mac app's settings window (dm/mac/Launcher.swift) and the native storage regression test.
import Foundation
import Combine

struct Setting: Decodable, Identifiable {
    let env, kind, label, note, def: String
    let section: String?   // heading on the settings screen; absent in older bundles
    let needs: String?     // "<VAR>=<value>": a sub-setting, drawn only while that setting has that value
    let level: String?     // "basic": shown first (the Mac window's Basic settings); any other or none: Advanced settings. The iPhone keeps one list
    let base: Base?        // render scale: the 3D views' size at 1.0, docked and handheld, for the size in pixels (the Mac window)
    struct Base: Decodable { let docked, handheld: [Int] }
    let options: [[String]]?   // choice: [value, label]
    let keep: Bool?            // choice: every option is listed on every screen (launcher.json; BioShock Infinite's Frame rate row)
    let envSet: [String: [String: String]]?   // choice: the variables a choice sets, when one value sets more than one (the Frame rate row's Uncapped)
    let min, max, step: Double?   // range
    let on, off: String?   // toggle: the values the variable takes (1 / 0 when not given)
    var id: String { env }
    var sectionTitle: String { section ?? "Game" }
    var basic: Bool { level == "basic" }
    var onValue: String { on ?? "1" }
    var offValue: String { off ?? "0" }
    func isDefault(_ v: String) -> Bool {   // a range compares as numbers (a slider writes 1.00 for 1.0)
        kind == "range" ? abs((Double(v) ?? .nan) - (Double(def) ?? .nan)) < 1e-6 : v == def
    }
    var rangeSpec: (bounds: ClosedRange<Double>, step: Double)? {
        guard kind == "range",
              let lo = min, let hi = max, lo.isFinite, hi.isFinite, lo <= hi else { return nil }
        let st = step ?? 0.05
        guard st.isFinite, st > 0 else { return nil }
        return (lo...hi, st)
    }
    func validRangeValue(_ v: String) -> Double? {
        guard let spec = rangeSpec, !v.contains(where: { $0 == "x" || $0 == "X" }),
              let n = Double(v), n.isFinite, spec.bounds.contains(n) else { return nil }
        return n
    }
    func accepts(_ v: String) -> Bool {   // a saved choice the game still offers
        switch kind {
        case "choice": return options?.contains { $0[0] == v } ?? false
        case "range": return validRangeValue(v) != nil
        case "toggle": return v == onValue || v == offValue
        default: return true
        }
    }
    enum CodingKeys: String, CodingKey { case env, kind, label, note, def = "default", section, needs, level, base, options, keep, envSet = "env_set", min, max, step, on, off }
}
struct SettingsFile: Decodable { let settings: [Setting] }

// The Frame rate row offers 40 and 120 only where the screen shows 120 Hz: on an iPhone or iPad the host's reading of the game's screen (front_ios.m front_screen_max_fps:
// 60 on a screen below 120 Hz and in Low Power Mode, where the host holds 30 or 60 anyway, hle_nvn.c fps40_refused / high_cap_tick). The value in use stays listed, so a
// choice made on another screen is not dropped. The Mac app's window keeps every option: its display can change under the window.
// A row with keep (launcher.json, from settings.py FPS_KEEP_ALL) lists every option on every screen: BioShock Infinite's 120 row must be
// reachable on a 60 Hz iPhone too, and no other game's list carries keep.
func offeredOptions(_ s: Setting, current: String?) -> [[String]] {
    let options = s.options ?? []
    #if canImport(UIKit)
    if s.keep == true { return options }
    guard s.env == "DM_FPS_TARGET", front_screen_max_fps() < 120 else { return options }
    return options.filter { ($0[0] != "120" && $0[0] != "40") || $0[0] == current }
    #else
    return options
    #endif
}

final class LauncherModel: ObservableObject {
    let settings: [Setting]
    let fixed: Set<String>      // set by an env file or by the launch environment: shown, not changed
    let fromLaunch: Set<String>   // of those, the ones the launch environment set (a front end's launch overrides, Xcode; DM_ENV_LAUNCH_KEYS from launcher.c or main.m)
    let ignoreSaved: Bool   // DM_SAVED_CHOICES=0: start from the defaults, and leave the saved choices as they are
    @Published var values: [String: String] = [:]
    @Published private(set) var menuPositionChanged = false

    private static let menuPositionKey = "DmMenuPosition"
    private let defaults: UserDefaults
    private var clearMenuPositionOnApply = false

    init(_ settings: [Setting], defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.settings = settings
        let env = ProcessInfo.processInfo.environment
        fromLaunch = Set((env["DM_ENV_LAUNCH_KEYS"] ?? "").split(separator: " ").map(String.init))
        fixed = fromLaunch.union((env["DM_ENV_FILE_KEYS"] ?? "").split(separator: " ").map(String.init))
        ignoreSaved = env["DM_SAVED_CHOICES"] == "0"
        menuPositionChanged = !ignoreSaved && settings.contains { $0.env == "DM_MENU_BUTTON" } && defaults.object(forKey: Self.menuPositionKey) != nil
        if ignoreSaved { fputs("launcher: saved choices ignored (DM_SAVED_CHOICES=0)\n", stderr) }
        for s in settings {
            if fixed.contains(s.env), let v = env[s.env] {
                values[s.env] = v
                if !ignoreSaved, let saved = defaults.object(forKey: "launcher." + s.env) as? String {
                    fputs("launcher: saved choice \(s.env)=\(saved) not used: \(s.env)=\(v) is set (\(fromLaunch.contains(s.env) ? "launch environment" : "env file"))\n", stderr)
                }
                continue
            }
            if !ignoreSaved, let raw = defaults.object(forKey: "launcher." + s.env) {
                if let saved = raw as? String {   // a string: not string(forKey:), which turns a number into one
                    if s.accepts(saved) {
                        values[s.env] = saved
                    } else {
                        fputs("launcher: saved choice \(s.env)=\(saved) ignored: this build does not offer it\n", stderr)
                        values[s.env] = s.def
                    }
                } else {
                    fputs("launcher: saved choice for \(s.env) ignored: not a string\n", stderr)
                    values[s.env] = s.def
                }
            } else {
                values[s.env] = s.def
            }
        }
    }

    var sections: [String] {
        settings.reduce(into: []) { if !$0.contains($1.sectionTitle) { $0.append($1.sectionTitle) } }
    }
    // A row with "needs" is a sub-setting of the row it names: drawn only while that setting has that value, so a
    // setting that cannot do anything is not offered (an upscaler's detail with the upscaler off, rumble strength
    // with rumble off). A row naming a setting this game does not have stays drawn, as it has nothing to hide behind
    func visible(_ s: Setting) -> Bool {
        guard let n = s.needs, let eq = n.firstIndex(of: "=") else { return true }
        let key = String(n[n.startIndex..<eq]), want = String(n[n.index(after: eq)...])
        guard let v = values[key] else { return true }
        return v == want
    }
    func rows(in section: String) -> [Setting] { settings.filter { $0.sectionTitle == section && visible($0) } }
    // The Mac window: Basic settings first, then Advanced settings, each in the list's sections and order
    func sections(basic: Bool) -> [String] {
        settings.filter { $0.basic == basic }.reduce(into: []) { if !$0.contains($1.sectionTitle) { $0.append($1.sectionTitle) } }
    }
    func rows(in section: String, basic: Bool) -> [Setting] { rows(in: section).filter { $0.basic == basic } }
    enum RangeDisplay: Equatable {
        case slider(value: Double, bounds: ClosedRange<Double>, step: Double, label: String)
        case raw(String)
    }

    var handheld: Bool { (values["DM_OPMODE"] ?? "1") == "0" }   // the chosen console mode

    private static func formattedRangeLabel(_ s: Setting, _ v: Double, handheld: Bool) -> String? {
        guard v.isFinite, let pct = Int(exactly: (v * 100).rounded()) else { return nil }
        let p = "\(pct) %"
        guard let b = s.base else { return p }
        let size = handheld ? b.handheld : b.docked
        guard size.count == 2 else { return p }
        guard let w = Int(exactly: (Double(size[0]) * v).rounded()),
              let h = Int(exactly: (Double(size[1]) * v).rounded()) else { return nil }
        return "\(w) × \(h) (\(p))"
    }

    // A range's label: its percentage, with the size in pixels for the chosen console mode when the list has the base size (the render scale)
    static func rangeLabel(_ s: Setting, _ v: Double, handheld: Bool) -> String {
        formattedRangeLabel(s, v, handheld: handheld) ?? String(v)
    }
    func rangeLabel(_ s: Setting, _ v: Double) -> String {
        Self.rangeLabel(s, v, handheld: handheld)
    }

    // Safe display state for a range row: only finite in-range values with valid bounds construct a Slider and formatted label;
    // out-of-range, nonfinite or unparseable locked overrides render verbatim without a Slider.
    static func rangeDisplay(_ s: Setting, raw: String, handheld: Bool) -> RangeDisplay {
        guard let spec = s.rangeSpec,
              let n = s.validRangeValue(raw),
              let label = formattedRangeLabel(s, n, handheld: handheld) else { return .raw(raw) }
        return .slider(value: n, bounds: spec.bounds, step: spec.step, label: label)
    }
    func rangeDisplay(_ s: Setting) -> RangeDisplay {
        Self.rangeDisplay(s, raw: values[s.env] ?? s.def, handheld: handheld)
    }
    var changed: Bool {
        settings.contains { !fixed.contains($0.env) && !$0.isDefault(values[$0.env] ?? $0.def) } || menuPositionChanged
    }

    // Reset every launcher choice to the game's defaults on the screen; values fixed by an env file or at launch stay. The saved choices are forgotten when Play applies
    // the defaults (apply() keeps no default), so Quit after Reset keeps them, and a choice a launch override hides is kept
    func reset() {
        for s in settings where !fixed.contains(s.env) { values[s.env] = s.def }
        if menuPositionChanged { menuPositionChanged = false; clearMenuPositionOnApply = true }
        fputs("launcher: settings reset to the game's defaults\n", stderr)
    }

    // A choice that sets more than one variable (launcher.json's env_set: the Frame rate row's Uncapped is the present pacer's off triple): applies
    // the choice's whole set, and unsets the row's other variables first so a changed choice does not leave the last one's pacing behind.
    // False: the choice sets its row's env alone (the caller does that), with the row's other variables cleared.
    @discardableResult private func applyChoiceEnv(_ s: Setting, _ v: String) -> Bool {
        guard let sets = s.envSet else { return false }
        let chosen = sets[v] ?? [:]   // a value with no entry: its row's env alone, and the row's other variables cleared
        for key in Set(sets.values.flatMap { $0.keys }).subtracting(chosen.keys) where !fixed.contains(key) { unsetenv(key) }
        for (key, value) in chosen where !fixed.contains(key) { setenv(key, value, 1) }
        return !chosen.isEmpty
    }

    // Before the game starts: every setting not fixed by the launch environment or an env file goes into the environment (DM_LANG replaces the packed language main.m set as a default).
    // With persist=true (Play), only a choice that differs from the game's default is stored so a setting the player left at its default follows a later build's tested defaults.
    // With persist=false (no window: DM_LAUNCHER=0, --no-launcher, or "Show this window at launch" off), the same resolved values (saved choices, else launcher.json defaults) go into the
    // environment without writing UserDefaults.
    func apply(persist: Bool = true) {
        if persist && !ignoreSaved && clearMenuPositionOnApply {
            defaults.removeObject(forKey: Self.menuPositionKey)
            clearMenuPositionOnApply = false
        }
        for s in settings {
            let v = values[s.env] ?? s.def
            if fixed.contains(s.env) { fputs("launcher: \(s.env) kept at \(v) (\(fromLaunch.contains(s.env) ? "launch environment" : "env file"))\n", stderr); continue }
            if persist { store(s, v) }
            if applyChoiceEnv(s, v) {
                let set = (s.envSet?[v] ?? [:]).sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
                fputs("launcher: \(s.env)=\(v) sets \(set)\(persist ? "" : " (saved choice)")\n", stderr)
            } else {
                setenv(s.env, v, 1)
                let tag = s.isDefault(v) ? "" : (persist ? " (changed)" : " (saved choice)")
                fputs("launcher: \(s.env)=\(v)\(tag)\n", stderr)
            }
        }
    }
    private func store(_ s: Setting, _ v: String) {
        if !ignoreSaved { if s.isDefault(v) { defaults.removeObject(forKey: "launcher." + s.env) } else { defaults.set(v, forKey: "launcher." + s.env) } }
    }

    // A choice made while the game runs (the iOS in-game menu, GameMenu.swift): saved as Play saves it, so the settings screen shows it at the next start, and put in the environment.
    // A value an env file or the launch fixed stays
    func choose(_ s: Setting, _ v: String) {
        guard !fixed.contains(s.env), s.accepts(v) else { return }
        values[s.env] = v; store(s, v)
        if !applyChoiceEnv(s, v) { setenv(s.env, v, 1) }
        fputs("launcher: \(s.env)=\(v) (in-game menu)\n", stderr)
    }
}
