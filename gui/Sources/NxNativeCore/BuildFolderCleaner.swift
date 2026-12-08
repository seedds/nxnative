import Foundation

/// Deletes a game's build folder for space. The next build makes it again (extraction, rewriting, shaders, pipelines),
/// and a Mac app does not need it: the app holds its own copies of the game files.
public enum BuildFolderCleaner {
    /// `<16 hex digits>_build`, the name the NSP script gives a build folder.
    public static func isBuildFolderName(_ name: String) -> Bool {
        name.range(of: #"^[0-9A-Fa-f]{16}_build$"#, options: .regularExpression) != nil
    }

    /// Deletes `folder`, refused unless it has a build folder's name.
    public static func delete(_ folder: URL) throws {
        guard isBuildFolderName(folder.lastPathComponent) else {
            throw CocoaError(.fileWriteNoPermission, userInfo: [NSFilePathErrorKey: folder.path,
                NSLocalizedDescriptionKey: "Not a build folder (<title ID>_build): \(folder.path)"])
        }
        try FileManager.default.removeItem(at: folder)
    }
}
