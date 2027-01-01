import Foundation

/// Deletes a game's build folder for space. The next build makes it again (extraction, rewriting, shaders, pipelines),
/// and a Mac app does not need it: the app holds its own copies of the game files.
public enum BuildFolderCleaner {
    /// `<16 hex digits>_build`, the name the NSP script gives a build folder.
    public static func isBuildFolderName(_ name: String) -> Bool {
        name.range(of: #"^[0-9A-Fa-f]{16}_build$"#, options: .regularExpression) != nil
    }

    /// Returns why `folder` must not be deleted, or `nil` when it is eligible for cleanup.
    /// Protects non-build folder names, live CLI play data (`run/`), live Xcode projects (`xcode/DmIOS.xcodeproj`),
    /// and (when `savedConfig` is known) explicit Work Dir, Xcode/separate-RomFS modes, and inputs/outputs inside `folder`.
    public static func ineligibilityReason(for folder: URL, savedConfig: BuildJobConfig? = nil) -> String? {
        guard isBuildFolderName(folder.lastPathComponent) else {
            return "Not a build folder (<title ID>_build): \(folder.path)"
        }
        if isSymbolicLink(at: folder) {
            return "Build folder is a symbolic link: \(folder.path)"
        }
        if entryPresent(at: folder.appendingPathComponent("run")) {
            return "Build folder holds CLI Mac play data (run/): \(folder.path)"
        }
        if entryPresent(at: folder.appendingPathComponent("xcode/DmIOS.xcodeproj")) {
            return "Build folder holds an Xcode project (xcode/DmIOS.xcodeproj): \(folder.path)"
        }
        if let config = savedConfig {
            if !config.workDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "Build folder was configured with an explicit Work Dir: \(folder.path)"
            }
            if config.platform == .ios && config.prepareXcode {
                return "Build folder is required by an Xcode project build: \(folder.path)"
            }
            if config.platform == .ios && config.romfsMode == .separate {
                return "Build folder holds the separate RomFS image needed for device transfer: \(folder.path)"
            }
            if isPath(config.inputPath, inside: folder) {
                return "Build folder is or contains the current build input: \(folder.path)"
            }
            if isPath(config.outputPath, inside: folder) {
                return "Build folder contains the requested build output: \(folder.path)"
            }
        }
        return nil
    }

    /// Whether `folder` is eligible for deletion right now.
    public static func isCleanable(_ folder: URL, savedConfig: BuildJobConfig? = nil) -> Bool {
        ineligibilityReason(for: folder, savedConfig: savedConfig) == nil
    }

    /// Deletes `folder`, refused unless it passes all build-folder eligibility checks.
    public static func delete(_ folder: URL, savedConfig: BuildJobConfig? = nil) throws {
        if let reason = ineligibilityReason(for: folder, savedConfig: savedConfig) {
            throw CocoaError(.fileWriteNoPermission, userInfo: [
                NSFilePathErrorKey: folder.path,
                NSLocalizedDescriptionKey: reason
            ])
        }
        try FileManager.default.removeItem(at: folder)
    }

    private static func isSymbolicLink(at url: URL) -> Bool {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: url.path) else { return false }
        return (attrs[.type] as? FileAttributeType) == .typeSymbolicLink
    }

    private static func entryPresent(at url: URL) -> Bool {
        let path = url.path
        if FileManager.default.fileExists(atPath: path) { return true }
        return (try? FileManager.default.attributesOfItem(atPath: path)) != nil
    }

    private static func isPath(_ rawPath: String, inside folder: URL) -> Bool {
        let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        let expanded = (trimmed as NSString).expandingTildeInPath
        let candidatePath = URL(fileURLWithPath: expanded).resolvingSymlinksInPath().standardizedFileURL.path
        let folderPath = folder.resolvingSymlinksInPath().standardizedFileURL.path
        let prefix = folderPath.hasSuffix("/") ? folderPath : folderPath + "/"
        return candidatePath == folderPath || candidatePath.hasPrefix(prefix)
    }
}
