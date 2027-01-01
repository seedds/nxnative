import Foundation

public enum BuildPlatform: String, CaseIterable, Identifiable, Codable, Sendable {
    case macApp = "mac-app"
    case ios = "ios"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .macApp: return "macOS App (.app)"
        case .ios: return "iOS / iPadOS (.ipa)"
        }
    }

    public var shortName: String {
        switch self {
        case .macApp: return "Mac App"
        case .ios: return "iOS IPA"
        }
    }
}

public enum RomFSMode: String, CaseIterable, Identifiable, Codable, Sendable {
    case bundle = "bundle"
    case separate = "separate"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .bundle: return "Bundled inside IPA"
        case .separate: return "Separate (push_romfs.sh)"
        }
    }
}

/// Configuration for invoking `scripts/build_ipa_from_nsp.py`.
public struct BuildJobConfig: Codable, Sendable, Equatable {
    public var inputPath: String = ""
    public var keysPath: String = ""
    public var platform: BuildPlatform = .macApp
    public var outputPath: String = ""
    public var workDir: String = ""
    /// `--build-root`: every game's build folders under `<this>/<title ID>_build`. Filled from Settings' Builds Folder.
    public var buildRoot: String = ""
    public var aocDir: String = ""
    public var iconPath: String = ""
    public var fallbackIconPath: String = ""
    public var appName: String = ""
    public var bundleID: String = ""
    public var packageVersion: String = ""
    public var titleID: String = ""
    /// Optional `--program` index for multi-program packages (nil = script default; explicit 0 is preserved).
    public var program: Int? = nil
    public var language: String = ""
    public var exefsPatchesDir: String = ""
    /// `--romfs-overlay`: RomFS mod folders, `:`-separated in priority order (the first wins).
    public var romfsOverlayDir: String = ""

    // iOS options
    public var romfsMode: RomFSMode = .bundle
    public var shaderFiles: Bool = false
    public var prepareXcode: Bool = false
    public var showFPSOnIOS: Bool = true

    // Mac / general options
    public var seenShadersOnly: Bool = false
    public var prebakePipelines: Bool = true
    public var enableMotion: Bool = true
    public var keepExtracted: Bool = false
    public var allowDamaged: Bool = false
    public var allowOtherMetal: Bool = false
    public var allowShaderRegressions: Bool = false
    public var surveyOnly: Bool = false
    /// GUI only (no script option): delete the game's build folder after a build that succeeded.
    public var cleanAfterBuild: Bool = false

    public init() {}

    /// This config with Settings' folders filling what it leaves empty: an empty Output becomes the Apps folder (with a trailing
    /// `/`, so the script takes it as a folder, keeps the game's own app name, and stops if the drive is not connected), and an
    /// empty Work Dir lets the Builds folder hold the build folder (`--build-root`).
    public func applyingDefaultFolders(appsFolder: String, buildsFolder: String) -> BuildJobConfig {
        var config = self
        let apps = appsFolder.trimmingCharacters(in: .whitespacesAndNewlines)
        let builds = buildsFolder.trimmingCharacters(in: .whitespacesAndNewlines)
        if outputPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !apps.isEmpty {
            config.outputPath = apps.hasSuffix("/") ? apps : apps + "/"
        }
        if workDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !builds.isEmpty {
            config.buildRoot = builds
        }
        return config
    }

    /// Adds RomFS mod folders after those already listed (so with a lower priority), leaving out the ones listed before.
    public mutating func addRomFSOverlays(_ paths: [String]) {
        var folders = romfsOverlayDir.trimmingCharacters(in: .whitespacesAndNewlines)
            .split(separator: ":").map(String.init)
        for path in paths where !path.isEmpty && !folders.contains(path) {
            folders.append(path)
        }
        romfsOverlayDir = folders.joined(separator: ":")
    }

    /// Decodes a saved config, taking the defaults for keys it lacks (a config saved before a field was added).
    public static func decodeLenient(_ data: Data) -> BuildJobConfig? {
        guard let saved = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let defaultsData = try? JSONEncoder().encode(BuildJobConfig()),
              var merged = try? JSONSerialization.jsonObject(with: defaultsData) as? [String: Any] else { return nil }
        merged.merge(saved) { _, new in new }
        guard let mergedData = try? JSONSerialization.data(withJSONObject: merged) else { return nil }
        return try? JSONDecoder().decode(BuildJobConfig.self, from: mergedData)
    }

    /// Heuristic: Switch 2 NUP files and extracted dump folders (containing base/exefs or exefs/) do not require `prod.keys`.
    public var likelyRequiresKeys: Bool {
        let trimmed = inputPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        let url = URL(fileURLWithPath: trimmed)
        if url.pathExtension.lowercased() == "nup" { return false }

        let fm = FileManager.default
        var isDir: ObjCBool = false
        guard fm.fileExists(atPath: trimmed, isDirectory: &isDir) else { return true }
        if !isDir.boolValue {
            let ext = url.pathExtension.lowercased()
            return ["nsp", "xci", "nsz", "xcz"].contains(ext)
        }

        // Check if directory looks like a Switch 2 dump or contains a .nup file
        if fm.fileExists(atPath: url.appendingPathComponent("base/exefs").path)
            || fm.fileExists(atPath: url.appendingPathComponent("exefs").path)
            || fm.fileExists(atPath: url.appendingPathComponent("extract").path) {
            return false
        }
        if let items = try? fm.contentsOfDirectory(atPath: trimmed) {
            let hasNup = items.contains { $0.lowercased().hasSuffix(".nup") }
            let hasSwitch1 = items.contains { name in
                let l = name.lowercased()
                return l.hasSuffix(".nsp") || l.hasSuffix(".xci") || l.hasSuffix(".nsz") || l.hasSuffix(".xcz")
            }
            if hasNup && !hasSwitch1 { return false }
            if hasSwitch1 { return true }
        }
        return false
    }

    public func validationErrors(repoRoot: URL, pythonExecutable: String) -> [String] {
        var errors: [String] = []
        let script = repoRoot.appendingPathComponent("scripts/build_ipa_from_nsp.py")
        if !FileManager.default.isReadableFile(atPath: script.path) {
            errors.append("Could not find scripts/build_ipa_from_nsp.py under \(repoRoot.path).")
        }
        if pythonExecutable.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            errors.append("Python 3 executable path is not configured.")
        }
        let input = inputPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if input.isEmpty {
            errors.append("Choose a game folder (NSP/XCI/dump) or .nup file.")
        } else if !FileManager.default.fileExists(atPath: input) {
            errors.append("Input path does not exist: \(input)")
        }
        let keys = keysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if likelyRequiresKeys && keys.isEmpty {
            errors.append("Switch 1 NSP/XCI inputs require a prod.keys file.")
        } else if !keys.isEmpty {
            var isDir: ObjCBool = false
            if !FileManager.default.fileExists(atPath: keys, isDirectory: &isDir) || isDir.boolValue || !FileManager.default.isReadableFile(atPath: keys) {
                errors.append("prod.keys file is not readable: \(keys)")
            }
        }
        return errors
    }

    /// Builds the argument vector passed to `python3` (starting with the script path).
    public func buildArguments(scriptPath: String, expectedTitleID: String? = nil) -> [String] {
        var args: [String] = [scriptPath]

        let input = inputPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if !input.isEmpty {
            args.append(input)
        }

        args.append(contentsOf: ["--platform", platform.rawValue])
        args.append(contentsOf: ["--progress", "json"])

        let keys = keysPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if !keys.isEmpty {
            args.append(contentsOf: ["-k", keys])
        }

        appendOption(&args, "--out", outputPath)
        appendOption(&args, "--work-dir", workDir)
        appendOption(&args, "--build-root", buildRoot)
        appendOption(&args, "--aoc-dir", aocDir)
        appendOption(&args, "--icon", iconPath)
        appendOption(&args, "--fallback-icon", fallbackIconPath)
        appendOption(&args, "--app-name", appName)
        appendOption(&args, "--bundle-id", bundleID)
        appendOption(&args, "--package", packageVersion)
        appendOption(&args, "--title-id", titleID)
        if let program, program >= 0 {
            args.append(contentsOf: ["--program", String(program)])
        }
        if let expectedTitleID {
            appendOption(&args, "--expect-title-id", expectedTitleID)
        }
        appendOption(&args, "--language", language)
        appendOption(&args, "--exefs-patches", exefsPatchesDir)
        appendOption(&args, "--romfs-overlay", romfsOverlayDir)

        if platform == .ios {
            if romfsMode == .separate {
                args.append(contentsOf: ["--romfs", "separate"])
            }
            if shaderFiles {
                args.append("--shader-files")
            }
            if prepareXcode {
                args.append("--prepare-xcode")
            }
            if !showFPSOnIOS {
                args.append("--no-show-fps")
            }
        } else {
            if seenShadersOnly {
                args.append("--seen-shaders")
            }
        }

        if !prebakePipelines {
            args.append("--no-prebake")
        }
        if !enableMotion {
            args.append("--no-motion")
        }
        if keepExtracted {
            args.append("--keep-extracted")
        }
        if allowDamaged {
            args.append("--allow-damaged")
        }
        if allowOtherMetal {
            args.append("--allow-other-metal")
        }
        if allowShaderRegressions {
            args.append("--allow-shader-regressions")
        }
        if surveyOnly {
            args.append("--survey-only")
        }

        return args
    }

    private func appendOption(_ args: inout [String], _ flag: String, _ value: String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            args.append(contentsOf: [flag, trimmed])
        }
    }
}
