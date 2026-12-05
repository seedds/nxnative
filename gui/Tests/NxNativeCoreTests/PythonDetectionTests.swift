import Foundation
import XCTest
@testable import NxNativeCore

/// A venv's `bin/python3` is a symlink to its base interpreter. Only the venv path loads the venv's packages, so the
/// GUI must keep it and never store the base interpreter a symlink-resolving file panel returns.
final class PythonDetectionTests: XCTestCase {
    private var root: URL!
    private var basePython: URL!

    override func setUpWithError() throws {
        let fm = FileManager.default
        root = fm.temporaryDirectory.appendingPathComponent("nxgui-py-\(UUID().uuidString)", isDirectory: true)
        let baseBin = root.appendingPathComponent("uv/cpython/bin", isDirectory: true)
        try fm.createDirectory(at: baseBin, withIntermediateDirectories: true)
        basePython = baseBin.appendingPathComponent("python3.14")
        try makeExecutable(basePython)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    private func makeExecutable(_ url: URL) throws {
        try "#!/bin/sh\n".write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
    }

    /// A venv laid out as `python -m venv` makes it: pyvenv.cfg, and bin/python3 -> python3.14 -> base interpreter.
    @discardableResult
    private func makeVenv(_ dir: URL) throws -> String {
        let fm = FileManager.default
        let bin = dir.appendingPathComponent("bin", isDirectory: true)
        try fm.createDirectory(at: bin, withIntermediateDirectories: true)
        try "home = \(basePython.deletingLastPathComponent().path)\n"
            .write(to: dir.appendingPathComponent("pyvenv.cfg"), atomically: true, encoding: .utf8)
        try fm.createSymbolicLink(atPath: bin.appendingPathComponent("python3.14").path, withDestinationPath: basePython.path)
        try fm.createSymbolicLink(atPath: bin.appendingPathComponent("python3").path, withDestinationPath: "python3.14")
        return bin.appendingPathComponent("python3").path
    }

    private func makeRepo() throws -> URL {
        let repo = root.appendingPathComponent("drive/nxnative", isDirectory: true)
        try FileManager.default.createDirectory(at: repo, withIntermediateDirectories: true)
        return repo
    }

    func testVenvRootTellsAVenvInterpreterFromItsBase() throws {
        let venvPy = try makeVenv(root.appendingPathComponent("env", isDirectory: true))
        XCTAssertEqual(RepoLocator.venvRoot(forPython: venvPy)?.lastPathComponent, "env")
        XCTAssertNil(RepoLocator.venvRoot(forPython: basePython.path))
        XCTAssertNil(RepoLocator.venvRoot(forPython: ""))
    }

    func testSelectionOfAVenvFolderOrFileKeepsTheVenvPath() throws {
        let venv = root.appendingPathComponent("env", isDirectory: true)
        let venvPy = try makeVenv(venv)
        XCTAssertEqual(RepoLocator.pythonPath(forSelection: venv), venvPy)
        // A picked file stays as picked: its symlinks are not followed, only `..` is removed.
        let dotted = venv.appendingPathComponent("bin/../bin/python3")
        XCTAssertEqual(RepoLocator.pythonPath(forSelection: dotted), venvPy)
        // A folder that is no venv stays a folder (the health check then reports it).
        XCTAssertEqual(RepoLocator.pythonPath(forSelection: root), root.path)
    }

    func testSavedBaseInterpreterOfAFoundVenvBecomesTheVenvPython() throws {
        let repo = try makeRepo()
        let venvPy = try makeVenv(repo.deletingLastPathComponent().appendingPathComponent("nxnative-venv", isDirectory: true))
        XCTAssertEqual(
            RepoLocator.autoDetectPython(savedPath: basePython.path, repoRoot: repo, environment: [:]),
            venvPy
        )
    }

    func testSavedVenvOrUnrelatedInterpreterIsKept() throws {
        let repo = try makeRepo()
        try makeVenv(repo.appendingPathComponent(".venv", isDirectory: true))
        let other = try makeVenv(root.appendingPathComponent("other-env", isDirectory: true))
        XCTAssertEqual(RepoLocator.autoDetectPython(savedPath: other, repoRoot: repo, environment: [:]), other)

        let unrelated = root.appendingPathComponent("homebrew-python3")
        try makeExecutable(unrelated)
        XCTAssertEqual(RepoLocator.autoDetectPython(savedPath: unrelated.path, repoRoot: repo, environment: [:]), unrelated.path)
    }

    func testWithNothingSavedTheFirstVenvFoundIsUsed() throws {
        let repo = try makeRepo()
        let beside = try makeVenv(repo.deletingLastPathComponent().appendingPathComponent("venv", isDirectory: true))
        XCTAssertEqual(RepoLocator.autoDetectPython(savedPath: nil, repoRoot: repo, environment: [:]), beside)

        let inRepo = try makeVenv(repo.appendingPathComponent(".venv", isDirectory: true))
        XCTAssertEqual(RepoLocator.autoDetectPython(savedPath: "", repoRoot: repo, environment: [:]), inRepo)

        let active = try makeVenv(root.appendingPathComponent("active", isDirectory: true))
        let env = ["VIRTUAL_ENV": root.appendingPathComponent("active").path]
        XCTAssertEqual(RepoLocator.autoDetectPython(savedPath: nil, repoRoot: repo, environment: env), active)
    }
}
