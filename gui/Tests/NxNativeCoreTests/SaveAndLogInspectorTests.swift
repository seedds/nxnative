import Darwin
import Foundation
import XCTest
@testable import NxNativeCore

final class SaveAndLogInspectorTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-save-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    private func write(_ data: Data, to url: URL) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url)
    }

    private func writeText(_ text: String, to url: URL) throws {
        try write(Data(text.utf8), to: url)
    }

    private func makeBundle(titleID: String = "010015100B514000", bundleEnv: String? = nil) throws -> GameBundle {
        let app = root.appendingPathComponent("TestGame.app", isDirectory: true)
        let contents = app.appendingPathComponent("Contents", isDirectory: true)
        let macOS = contents.appendingPathComponent("MacOS", isDirectory: true)
        let dm = contents.appendingPathComponent("Resources/dm", isDirectory: true)
        try FileManager.default.createDirectory(at: macOS, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: dm, withIntermediateDirectories: true)
        if let bundleEnv {
            try writeText(bundleEnv, to: dm.appendingPathComponent("env.txt"))
        }
        let plist: [String: Any] = [
            "CFBundleName": "Test Game",
            "CFBundleIdentifier": "org.nxnative.\(titleID.lowercased())",
            "CFBundleShortVersionString": "1.0.0",
            "CFBundleExecutable": "nxnative",
            "DMTitleID": titleID
        ]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))
        return try XCTUnwrap(GameBundle.inspect(appURL: app))
    }

    func testDefaultSaveBackupCopiesPayloadsUsersAndAllSizeRecords() throws {
        let sup = root.appendingPathComponent("support", isDirectory: true)
        let saveBase = sup.appendingPathComponent("save", isDirectory: true)
        let user2Dir = URL(fileURLWithPath: saveBase.path + "_user2", isDirectory: true)
        let deviceDir = URL(fileURLWithPath: saveBase.path + "_device", isDirectory: true)

        let basePayload = Data("base-progress-v1".utf8)
        let user2Payload = Data("user2-progress-v1".utf8)
        let devicePayload = Data("device-common-v1".utf8)
        let usersText = "nxnative-users-2 03\nname 2 Alex\n"
        let baseSize = "536870912 33554432\n"
        let user2Size = "268435456 16777216\n"
        let deviceSize = "134217728 8388608\n"

        try write(basePayload, to: saveBase.appendingPathComponent("slot1/main.sav"))
        try write(user2Payload, to: user2Dir.appendingPathComponent("main.sav"))
        try write(devicePayload, to: deviceDir.appendingPathComponent("common.dat"))
        try writeText(usersText, to: URL(fileURLWithPath: saveBase.path + ".users"))
        try writeText(baseSize, to: URL(fileURLWithPath: saveBase.path + ".size"))
        try writeText(user2Size, to: URL(fileURLWithPath: saveBase.path + "_user2.size"))
        try writeText(deviceSize, to: URL(fileURLWithPath: saveBase.path + "_device.size"))

        let resolved = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: saveBase,
            applicationSupportURL: sup,
            playerEnvURL: sup.appendingPathComponent("env.txt"),
            bundleEnvURL: root.appendingPathComponent("bundle-env.txt"),
            environment: [:]
        )
        XCTAssertEqual(resolved.path, saveBase.standardizedFileURL.path)

        let summary = SaveAndLogInspector.inspectSaves(saveURL: resolved)
        XCTAssertTrue(summary.exists)
        XCTAssertTrue(summary.hasDeviceSave)
        XCTAssertEqual(summary.fileCount, 3)
        XCTAssertEqual(summary.totalBytes, Int64(basePayload.count + user2Payload.count + devicePayload.count))

        let backupsDir = root.appendingPathComponent("backups", isDirectory: true)
        let backupRoot = try SaveAndLogInspector.backupSaves(titleID: "010015100B514000", saveURL: resolved, to: backupsDir)

        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("save/slot1/main.sav")), basePayload)
        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("save_user2/main.sav")), user2Payload)
        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("save_device/common.dat")), devicePayload)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save.users"), encoding: .utf8), usersText)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save.size"), encoding: .utf8), baseSize)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save_user2.size"), encoding: .utf8), user2Size)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save_device.size"), encoding: .utf8), deviceSize)
    }

    func testRedirectedSaveResolutionPrecedenceAndBackup() throws {
        let sup = root.appendingPathComponent("support", isDirectory: true)
        let defaultSave = sup.appendingPathComponent("save", isDirectory: true)
        let bundleSave = root.appendingPathComponent("bundle_save", isDirectory: true)
        let playerSave = root.appendingPathComponent("player_save", isDirectory: true)
        let inheritedSave = root.appendingPathComponent("inherited_save", isDirectory: true)

        // Put distinguishable bytes in every location so picking the wrong one fails immediately.
        try write(Data("DEFAULT-SENTINEL".utf8), to: defaultSave.appendingPathComponent("progress.bin"))
        try write(Data("BUNDLE-SENTINEL".utf8), to: bundleSave.appendingPathComponent("progress.bin"))
        try write(Data("PLAYER-SENTINEL".utf8), to: playerSave.appendingPathComponent("progress.bin"))
        try write(Data("INHERITED-SENTINEL".utf8), to: inheritedSave.appendingPathComponent("progress.bin"))
        try writeText("1073741824 67108864\n", to: URL(fileURLWithPath: playerSave.path + ".size"))
        try writeText("2147483648 134217728\n", to: URL(fileURLWithPath: inheritedSave.path + ".size"))

        let playerEnv = sup.appendingPathComponent("env.txt")
        let bundleEnv = root.appendingPathComponent("bundle/env.txt")
        try writeText("DM_SAVE=\(bundleSave.path)/\n", to: bundleEnv)

        // 1. Bundle env.txt overrides default.
        let fromBundle = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: defaultSave,
            applicationSupportURL: sup,
            playerEnvURL: playerEnv,
            bundleEnvURL: bundleEnv,
            environment: [:]
        )
        XCTAssertEqual(fromBundle.path, bundleSave.standardizedFileURL.path)

        // 2. Player env.txt overrides bundle env.txt.
        try writeText("DM_SAVE=\(playerSave.path)/\n", to: playerEnv)
        let fromPlayer = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: defaultSave,
            applicationSupportURL: sup,
            playerEnvURL: playerEnv,
            bundleEnvURL: bundleEnv,
            environment: [:]
        )
        XCTAssertEqual(fromPlayer.path, playerSave.standardizedFileURL.path)

        // 3. Inherited DM_SAVE overrides both env.txt files.
        let fromEnv = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: defaultSave,
            applicationSupportURL: sup,
            playerEnvURL: playerEnv,
            bundleEnvURL: bundleEnv,
            environment: ["DM_SAVE": inheritedSave.path + "/"]
        )
        XCTAssertEqual(fromEnv.path, inheritedSave.standardizedFileURL.path)

        // Summary and backup use the redirected folder, not the default folder.
        let summary = SaveAndLogInspector.inspectSaves(saveURL: fromPlayer)
        XCTAssertEqual(summary.saveURL.path, playerSave.standardizedFileURL.path)
        XCTAssertEqual(summary.fileCount, 1)
        XCTAssertEqual(summary.totalBytes, Int64("PLAYER-SENTINEL".utf8.count))

        let backupsDir = root.appendingPathComponent("backups", isDirectory: true)
        let backupRoot = try SaveAndLogInspector.backupSaves(titleID: "010015100B514000", saveURL: fromPlayer, to: backupsDir)
        XCTAssertEqual(
            try Data(contentsOf: backupRoot.appendingPathComponent("player_save/progress.bin")),
            Data("PLAYER-SENTINEL".utf8)
        )
        XCTAssertEqual(
            try String(contentsOf: backupRoot.appendingPathComponent("player_save.size"), encoding: .utf8),
            "1073741824 67108864\n"
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: backupRoot.appendingPathComponent("save").path))
    }

    func testRelativeOverrideResolvesAgainstApplicationSupport() throws {
        let sup = root.appendingPathComponent("support", isDirectory: true)
        let defaultSave = sup.appendingPathComponent("save", isDirectory: true)
        let relativeSave = sup.appendingPathComponent("custom/alt_save", isDirectory: true)
        let siblingSave = root.appendingPathComponent("shared_save", isDirectory: true)

        try FileManager.default.createDirectory(at: defaultSave, withIntermediateDirectories: true)
        try write(Data("RELATIVE-PROGRESS".utf8), to: relativeSave.appendingPathComponent("save.dat"))
        try writeText("536870912 33554432\n", to: URL(fileURLWithPath: relativeSave.path + ".size"))

        let playerEnv = sup.appendingPathComponent("env.txt")
        let bundleEnv = root.appendingPathComponent("bundle/env.txt")
        try writeText("DM_SAVE=custom/alt_save/\n", to: playerEnv)

        // Pass applicationSupportURL without isDirectory:true to ensure relative resolution still anchors to it.
        let nonDirSup = URL(fileURLWithPath: sup.path)
        let resolved = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: defaultSave,
            applicationSupportURL: nonDirSup,
            playerEnvURL: playerEnv,
            bundleEnvURL: bundleEnv,
            environment: [:]
        )
        XCTAssertEqual(resolved.path, relativeSave.standardizedFileURL.path)

        let summary = SaveAndLogInspector.inspectSaves(saveURL: resolved)
        XCTAssertTrue(summary.exists)
        XCTAssertEqual(summary.fileCount, 1)
        XCTAssertEqual(summary.totalBytes, Int64("RELATIVE-PROGRESS".utf8.count))

        let backupRoot = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: resolved,
            to: root.appendingPathComponent("backups", isDirectory: true)
        )
        XCTAssertEqual(
            try Data(contentsOf: backupRoot.appendingPathComponent("alt_save/save.dat")),
            Data("RELATIVE-PROGRESS".utf8)
        )
        XCTAssertEqual(
            try String(contentsOf: backupRoot.appendingPathComponent("alt_save.size"), encoding: .utf8),
            "536870912 33554432\n"
        )

        // Parent-relative path (`../shared_save`) also resolves against Application Support.
        let parentResolved = SaveAndLogInspector.resolveSaveURL(
            defaultSaveURL: defaultSave,
            applicationSupportURL: nonDirSup,
            playerEnvURL: playerEnv,
            bundleEnvURL: bundleEnv,
            environment: ["DM_SAVE": "../shared_save"]
        )
        XCTAssertEqual(parentResolved.path, siblingSave.standardizedFileURL.path)
    }

    func testDeviceOnlySaveBacksUpDeviceSizeWithoutDeviceDirectory() throws {
        let saveBase = root.appendingPathComponent("acnh/save", isDirectory: true)
        let islandPayload = Data("island-main-dat".utf8)
        let deviceSize = "1073741824 67108864\n"

        try write(islandPayload, to: saveBase.appendingPathComponent("main.dat"))
        try writeText(deviceSize, to: URL(fileURLWithPath: saveBase.path + "_device.size"))

        let summary = SaveAndLogInspector.inspectSaves(saveURL: saveBase)
        XCTAssertTrue(summary.exists)
        XCTAssertFalse(summary.hasDeviceSave)
        XCTAssertEqual(summary.fileCount, 1)

        let backupRoot = try SaveAndLogInspector.backupSaves(
            titleID: "01006F8002326000",
            saveURL: saveBase,
            to: root.appendingPathComponent("backups", isDirectory: true)
        )
        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("save/main.dat")), islandPayload)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save_device.size"), encoding: .utf8), deviceSize)
        XCTAssertFalse(FileManager.default.fileExists(atPath: backupRoot.appendingPathComponent("save_device").path))
    }

    func testGameBundleEntryPointsHonorInheritedDMSave() throws {
        let overrideDir = root.appendingPathComponent("override_save", isDirectory: true)
        let payload = Data("bundle-api-progress".utf8)
        let sizeRecord = "536870912 33554432\n"
        try write(payload, to: overrideDir.appendingPathComponent("slot.dat"))
        try writeText(sizeRecord, to: URL(fileURLWithPath: overrideDir.path + ".size"))

        let bundle = try makeBundle(bundleEnv: "DM_SAVE=/nonexistent/bundle_fallback\n")
        let env = ["DM_SAVE": overrideDir.path]

        let resolved = SaveAndLogInspector.resolveSaveURL(for: bundle, environment: env)
        XCTAssertEqual(resolved.path, overrideDir.standardizedFileURL.path)

        let summary = SaveAndLogInspector.inspectSaves(for: bundle, environment: env)
        XCTAssertTrue(summary.exists)
        XCTAssertEqual(summary.fileCount, 1)
        XCTAssertEqual(summary.totalBytes, Int64(payload.count))

        let backupRoot = try SaveAndLogInspector.backupSaves(
            for: bundle,
            to: root.appendingPathComponent("backups", isDirectory: true),
            environment: env
        )
        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("override_save/slot.dat")), payload)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("override_save.size"), encoding: .utf8), sizeRecord)
    }

    func testReadLocalUsersDecodesBitmaskAndV2Nicknames() throws {
        // v1 bitmask 03 with no secondary save folders -> slots [1, 2]
        let v1Save = root.appendingPathComponent("v1/save", isDirectory: true)
        try writeText("nxnative-users-1 03\n", to: URL(fileURLWithPath: v1Save.path + ".users"))
        let v1Users = SaveAndLogInspector.readLocalUsers(saveURL: v1Save)
        XCTAssertEqual(v1Users.map(\.slot), [1, 2])
        XCTAssertEqual(v1Users.map(\.nickname), ["Player", "Player 2"])
        XCTAssertEqual(v1Users[0].saveDirURL.path, v1Save.standardizedFileURL.path)
        XCTAssertEqual(v1Users[1].saveDirURL.path, v1Save.standardizedFileURL.path + "_user2")

        // v2 bitmask 07 with custom name only on slot 3 -> slots [1, 2, 3], Dee preserved
        let v2Save = root.appendingPathComponent("v2/save", isDirectory: true)
        try writeText("nxnative-users-2 07\nname 3 Dee\n", to: URL(fileURLWithPath: v2Save.path + ".users"))
        let v2Users = SaveAndLogInspector.readLocalUsers(saveURL: v2Save)
        XCTAssertEqual(v2Users.map(\.slot), [1, 2, 3])
        XCTAssertEqual(v2Users.map(\.nickname), ["Player", "Player 2", "Dee"])
        XCTAssertEqual(v2Users[2].saveDirURL.path, v2Save.standardizedFileURL.path + "_user3")
    }

    func testReadLocalUsersFallsBackToUserOneOnMissingOrInvalidRegistry() throws {
        let missingSave = root.appendingPathComponent("missing/save", isDirectory: true)
        let missingUsers = SaveAndLogInspector.readLocalUsers(saveURL: missingSave)
        XCTAssertEqual(missingUsers.map(\.slot), [1])
        XCTAssertEqual(missingUsers.map(\.nickname), ["Player"])

        let invalidPayloads = [
            "",
            "nxnative-users-1 02\n",                       // missing bit 0 (slot 1)
            "nxnative-users-1 1ff\n",                      // out of 8-user range
            "nxnative-users-1 03 extra\n",                 // trailing token
            "nxnative-users-1 03\nname 2 Alex\n",          // name line in v1
            "nxnative-users-2 03\nname 3 Ghost\n",         // name for unregistered slot
            "nxnative-users-2 03\nname 2 A\nname 2 B\n",   // duplicate name line
            "nxnative-users-2 03\nname 2  Leading\n",      // leading space
            "nxnative-users-2 03\nname 2 Trailing \n",     // trailing space
            "nxnative-users-2 03\nname 2 " + String(repeating: "a", count: 33) + "\n", // > 32 bytes
            "nxnative-users-2 03\n\nname 2 Alex\n"         // blank line
        ]

        for (index, payload) in invalidPayloads.enumerated() {
            let saveBase = root.appendingPathComponent("bad-\(index)/save", isDirectory: true)
            try writeText(payload, to: URL(fileURLWithPath: saveBase.path + ".users"))
            let users = SaveAndLogInspector.readLocalUsers(saveURL: saveBase)
            XCTAssertEqual(users.map(\.slot), [1], "Payload #\(index) should fall back to [1]")
            XCTAssertEqual(users.map(\.nickname), ["Player"], "Payload #\(index) should fall back to Player")
        }
    }

    func testUnregisteredUserFolderIsMeasuredAndBackedUpWithoutBecomingSelectable() throws {
        let saveBase = root.appendingPathComponent("orphan/save", isDirectory: true)
        let orphanDir = URL(fileURLWithPath: saveBase.path + "_user4", isDirectory: true)
        let baseData = Data("slot1-bytes".utf8)
        let orphanData = Data("unregistered-slot4-bytes".utf8)
        let orphanSize = "268435456 16777216\n"

        try writeText("nxnative-users-1 01\n", to: URL(fileURLWithPath: saveBase.path + ".users"))
        try write(baseData, to: saveBase.appendingPathComponent("main.sav"))
        try write(orphanData, to: orphanDir.appendingPathComponent("legacy.sav"))
        try writeText(orphanSize, to: URL(fileURLWithPath: saveBase.path + "_user4.size"))

        let summary = SaveAndLogInspector.inspectSaves(saveURL: saveBase)
        XCTAssertTrue(summary.exists)
        XCTAssertEqual(summary.users.map(\.slot), [1])
        XCTAssertEqual(summary.fileCount, 2)
        XCTAssertEqual(summary.totalBytes, Int64(baseData.count + orphanData.count))

        let backupRoot = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: root.appendingPathComponent("backups", isDirectory: true)
        )
        XCTAssertEqual(try Data(contentsOf: backupRoot.appendingPathComponent("save_user4/legacy.sav")), orphanData)
        XCTAssertEqual(try String(contentsOf: backupRoot.appendingPathComponent("save_user4.size"), encoding: .utf8), orphanSize)
    }

    func testBackupRejectsConcurrentDirectorySwapAndDiscardsOnlyAttempt() throws {
        let saveBase = root.appendingPathComponent("concurrent/save", isDirectory: true)
        let v2Dir = root.appendingPathComponent("concurrent/save.new", isDirectory: true)
        try write(Data("v1-a".utf8), to: saveBase.appendingPathComponent("a.bin"))
        try write(Data("v1-b".utf8), to: saveBase.appendingPathComponent("b.bin"))
        try write(Data("v2-a".utf8), to: v2Dir.appendingPathComponent("a.bin"))
        try write(Data("v2-b".utf8), to: v2Dir.appendingPathComponent("b.bin"))
        try writeText("536870912 33554432\n", to: URL(fileURLWithPath: saveBase.path + ".size"))

        let backupsDir = root.appendingPathComponent("backups", isDirectory: true)
        let existing = backupsDir.appendingPathComponent("010015100B514000-save-2026-01-01T00-00-00Z", isDirectory: true)
        try writeText("keep-me", to: existing.appendingPathComponent("marker.txt"))

        var swapped = false
        XCTAssertThrowsError(try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-00Z",
            copyItem: { src, dst in
                try FileManager.default.copyItem(at: src, to: dst)
                if !swapped && src.lastPathComponent == "save" {
                    swapped = true
                    XCTAssertEqual(renamex_np(v2Dir.path, saveBase.path, UInt32(RENAME_SWAP)), 0)
                }
            }
        )) { error in
            XCTAssertEqual(error as? SaveBackupError, .saveChangedDuringBackup)
        }

        // Only the pre-existing folder survives; the failed attempt directory was removed.
        let remaining = try FileManager.default.contentsOfDirectory(atPath: backupsDir.path)
        XCTAssertEqual(remaining, [existing.lastPathComponent])
        XCTAssertEqual(try String(contentsOf: existing.appendingPathComponent("marker.txt"), encoding: .utf8), "keep-me")
    }

    func testBackupRejectsSidecarReplacementAndNewSaveAppearanceDuringCopy() throws {
        let saveBase = root.appendingPathComponent("sidecar/save", isDirectory: true)
        let usersURL = URL(fileURLWithPath: saveBase.path + ".users")
        try write(Data("slot1".utf8), to: saveBase.appendingPathComponent("main.sav"))
        try writeText("nxnative-users-1 01\n", to: usersURL)

        let backupsDir = root.appendingPathComponent("sidecar_backups", isDirectory: true)

        // 1. Atomic rename of .users during copy is rejected and cleaned up.
        XCTAssertThrowsError(try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-01Z",
            copyItem: { src, dst in
                try FileManager.default.copyItem(at: src, to: dst)
                if src.lastPathComponent == "save" {
                    let tmp = URL(fileURLWithPath: usersURL.path + ".tmp")
                    try self.writeText("nxnative-users-1 03\n", to: tmp)
                    XCTAssertEqual(rename(tmp.path, usersURL.path), 0)
                }
            }
        )) { error in
            XCTAssertEqual(error as? SaveBackupError, .saveChangedDuringBackup)
        }
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: backupsDir.path), [])

        // 2. A previously absent committed directory (_device) appearing mid-copy is rejected and cleaned up.
        let deviceDir = URL(fileURLWithPath: saveBase.path + "_device", isDirectory: true)
        XCTAssertThrowsError(try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-02Z",
            copyItem: { src, dst in
                try FileManager.default.copyItem(at: src, to: dst)
                if src.lastPathComponent == "save" {
                    try self.write(Data("dev".utf8), to: deviceDir.appendingPathComponent("common.dat"))
                }
            }
        )) { error in
            XCTAssertEqual(error as? SaveBackupError, .saveChangedDuringBackup)
        }
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: backupsDir.path), [])
    }

    func testBackupCleansUpAttemptOnMidCopyErrorAndPreservesSameSecondPreexistingFolder() throws {
        let saveBase = root.appendingPathComponent("cleanup/save", isDirectory: true)
        try write(Data("ok".utf8), to: saveBase.appendingPathComponent("main.sav"))
        try writeText("536870912 33554432\n", to: URL(fileURLWithPath: saveBase.path + ".size"))

        let backupsDir = root.appendingPathComponent("cleanup_backups", isDirectory: true)
        let first = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-03Z",
            copyItem: { src, dst in try FileManager.default.copyItem(at: src, to: dst) }
        )
        let second = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-03Z",
            copyItem: { src, dst in try FileManager.default.copyItem(at: src, to: dst) }
        )
        XCTAssertNotEqual(first.lastPathComponent, second.lastPathComponent)
        XCTAssertTrue(FileManager.default.fileExists(atPath: first.appendingPathComponent("save/main.sav").path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: second.appendingPathComponent("save/main.sav").path))

        enum SyntheticError: Error { case boom }
        XCTAssertThrowsError(try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: backupsDir,
            stamp: "2026-01-01T00-00-03Z",
            copyItem: { src, dst in
                if src.lastPathComponent.hasSuffix(".size") { throw SyntheticError.boom }
                try FileManager.default.copyItem(at: src, to: dst)
            }
        ))
        let remaining = Set(try FileManager.default.contentsOfDirectory(atPath: backupsDir.path))
        XCTAssertEqual(remaining, [first.lastPathComponent, second.lastPathComponent])
    }

    func testBackupRejectsDestinationInsideCommittedSaveIncludingSymlinksAndAllowsSiblings() throws {
        let sup = root.appendingPathComponent("dest_check", isDirectory: true)
        let saveBase = sup.appendingPathComponent("save", isDirectory: true)
        let saveChild = saveBase.appendingPathComponent("slot1", isDirectory: true)
        let deviceDir = URL(fileURLWithPath: saveBase.path + "_device", isDirectory: true)
        let user2Dir = URL(fileURLWithPath: saveBase.path + "_user2", isDirectory: true)

        try write(Data("s1".utf8), to: saveChild.appendingPathComponent("main.sav"))
        try write(Data("dev".utf8), to: deviceDir.appendingPathComponent("common.dat"))
        try write(Data("u2".utf8), to: user2Dir.appendingPathComponent("main.sav"))

        let symlinkToSave = root.appendingPathComponent("save_link", isDirectory: true)
        try FileManager.default.createSymbolicLink(at: symlinkToSave, withDestinationURL: saveBase)

        let forbiddenDestinations: [(URL, String)] = [
            (saveBase, "save"),
            (saveChild, "save"),
            (saveChild.appendingPathComponent("nested/new_dir", isDirectory: true), "save"),
            (deviceDir, "save_device"),
            (user2Dir.appendingPathComponent("sub", isDirectory: true), "save_user2"),
            (symlinkToSave, "save"),
            (symlinkToSave.appendingPathComponent("via_link_child", isDirectory: true), "save")
        ]

        for (dest, expectedSourceName) in forbiddenDestinations {
            XCTAssertThrowsError(try SaveAndLogInspector.backupSaves(
                titleID: "010015100B514000",
                saveURL: saveBase,
                to: dest
            ), "Expected rejection for destination \(dest.path)") { error in
                guard case .destinationInsideSave(_, let source)? = error as? SaveBackupError else {
                    return XCTFail("Unexpected error for \(dest.path): \(error)")
                }
                XCTAssertEqual(source.lastPathComponent, expectedSourceName)
            }
        }

        // No stray directories were created inside any committed save tree.
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: saveBase.path), ["slot1"])
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: saveChild.path), ["main.sav"])
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: deviceDir.path), ["common.dat"])
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: user2Dir.path), ["main.sav"])

        // Valid siblings (including prefix-similar `save_backups` and the parent directory) still succeed.
        let siblingPrefix = sup.appendingPathComponent("save_backups", isDirectory: true)
        let siblingBackup = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: siblingPrefix
        )
        XCTAssertEqual(try Data(contentsOf: siblingBackup.appendingPathComponent("save/slot1/main.sav")), Data("s1".utf8))

        let parentBackup = try SaveAndLogInspector.backupSaves(
            titleID: "010015100B514000",
            saveURL: saveBase,
            to: sup
        )
        XCTAssertEqual(try Data(contentsOf: parentBackup.appendingPathComponent("save_device/common.dat")), Data("dev".utf8))
    }
}
