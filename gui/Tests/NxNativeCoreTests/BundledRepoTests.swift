import Foundation
import XCTest
@testable import NxNativeCore

final class BundledRepoTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxgui-bundled-repo-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    private func makeArchive(
        named name: String,
        includeRequired: Bool = true,
        commit: String? = "112233445566",
        extraFile: (String, String)? = nil
    ) throws -> URL {
        let fm = FileManager.default
        let src = root.appendingPathComponent("src-\(name)", isDirectory: true)
        try fm.createDirectory(at: src, withIntermediateDirectories: true)

        if includeRequired {
            try fm.createDirectory(at: src.appendingPathComponent("scripts"), withIntermediateDirectories: true)
            try fm.createDirectory(at: src.appendingPathComponent("dm/games"), withIntermediateDirectories: true)
            try "#!/usr/bin/env python3\n".write(
                to: src.appendingPathComponent("scripts/build_ipa_from_nsp.py"),
                atomically: true,
                encoding: .utf8
            )
            try "k\tv\n".write(
                to: src.appendingPathComponent("dm/games/settings.tsv"),
                atomically: true,
                encoding: .utf8
            )
        }
        if let commit {
            try (commit + "\n").write(
                to: src.appendingPathComponent(RepoLocator.commitStampName),
                atomically: true,
                encoding: .utf8
            )
        }
        if let (rel, content) = extraFile {
            let fileURL = src.appendingPathComponent(rel)
            try fm.createDirectory(at: fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try content.write(to: fileURL, atomically: true, encoding: .utf8)
        }

        let archive = root.appendingPathComponent("\(name).tar.gz")
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        proc.arguments = ["-czf", archive.path, "-C", src.path, "."]
        try proc.run()
        proc.waitUntilExit()
        XCTAssertEqual(proc.terminationStatus, 0)
        return archive
    }

    func testPrepareExtractsReusesAndUpdatesCleanly() throws {
        let dest = root.appendingPathComponent("support/bundled-repo", isDirectory: true)
        let v1 = try makeArchive(named: "v1", commit: "aaaaaaaaaaaa", extraFile: ("dm/old.txt", "v1"))

        let first = try RepoLocator.prepareBundledRepo(archiveURL: v1, stamp: "stamp-1", destination: dest)
        XCTAssertEqual(first, dest.standardizedFileURL)
        XCTAssertTrue(RepoLocator.isBundledRepoCurrent(at: dest, expectedStamp: "stamp-1"))
        XCTAssertEqual(RepoLocator.bundledCommit(at: dest), "aaaaaaaaaaaa")
        XCTAssertTrue(FileManager.default.fileExists(atPath: dest.appendingPathComponent("dm/old.txt").path))

        // Marker simulating build cache written into the extracted repo.
        let marker = dest.appendingPathComponent("dm/host/gen/marker")
        try FileManager.default.createDirectory(at: marker.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "cached".write(to: marker, atomically: true, encoding: .utf8)

        // Same stamp skips re-extraction and keeps existing workspace files.
        _ = try RepoLocator.prepareBundledRepo(archiveURL: v1, stamp: "stamp-1", destination: dest)
        XCTAssertTrue(FileManager.default.fileExists(atPath: marker.path))

        // New stamp swaps in a fresh extraction without stale files from v1.
        let v2 = try makeArchive(named: "v2", commit: "bbbbbbbbbbbb", extraFile: ("dm/new.txt", "v2"))
        _ = try RepoLocator.prepareBundledRepo(archiveURL: v2, stamp: "stamp-2", destination: dest)
        XCTAssertTrue(RepoLocator.isBundledRepoCurrent(at: dest, expectedStamp: "stamp-2"))
        XCTAssertEqual(RepoLocator.bundledCommit(at: dest), "bbbbbbbbbbbb")
        XCTAssertFalse(FileManager.default.fileExists(atPath: dest.appendingPathComponent("dm/old.txt").path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: dest.appendingPathComponent("dm/new.txt").path))
    }

    func testInvalidPayloadPreservesExistingRepo() throws {
        let dest = root.appendingPathComponent("support/bundled-repo", isDirectory: true)
        let good = try makeArchive(named: "good", commit: "111111111111")
        _ = try RepoLocator.prepareBundledRepo(archiveURL: good, stamp: "good-stamp", destination: dest)

        let bad = try makeArchive(named: "bad", includeRequired: false, commit: nil, extraFile: ("junk.txt", "x"))
        XCTAssertThrowsError(try RepoLocator.prepareBundledRepo(archiveURL: bad, stamp: "bad-stamp", destination: dest))
        XCTAssertTrue(RepoLocator.isBundledRepoCurrent(at: dest, expectedStamp: "good-stamp"))
        XCTAssertEqual(RepoLocator.bundledCommit(at: dest), "111111111111")
    }

    func testAutoDetectPrefersSavedThenBundled() throws {
        let bundled = root.appendingPathComponent("bundled", isDirectory: true)
        let custom = root.appendingPathComponent("custom", isDirectory: true)
        let arc = try makeArchive(named: "both")
        _ = try RepoLocator.prepareBundledRepo(archiveURL: arc, stamp: "s1", destination: bundled)
        _ = try RepoLocator.prepareBundledRepo(archiveURL: arc, stamp: "s2", destination: custom)

        XCTAssertEqual(
            RepoLocator.autoDetectRepoRoot(savedPath: custom.path, bundledRepoRoot: bundled),
            custom.standardizedFileURL
        )
        XCTAssertEqual(
            RepoLocator.autoDetectRepoRoot(savedPath: nil, bundledRepoRoot: bundled),
            bundled.standardizedFileURL
        )
        XCTAssertEqual(
            RepoLocator.autoDetectRepoRoot(savedPath: "/nonexistent/path", bundledRepoRoot: bundled),
            bundled.standardizedFileURL
        )
    }
}
