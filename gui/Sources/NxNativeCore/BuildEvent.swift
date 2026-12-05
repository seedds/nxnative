import Foundation

/// Events emitted on stdout by `scripts/build_ipa_from_nsp.py --progress json`.
/// See `docs/frontends.md` ("Building: the NSP script").
public enum BuildEvent: Sendable, Equatable {
    case stage(StageInfo)
    case step(StepInfo)
    case progress(ProgressInfo)
    case stageEnd(StageEndInfo)
    case shadersStale(ShadersStaleInfo)
    case game(GameInfo)
    case say(SayInfo)
    case unknown(event: String, raw: String)

    public struct StageInfo: Sendable, Equatable {
        public let timestamp: Double
        public let k: Int
        public let n: Int
        public let name: String
        public let step: String
    }

    public struct StepInfo: Sendable, Equatable {
        public let timestamp: Double
        public let k: Int
        public let name: String
        public let step: String
    }

    public struct ProgressInfo: Sendable, Equatable {
        public let timestamp: Double
        public let k: Int
        public let name: String
        public let step: String
        public let done: Double
        public let total: Double
        public let unit: String
        public let estimated: Bool
        public let note: String
        public let fraction: Double?
        public let etaSeconds: Double?
        public let elapsedSeconds: Double
    }

    public struct StageEndInfo: Sendable, Equatable {
        public let timestamp: Double
        public let k: Int
        public let name: String
        public let ok: Bool
        public let warn: Bool
        public let summary: String
        public let elapsedSeconds: Double
    }

    public struct ShadersStaleInfo: Sendable, Equatable {
        public let timestamp: Double
        public let reason: String
        public let oldValue: String
        public let newValue: String
        public let count: Int
    }

    public struct GameInfo: Sendable, Equatable {
        public let timestamp: Double
        public let titleID: String
        public let name: String
        public let version: String
        public let bundleID: String
        public let outPath: String?
        public let iconPath: String?
        /// The game's build folder (`build`), which may be deleted for space: the next build makes it again.
        public let buildPath: String?
    }

    public struct SayInfo: Sendable, Equatable {
        public let timestamp: Double
        public let message: String

        public var isError: Bool {
            message.hasPrefix("[RED] ")
        }
    }

    /// Parses one NDJSON line from `--progress json`. Returns `nil` for blank or non-JSON lines.
    public static func parse(line: String) -> BuildEvent? {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.hasPrefix("{") else { return nil }
        guard let data = trimmed.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let ev = obj["ev"] as? String else {
            return nil
        }
        let ts = doubleValue(obj["t"]) ?? 0

        switch ev {
        case "stage":
            return .stage(StageInfo(
                timestamp: ts,
                k: intValue(obj["k"]) ?? 0,
                n: intValue(obj["n"]) ?? 0,
                name: obj["name"] as? String ?? "",
                step: obj["step"] as? String ?? ""
            ))
        case "step":
            return .step(StepInfo(
                timestamp: ts,
                k: intValue(obj["k"]) ?? 0,
                name: obj["name"] as? String ?? "",
                step: obj["step"] as? String ?? ""
            ))
        case "progress":
            return .progress(ProgressInfo(
                timestamp: ts,
                k: intValue(obj["k"]) ?? 0,
                name: obj["name"] as? String ?? "",
                step: obj["step"] as? String ?? "",
                done: doubleValue(obj["done"]) ?? 0,
                total: doubleValue(obj["total"]) ?? 0,
                unit: obj["unit"] as? String ?? "",
                estimated: boolValue(obj["est"]) ?? false,
                note: obj["note"] as? String ?? "",
                fraction: doubleValue(obj["frac"]),
                etaSeconds: doubleValue(obj["eta"]),
                elapsedSeconds: doubleValue(obj["elapsed"]) ?? 0
            ))
        case "stage_end":
            return .stageEnd(StageEndInfo(
                timestamp: ts,
                k: intValue(obj["k"]) ?? 0,
                name: obj["name"] as? String ?? "",
                ok: boolValue(obj["ok"]) ?? false,
                warn: boolValue(obj["warn"]) ?? false,
                summary: obj["summary"] as? String ?? "",
                elapsedSeconds: doubleValue(obj["elapsed"]) ?? 0
            ))
        case "shaders_stale":
            return .shadersStale(ShadersStaleInfo(
                timestamp: ts,
                reason: obj["reason"] as? String ?? "",
                oldValue: stringified(obj["old"]),
                newValue: stringified(obj["new"]),
                count: intValue(obj["count"]) ?? 0
            ))
        case "game":
            return .game(GameInfo(
                timestamp: ts,
                titleID: (obj["title_id"] as? String ?? "").uppercased(),
                name: obj["name"] as? String ?? "",
                version: obj["version"] as? String ?? "",
                bundleID: obj["bundle_id"] as? String ?? "",
                outPath: obj["out"] as? String,
                iconPath: obj["icon"] as? String,
                buildPath: obj["build"] as? String
            ))
        case "say":
            return .say(SayInfo(
                timestamp: ts,
                message: obj["msg"] as? String ?? ""
            ))
        default:
            return .unknown(event: ev, raw: trimmed)
        }
    }

    private static func intValue(_ any: Any?) -> Int? {
        if let i = any as? Int { return i }
        if let n = any as? NSNumber { return n.intValue }
        return nil
    }

    private static func doubleValue(_ any: Any?) -> Double? {
        if any == nil || any is NSNull { return nil }
        if let d = any as? Double { return d }
        if let n = any as? NSNumber { return n.doubleValue }
        return nil
    }

    private static func boolValue(_ any: Any?) -> Bool? {
        if let b = any as? Bool { return b }
        if let n = any as? NSNumber { return n.boolValue }
        return nil
    }

    private static func stringified(_ any: Any?) -> String {
        if let s = any as? String { return s }
        if let arr = any as? [String] { return arr.joined(separator: ", ") }
        if let arr = any as? [Any] { return arr.map { "\($0)" }.joined(separator: ", ") }
        if let any, !(any is NSNull) { return "\(any)" }
        return ""
    }
}
