import Foundation

/// Schema 1 representation of `Contents/Resources/dm/launcher.json`.
/// Follows `docs/launcher.schema.json` and `docs/frontends.md` ("The settings list").
public struct LauncherSettingsFile: Decodable, Sendable, Equatable {
    public let schema: Int?
    public let game: String
    public let settings: [LauncherSetting]

    public var effectiveSchema: Int { schema ?? 1 }

    public init(schema: Int? = 1, game: String, settings: [LauncherSetting]) {
        self.schema = schema
        self.game = game
        self.settings = settings
    }

    public static func load(from url: URL) throws -> LauncherSettingsFile {
        let data = try Data(contentsOf: url)
        return try JSONDecoder().decode(LauncherSettingsFile.self, from: data)
    }
}

public struct LauncherSetting: Decodable, Identifiable, Sendable, Equatable {
    public struct BaseSize: Decodable, Sendable, Equatable {
        public let docked: [Int]
        public let handheld: [Int]

        public init(docked: [Int], handheld: [Int]) {
            self.docked = docked
            self.handheld = handheld
        }
    }

    public let env: String
    public let kind: String
    public let label: String
    public let note: String
    public let defaultValue: String
    public let section: String?
    public let needs: String?
    public let level: String?
    public let base: BaseSize?
    public let options: [[String]]?
    public let min: Double?
    public let max: Double?
    public let step: Double?
    public let on: String?
    public let off: String?

    public var id: String { env }
    public var sectionTitle: String { section ?? "Game" }
    public var isBasic: Bool { level == "basic" }
    public var onValue: String { on ?? "1" }
    public var offValue: String { off ?? "0" }

    public var choiceOptions: [(value: String, label: String)] {
        (options ?? []).compactMap { pair in
            guard pair.count >= 2 else { return nil }
            return (pair[0], pair[1])
        }
    }

    public var rangeSpec: (bounds: ClosedRange<Double>, step: Double)? {
        guard kind == "range",
              let lo = min, let hi = max,
              lo.isFinite, hi.isFinite, lo <= hi else { return nil }
        let st = step ?? 0.05
        guard st.isFinite, st > 0 else { return nil }
        return (lo...hi, st)
    }

    public func isDefault(_ value: String) -> Bool {
        if kind == "range" {
            guard let lhs = Double(value), let rhs = Double(defaultValue) else { return value == defaultValue }
            return abs(lhs - rhs) < 1e-6
        }
        return value == defaultValue
    }

    public func validRangeValue(_ value: String) -> Double? {
        guard let spec = rangeSpec,
              !value.contains(where: { $0 == "x" || $0 == "X" }),
              let number = Double(value),
              number.isFinite,
              spec.bounds.contains(number) else { return nil }
        return number
    }

    public func accepts(_ value: String) -> Bool {
        switch kind {
        case "choice":
            return choiceOptions.contains { $0.value == value }
        case "range":
            return validRangeValue(value) != nil
        case "toggle":
            return value == onValue || value == offValue
        default:
            return true
        }
    }

    /// Evaluates the optional `needs` dependency (`<VAR>=<value>`).
    /// A row naming a variable not present in the game's settings stays visible.
    public func isVisible(given values: [String: String]) -> Bool {
        guard let needs, let eq = needs.firstIndex(of: "=") else { return true }
        let depKey = String(needs[..<eq])
        let expected = String(needs[needs.index(after: eq)...])
        guard let current = values[depKey] else { return true }
        return current == expected
    }

    /// Formats a range value as percentage and, when `base` is available, pixel resolution.
    public func formattedRangeLabel(for value: Double, handheld: Bool) -> String {
        guard value.isFinite, let pct = Int(exactly: (value * 100).rounded()) else {
            return String(format: "%.2f", value)
        }
        let percentText = "\(pct)%"
        guard let base else { return percentText }
        let dims = handheld ? base.handheld : base.docked
        guard dims.count == 2 else { return percentText }
        let w = Int((Double(dims[0]) * value).rounded())
        let h = Int((Double(dims[1]) * value).rounded())
        return "\(w) × \(h) (\(percentText))"
    }

    public enum CodingKeys: String, CodingKey {
        case env, kind, label, note
        case defaultValue = "default"
        case section, needs, level, base, options, min, max, step, on, off
    }
}

public extension Array where Element == LauncherSetting {
    /// Preserves section ordering by first appearance, per `docs/frontends.md`.
    func orderedSections(basicOnly: Bool? = nil) -> [String] {
        let filtered: [LauncherSetting]
        if let basicOnly {
            filtered = self.filter { $0.isBasic == basicOnly }
        } else {
            filtered = self
        }
        return filtered.reduce(into: []) { acc, item in
            if !acc.contains(item.sectionTitle) {
                acc.append(item.sectionTitle)
            }
        }
    }
}
