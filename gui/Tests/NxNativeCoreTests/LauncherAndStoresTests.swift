import Foundation
import XCTest
@testable import NxNativeCore

final class LauncherAndStoresTests: XCTestCase {
    func testLauncherSchemaDecodingAndVisibility() throws {
        let json = """
        {
          "schema": 1,
          "game": "01007EF00011E000",
          "settings": [
            {
              "env": "DM_FPS_TARGET",
              "kind": "choice",
              "section": "Game",
              "label": "Frame rate",
              "note": "Cap frame rate",
              "default": "60",
              "options": [["30", "30 fps"], ["60", "60 fps"]],
              "level": "basic"
            },
            {
              "env": "DM_RENDER_SCALE",
              "kind": "range",
              "section": "Game",
              "label": "Render scale",
              "note": "",
              "default": "1.0",
              "min": 0.5,
              "max": 1.0,
              "step": 0.05,
              "base": {"docked": [1600, 900], "handheld": [1280, 720]}
            },
            {
              "env": "DM_RUMBLE",
              "kind": "toggle",
              "section": "Controls",
              "label": "Game rumble",
              "note": "",
              "default": "1",
              "on": "1",
              "off": "0"
            },
            {
              "env": "DM_RUMBLE_GAIN",
              "kind": "range",
              "section": "Controls",
              "label": "Rumble strength",
              "note": "",
              "default": "1.0",
              "min": 0,
              "max": 16,
              "step": 0.5,
              "needs": "DM_RUMBLE=1"
            }
          ]
        }
        """
        let file = try JSONDecoder().decode(LauncherSettingsFile.self, from: Data(json.utf8))
        XCTAssertEqual(file.effectiveSchema, 1)
        XCTAssertEqual(file.settings.count, 4)
        XCTAssertEqual(file.settings.orderedSections(basicOnly: true), ["Game"])
        XCTAssertEqual(file.settings.orderedSections(basicOnly: false), ["Game", "Controls"])

        let scale = file.settings[1]
        XCTAssertTrue(scale.isDefault("1.00"))
        XCTAssertFalse(scale.isDefault("0.75"))
        XCTAssertTrue(scale.accepts("0.75"))
        XCTAssertFalse(scale.accepts("2.0"))
        XCTAssertEqual(scale.formattedRangeLabel(for: 0.75, handheld: false), "1200 × 675 (75%)")
        XCTAssertEqual(scale.formattedRangeLabel(for: 0.5, handheld: true), "640 × 360 (50%)")

        let rumbleGain = file.settings[3]
        XCTAssertTrue(rumbleGain.isVisible(given: ["DM_RUMBLE": "1"]))
        XCTAssertFalse(rumbleGain.isVisible(given: ["DM_RUMBLE": "0"]))
        XCTAssertTrue(rumbleGain.isVisible(given: [:]))
    }

    func testPreferencesStoreRoundTripAndDefaultRemoval() {
        let domain = "org.nxnative.test.\(UUID().uuidString.lowercased())"
        let store = PreferencesStore(domain: domain)
        defer {
            UserDefaults(suiteName: domain)?.removePersistentDomain(forName: domain)
        }

        let fps = LauncherSetting(
            env: "DM_FPS_TARGET", kind: "choice", label: "Frame rate", note: "",
            defaultValue: "60", section: "Game", needs: nil, level: "basic",
            base: nil, options: [["30", "30 fps"], ["60", "60 fps"]],
            min: nil, max: nil, step: nil, on: nil, off: nil
        )

        store.saveSetting(fps, value: "30")
        XCTAssertEqual(store.readString(forKey: "launcher.DM_FPS_TARGET"), "30")
        XCTAssertEqual(store.loadValues(for: [fps])["DM_FPS_TARGET"], "30")

        // Fixed env.txt override wins over saved choice
        XCTAssertEqual(store.loadValues(for: [fps], envOverrides: ["DM_FPS_TARGET": "60"])["DM_FPS_TARGET"], "60")

        // Saving the default removes the key per docs/frontends.md
        store.saveSetting(fps, value: "60")
        XCTAssertNil(store.readString(forKey: "launcher.DM_FPS_TARGET"))

        // Cloud saves & user slot
        store.cloudSavesFolder = "icloud"
        XCTAssertEqual(store.cloudSavesFolder, "icloud")
        store.cloudSavesFolder = ""
        XCTAssertEqual(store.cloudSavesFolder, "")

        store.selectedUserSlot = 3
        XCTAssertEqual(store.selectedUserSlot, 3)
        store.selectedUserSlot = 1
        XCTAssertNil(store.readString(forKey: "account.user"))
        XCTAssertEqual(store.selectedUserSlot, 1)
    }

    /// The game's own settings window writes the same keys while the game page is open: "Save Preferences" may write only
    /// what was changed on the page.
    func testSavePreferencesKeepsWhatTheGamesSettingsWindowSaved() throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("nxnative-prefs-page-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        let store = PreferencesStore(domain: tmp.appendingPathComponent("game").path)   // a domain named by a path is a file there
        store.keyMap = "KEY_A=A"

        // The page opens; then a cloud folder is chosen in the game's window
        var cloud = SavedField(store.cloudSavesFolder), pad = SavedField(store.padMap), keys = SavedField(store.keyMap)
        store.cloudSavesFolder = "/Volumes/Cloud/Saves"

        // "Save Preferences" with a new controller map, and with the keyboard map cleared on purpose
        pad.text = "A=B,B=A"
        keys.text = ""
        cloud.save(to: store, \.cloudSavesFolder)
        pad.save(to: store, \.padMap)
        keys.save(to: store, \.keyMap)
        XCTAssertEqual(store.cloudSavesFolder, "/Volumes/Cloud/Saves")
        XCTAssertEqual(store.padMap, "A=B,B=A")
        XCTAssertNil(store.readString(forKey: "launcher.DM_KEYMAP"))
        XCTAssertEqual(cloud.text, "/Volumes/Cloud/Saves")

        // The page takes newer saved values, but never over text that is not saved yet
        pad.text = "X=Y"
        store.padMap = "L=R"
        store.cloudSavesFolder = "icloud"
        pad.reload(store.padMap)
        cloud.reload(store.cloudSavesFolder)
        XCTAssertEqual(pad.text, "X=Y")
        XCTAssertEqual(cloud.text, "icloud")
        pad.save(to: store, \.padMap)
        XCTAssertEqual(store.padMap, "X=Y")
    }

    func testEnvFileParserMatchesLauncherCRules() {
        let sample = """
        # Comment line
          DM_FPS_TARGET = 30
        DM_HDR=2
        DM_FPS_TARGET=60
        INVALID_LINE
        """
        let parsed = PreferencesStore.parseEnvText(sample)
        // First occurrence wins, spaces around key trimmed
        XCTAssertEqual(parsed["DM_FPS_TARGET"], " 30")
        XCTAssertEqual(parsed["DM_HDR"], "2")
        XCTAssertNil(parsed["INVALID_LINE"])
    }

    func testCheatsParsingDuplicatesAndMasterSwitch() throws {
        let cheatText = """
        [--SectionStart:Combat--]
        {Master Code}
        04000000 00123456 00000001

        [Credits Only]

        [Max HP]
        04000000 00123460 000003E7

        [Max HP]
        04000000 00123464 000003E7
        [--SectionEnd:Combat--]
        """
        let entries = CheatsStore.parseCheatText(cheatText, enabledKeys: ["Max HP #2"])
        XCTAssertEqual(entries.count, 4)
        XCTAssertEqual(entries[0].kind, .master)
        XCTAssertTrue(entries[0].enabled)
        XCTAssertEqual(entries[0].section, "Combat")

        XCTAssertEqual(entries[1].kind, .label)
        XCTAssertFalse(entries[1].enabled)

        XCTAssertEqual(entries[2].id, "Max HP")
        XCTAssertFalse(entries[2].enabled)

        XCTAssertEqual(entries[3].id, "Max HP #2")
        XCTAssertTrue(entries[3].enabled)

        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("nxnative-cheats-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        try CheatsStore.setMasterSwitchOff(true, cheatsFolder: tmp, titleID: "010015100B514000")
        let overviewOff = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: "010015100B514000")
        XCTAssertTrue(overviewOff.masterSwitchOff)

        try CheatsStore.setMasterSwitchOff(false, cheatsFolder: tmp, titleID: "010015100B514000")
        let overviewOn = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: "010015100B514000")
        XCTAssertFalse(overviewOn.masterSwitchOff)
    }

    func testGameBundleDiscoveryAndSessionEvents() throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("nxnative-bundle-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let appURL = tmp.appendingPathComponent("TestGame.app", isDirectory: true)
        let contents = appURL.appendingPathComponent("Contents", isDirectory: true)
        let macOS = contents.appendingPathComponent("MacOS", isDirectory: true)
        let dmDir = contents.appendingPathComponent("Resources/dm", isDirectory: true)
        try FileManager.default.createDirectory(at: macOS, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: dmDir, withIntermediateDirectories: true)

        let plist: [String: Any] = [
            "CFBundleName": "Test Switch 2 Game",
            "CFBundleIdentifier": "org.nxnative.040074a01bf12000",
            "CFBundleShortVersionString": "1.2.0",
            "CFBundleExecutable": "nxnative",
            "DMTitleID": "040074A01BF12000",
            "DMCommit": "abc1234",
            "DMChain": "42"
        ]
        let plistData = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        try plistData.write(to: contents.appendingPathComponent("Info.plist"))

        let discovered = GameBundle.discover(in: [tmp])
        XCTAssertEqual(discovered.count, 1)
        let game = try XCTUnwrap(discovered.first)
        XCTAssertEqual(game.titleID, "040074A01BF12000")
        XCTAssertTrue(game.isSwitch2)
        XCTAssertEqual(game.version, "1.2.0")
        XCTAssertEqual(game.chain, "42")

        let startLine = #"{"schema":1,"ev":"start","t":1700000100.123,"pid":4242,"title_id":"040074A01BF12000","version":"1.2.0","commit":"abc1234","chain":"42"}"#
        let endLine = #"{"schema":1,"ev":"end","t":1700000200.456,"pid":4242,"outcome":"quit"}"#
        let evStart = try XCTUnwrap(SessionEvent.parse(line: startLine))
        let evEnd = try XCTUnwrap(SessionEvent.parse(line: endLine))
        XCTAssertEqual(evStart.event, "start")
        XCTAssertEqual(evStart.pid, 4242)
        XCTAssertEqual(evEnd.outcome, "quit")
    }

    func testGameBundleDiscoveryDeduplicatesTopLevelRootsWhilePreservingPinnedAndNestedRoots() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-discover-dedup-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        func makeApp(at appURL: URL, name: String, titleID: String) throws {
            let contents = appURL.appendingPathComponent("Contents", isDirectory: true)
            let macOS = contents.appendingPathComponent("MacOS", isDirectory: true)
            let dmDir = contents.appendingPathComponent("Resources/dm", isDirectory: true)
            try FileManager.default.createDirectory(at: macOS, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: dmDir, withIntermediateDirectories: true)
            let plist: [String: Any] = [
                "CFBundleName": name,
                "CFBundleIdentifier": "org.nxnative.\(titleID.lowercased())",
                "CFBundleShortVersionString": "1.0.0",
                "CFBundleExecutable": "nxnative",
                "DMTitleID": titleID
            ]
            let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            try data.write(to: contents.appendingPathComponent("Info.plist"))
        }

        let libraryRoot = tmp.appendingPathComponent("Apps", isDirectory: true)
        let nestedChild = libraryRoot.appendingPathComponent("a/b", isDirectory: true)
        let pinnedApp = tmp.appendingPathComponent("Pinned/PinnedGame.app", isDirectory: true)
        try makeApp(at: libraryRoot.appendingPathComponent("RootGame.app", isDirectory: true), name: "Root Game", titleID: "0100000000000001")
        try makeApp(at: nestedChild.appendingPathComponent("c/DeepGame.app", isDirectory: true), name: "Deep Game", titleID: "0100000000000002")
        try makeApp(at: pinnedApp, name: "Pinned Game", titleID: "0100000000000003")

        // Exact duplicate and standardized `..` alias of libraryRoot trigger a single traversal.
        let aliasRoot = libraryRoot.appendingPathComponent("../Apps", isDirectory: true)
        var visited: [String] = []
        let deduped = GameBundle.discover(
            in: [libraryRoot, libraryRoot, aliasRoot, pinnedApp, pinnedApp],
            maxDepth: 1,
            onDirectoryVisit: { visited.append($0.standardizedFileURL.path) }
        )
        XCTAssertEqual(visited.filter { $0 == libraryRoot.standardizedFileURL.path }.count, 1)
        XCTAssertEqual(deduped.map(\.name), ["Pinned Game", "Root Game"])

        // A separately supplied nested child root gets its own depth budget and discovers apps past the parent's limit.
        visited.removeAll()
        let withNested = GameBundle.discover(
            in: [libraryRoot, libraryRoot, nestedChild, pinnedApp],
            maxDepth: 1,
            onDirectoryVisit: { visited.append($0.standardizedFileURL.path) }
        )
        XCTAssertEqual(visited.filter { $0 == libraryRoot.standardizedFileURL.path }.count, 1)
        XCTAssertEqual(visited.filter { $0 == nestedChild.standardizedFileURL.path }.count, 1)
        XCTAssertEqual(withNested.map(\.name), ["Deep Game", "Pinned Game", "Root Game"])
    }

    func testGameBundleDiscoveryStopsAtDirectoryBoundaryWhenCancelled() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-discover-cancel-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let rootA = tmp.appendingPathComponent("RootA", isDirectory: true)
        let rootB = tmp.appendingPathComponent("RootB", isDirectory: true)
        let childA = rootA.appendingPathComponent("Sub", isDirectory: true)
        try FileManager.default.createDirectory(at: childA, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: rootB, withIntermediateDirectories: true)

        var cancelled = false
        var visited: [String] = []
        let found = GameBundle.discover(
            in: [rootA, rootB],
            maxDepth: 3,
            onDirectoryVisit: { dir in
                visited.append(dir.standardizedFileURL.path)
                cancelled = true
            },
            isCancelled: { cancelled }
        )
        XCTAssertTrue(found.isEmpty)
        XCTAssertEqual(visited, [rootA.standardizedFileURL.path])
    }

    func testGameBundleScanRootCoverageMatchesDiscovery() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory
            .appendingPathComponent("nxnative-coverage-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }

        func makeApp(at appURL: URL, name: String, titleID: String) throws {
            let contents = appURL.appendingPathComponent("Contents", isDirectory: true)
            try fm.createDirectory(at: contents, withIntermediateDirectories: true)
            let plist: [String: Any] = [
                "CFBundleName": name,
                "CFBundleIdentifier": "org.nxnative.\(titleID.lowercased())",
                "CFBundleShortVersionString": "1.0.0",
                "CFBundleExecutable": "nxnative",
                "DMTitleID": titleID
            ]
            try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
                .write(to: contents.appendingPathComponent("Info.plist"))
        }

        let scanRoot = tmp.appendingPathComponent("Apps", isDirectory: true)
        let outsideRoot = tmp.appendingPathComponent("Outside", isDirectory: true)
        let symlinkRoot = tmp.appendingPathComponent("AppsLink", isDirectory: true)
        try fm.createDirectory(at: scanRoot, withIntermediateDirectories: true)
        try fm.createDirectory(at: outsideRoot, withIntermediateDirectories: true)
        try fm.createSymbolicLink(at: symlinkRoot, withDestinationURL: scanRoot)

        let direct = scanRoot.appendingPathComponent("Direct.app", isDirectory: true)
        let maxDepthApp = scanRoot.appendingPathComponent("a/b/c/MaxDepth.app", isDirectory: true)
        let tooDeepApp = scanRoot.appendingPathComponent("a/b/c/d/TooDeep.app", isDirectory: true)
        let hiddenDirApp = scanRoot.appendingPathComponent(".hidden/HiddenDir.app", isDirectory: true)
        let hiddenApp = scanRoot.appendingPathComponent(".Hidden.app", isDirectory: true)
        let nestedInsideApp = direct.appendingPathComponent("Contents/Inner.app", isDirectory: true)
        let outsideApp = outsideRoot.appendingPathComponent("Outside.app", isDirectory: true)

        try makeApp(at: direct, name: "Direct", titleID: "0100000000000001")
        try makeApp(at: maxDepthApp, name: "MaxDepth", titleID: "0100000000000002")
        try makeApp(at: tooDeepApp, name: "TooDeep", titleID: "0100000000000003")
        try makeApp(at: hiddenDirApp, name: "HiddenDir", titleID: "0100000000000004")
        try makeApp(at: hiddenApp, name: "Hidden", titleID: "0100000000000005")
        try makeApp(at: nestedInsideApp, name: "Inner", titleID: "0100000000000006")
        try makeApp(at: outsideApp, name: "Outside", titleID: "0100000000000007")

        let discoveredIDs = Set(GameBundle.discover(in: [scanRoot], maxDepth: 3).map(\.id))
        let allApps = [direct, maxDepthApp, tooDeepApp, hiddenDirApp, hiddenApp, nestedInsideApp, outsideApp]
        for app in allApps {
            let expectedDiscovered = discoveredIDs.contains(app.standardizedFileURL.path)
            XCTAssertEqual(
                GameBundle.isApp(app, coveredBy: [scanRoot], maxDepth: 3),
                expectedDiscovered,
                "Coverage mismatch for \(app.path)"
            )
        }

        XCTAssertTrue(GameBundle.isApp(direct, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertTrue(GameBundle.isApp(maxDepthApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertFalse(GameBundle.isApp(tooDeepApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertFalse(GameBundle.isApp(hiddenDirApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertFalse(GameBundle.isApp(hiddenApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertFalse(GameBundle.isApp(nestedInsideApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertFalse(GameBundle.isApp(outsideApp, coveredBy: [scanRoot], maxDepth: 3))
        XCTAssertTrue(GameBundle.isApp(direct, coveredBy: [symlinkRoot], maxDepth: 3))
    }

    func testGameBundleTrashBundleMovesValidAppAndRefusesNonNxNativePaths() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory
            .appendingPathComponent("nxnative-trash-test-\(UUID().uuidString)", isDirectory: true)
        var trashedURL: URL?
        defer {
            if let trashedURL { try? fm.removeItem(at: trashedURL) }
            try? fm.removeItem(at: tmp)
        }
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)

        // Plain directory is refused
        let plainDir = tmp.appendingPathComponent("NotAnApp", isDirectory: true)
        try fm.createDirectory(at: plainDir, withIntermediateDirectories: true)
        XCTAssertThrowsError(try GameBundle.trashBundle(at: plainDir))
        XCTAssertTrue(fm.fileExists(atPath: plainDir.path))

        // Non-nxnative .app (no DMTitleID) is refused
        let otherApp = tmp.appendingPathComponent("Other.app", isDirectory: true)
        let otherContents = otherApp.appendingPathComponent("Contents", isDirectory: true)
        try fm.createDirectory(at: otherContents, withIntermediateDirectories: true)
        let otherPlist: [String: Any] = ["CFBundleName": "Other", "CFBundleIdentifier": "com.example.other"]
        try PropertyListSerialization.data(fromPropertyList: otherPlist, format: .xml, options: 0)
            .write(to: otherContents.appendingPathComponent("Info.plist"))
        XCTAssertThrowsError(try GameBundle.trashBundle(at: otherApp))
        XCTAssertTrue(fm.fileExists(atPath: otherApp.path))

        // Already-absent path returns nil without error
        let missingApp = tmp.appendingPathComponent("Missing.app", isDirectory: true)
        XCTAssertNil(try GameBundle.trashBundle(at: missingApp))

        // Valid nxnative .app is moved to Trash
        let validApp = tmp.appendingPathComponent("ValidGame.app", isDirectory: true)
        let validContents = validApp.appendingPathComponent("Contents", isDirectory: true)
        try fm.createDirectory(at: validContents, withIntermediateDirectories: true)
        let validPlist: [String: Any] = [
            "CFBundleName": "Valid Game",
            "CFBundleIdentifier": "org.nxnative.0400486024dec000",
            "CFBundleShortVersionString": "1.1.1",
            "CFBundleExecutable": "nxnative",
            "DMTitleID": "0400486024DEC000"
        ]
        try PropertyListSerialization.data(fromPropertyList: validPlist, format: .xml, options: 0)
            .write(to: validContents.appendingPathComponent("Info.plist"))

        trashedURL = try GameBundle.trashBundle(at: validApp)
        XCTAssertFalse(fm.fileExists(atPath: validApp.path))
        let moved = try XCTUnwrap(trashedURL)
        XCTAssertTrue(fm.fileExists(atPath: moved.path))
    }

    func testRepairActionSummariesAndRunner() {
        let metal = RepairAction.downloadMetalToolchain
        XCTAssertTrue(metal.isAutomated)
        XCTAssertEqual(metal.commandSummary, "xcodebuild -downloadComponent MetalToolchain")

        let brew = RepairAction.brewInstall(brewPath: "/opt/homebrew/bin/brew", formulas: ["xcodegen", "zstd"])
        XCTAssertTrue(brew.isAutomated)
        XCTAssertEqual(brew.commandSummary, "brew install xcodegen zstd")

        let pip = RepairAction.pipInstall(
            pythonPath: "/opt/homebrew/bin/python3",
            packages: ["fonttools", "nsz", "zbic"],
            breakSystemPackages: true
        )
        XCTAssertTrue(pip.isAutomated)
        XCTAssertEqual(pip.commandSummary, "/opt/homebrew/bin/python3 -m pip install --break-system-packages fonttools nsz zbic")

        let link = RepairAction.openURL(URL(string: "https://brew.sh")!, label: "Get Homebrew")
        XCTAssertFalse(link.isAutomated)
    }

    func testAutoDetectProdKeysFindsStandardAndVolumeLocations() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-keys-test-\(UUID().uuidString)", isDirectory: true)
        let fakeHome = tmp.appendingPathComponent("home", isDirectory: true)
        let fakeVols = tmp.appendingPathComponent("volumes", isDirectory: true)
        try FileManager.default.createDirectory(at: fakeHome, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: fakeVols, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        XCTAssertNil(RepoLocator.autoDetectProdKeys(savedPath: nil, homeDirectory: fakeHome, volumesDirectory: fakeVols))

        // Finds prod.keys on an external volume
        let extKeysDir = fakeVols.appendingPathComponent("SwitchDrive/keys", isDirectory: true)
        try FileManager.default.createDirectory(at: extKeysDir, withIntermediateDirectories: true)
        let volKeys = extKeysDir.appendingPathComponent("prod.keys")
        try Data("placeholder".utf8).write(to: volKeys)
        XCTAssertEqual(
            RepoLocator.autoDetectProdKeys(savedPath: nil, homeDirectory: fakeHome, volumesDirectory: fakeVols),
            volKeys.standardizedFileURL.path
        )

        // Prefers Ryujinx/standard home location over external volumes
        let ryuDir = fakeHome.appendingPathComponent("Library/Application Support/Ryujinx/system", isDirectory: true)
        try FileManager.default.createDirectory(at: ryuDir, withIntermediateDirectories: true)
        let ryuKeys = ryuDir.appendingPathComponent("prod.keys")
        try Data("placeholder".utf8).write(to: ryuKeys)
        XCTAssertEqual(
            RepoLocator.autoDetectProdKeys(savedPath: nil, homeDirectory: fakeHome, volumesDirectory: fakeVols),
            ryuKeys.standardizedFileURL.path
        )

        // Saved path wins when readable
        let customKeys = tmp.appendingPathComponent("custom.keys")
        try Data("placeholder".utf8).write(to: customKeys)
        XCTAssertEqual(
            RepoLocator.autoDetectProdKeys(savedPath: customKeys.path, homeDirectory: fakeHome, volumesDirectory: fakeVols),
            customKeys.standardizedFileURL.path
        )

        // A saved directory (e.g. ~/.switch) resolves to prod.keys inside it, never the directory itself
        let switchDir = fakeHome.appendingPathComponent(".switch", isDirectory: true)
        try FileManager.default.createDirectory(at: switchDir, withIntermediateDirectories: true)
        let switchKeys = switchDir.appendingPathComponent("prod.keys")
        try Data("placeholder".utf8).write(to: switchKeys)
        XCTAssertEqual(
            RepoLocator.autoDetectProdKeys(savedPath: switchDir.path, homeDirectory: fakeHome, volumesDirectory: fakeVols),
            switchKeys.standardizedFileURL.path
        )
    }

    func testGameBundleReadsBuildIDsFromFixups() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("nxnative-buildid-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let appURL = tmp.appendingPathComponent("BuildIDGame.app", isDirectory: true)
        let contents = appURL.appendingPathComponent("Contents", isDirectory: true)
        let dmDir = contents.appendingPathComponent("Resources/dm", isDirectory: true)
        try FileManager.default.createDirectory(at: dmDir, withIntermediateDirectories: true)

        let plist: [String: Any] = [
            "CFBundleName": "Build ID Test",
            "CFBundleIdentifier": "org.nxnative.010015100b514000",
            "CFBundleShortVersionString": "1.3.0",
            "CFBundleExecutable": "nxnative",
            "DMTitleID": "010015100B514000"
        ]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))

        // Without main.fixups.tsv: unknown build ID
        let beforeFixups = try XCTUnwrap(GameBundle.inspect(appURL: appURL))
        XCTAssertNil(beforeFixups.buildID)
        XCTAssertTrue(beforeFixups.programBuildIDs.isEmpty)
        XCTAssertFalse(beforeFixups.matchesCheatBuildID("B424BE150A8E7D78"))

        // Single-program main.fixups.tsv (32-hex lowercase -> 16-hex uppercase)
        let mainFixups = dmDir.appendingPathComponent("main.fixups.tsv")
        try """
        # PATCH_OFF\t0x1000
        # TEXT_END\t0x20000
        # BUILD_ID\tb424be150a8e7d781122334455667788
        """.write(to: mainFixups, atomically: true, encoding: .utf8)

        let single = try XCTUnwrap(GameBundle.inspect(appURL: appURL))
        XCTAssertEqual(single.buildID, "B424BE150A8E7D78")
        XCTAssertEqual(single.programBuildIDs, ["B424BE150A8E7D78"])
        XCTAssertTrue(single.matchesCheatBuildID("b424be150a8e7d78"))
        XCTAssertTrue(single.matchesCheatBuildID("B424BE150A8E7D78"))
        XCTAssertFalse(single.matchesCheatBuildID("AAAAAAAAAAAAAAAA"))

        // Multi-program p1 / p2 sub-programs (ordered numerically, deduplicated)
        let p2Dir = dmDir.appendingPathComponent("p2", isDirectory: true)
        let p1Dir = dmDir.appendingPathComponent("p1", isDirectory: true)
        try FileManager.default.createDirectory(at: p2Dir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: p1Dir, withIntermediateDirectories: true)
        try "# BUILD_ID\t1111222233334444abcdef0123456789\n".write(
            to: p1Dir.appendingPathComponent("main.fixups.tsv"), atomically: true, encoding: .utf8
        )
        try "# BUILD_ID\taaaabbbbccccdddd0000000000000000\n".write(
            to: p2Dir.appendingPathComponent("main.fixups.tsv"), atomically: true, encoding: .utf8
        )

        let multi = try XCTUnwrap(GameBundle.inspect(appURL: appURL))
        XCTAssertEqual(multi.buildID, "B424BE150A8E7D78")
        XCTAssertEqual(multi.programBuildIDs, ["B424BE150A8E7D78", "1111222233334444", "AAAABBBBCCCCDDDD"])
        XCTAssertTrue(multi.matchesCheatBuildID("1111222233334444"))
        XCTAssertTrue(multi.matchesCheatBuildID("aaaabbbbccccdddd"))

        // Invalid or short BUILD_ID values are rejected
        let badFixups = tmp.appendingPathComponent("bad.fixups.tsv")
        try "# BUILD_ID\tshort\n".write(to: badFixups, atomically: true, encoding: .utf8)
        XCTAssertNil(GameBundle.readBuildID(from: badFixups))
        try "# BUILD_ID\tZZZZZZZZZZZZZZZZ0000000000000000\n".write(to: badFixups, atomically: true, encoding: .utf8)
        XCTAssertNil(GameBundle.readBuildID(from: badFixups))
    }

    func testCheatsDuplicateMatchingMatchesHostContract() {
        let duplicateText = """
        [X]
        04000000 00123460 00000001

        [X]
        04000000 00123464 00000002

        [Other]
        04000000 00123468 00000003
        """

        // Single plain "X" enables only the first entry (host t_cheats.c contract)
        let firstOnly = CheatsStore.parseCheatText(duplicateText, enabledKeys: ["X"])
        XCTAssertEqual(firstOnly.map(\.enabled), [true, false, false])

        // Explicit "X #2" enables only the second entry
        let secondOnly = CheatsStore.parseCheatText(duplicateText, enabledKeys: ["X #2"])
        XCTAssertEqual(secondOnly.map(\.enabled), [false, true, false])

        // Two legacy plain "X" lines enable both
        let both = CheatsStore.parseCheatText(duplicateText, enabledKeys: ["X", "X"])
        XCTAssertEqual(both.map(\.enabled), [true, true, false])

        // Toggling an unrelated entry preserves only the first "X"
        let rewrittenKeys = firstOnly.filter { $0.kind == .cheat && $0.enabled }.map(\.id) + ["Other"]
        let afterToggle = CheatsStore.parseCheatText(duplicateText, enabledKeys: rewrittenKeys)
        XCTAssertEqual(afterToggle.map(\.enabled), [true, false, true])

        // Masters and labels are never consumed by plain-name matching
        let withLabelAndMaster = """
        {X}
        04000000 00123450 00000001

        [Y]

        [X]
        04000000 00123460 00000002

        [Y]
        04000000 00123464 00000003
        """
        let matched = CheatsStore.parseCheatText(withLabelAndMaster, enabledKeys: ["X", "Y"])
        XCTAssertEqual(matched.map(\.kind), [.master, .label, .cheat, .cheat])
        XCTAssertEqual(matched.map(\.enabled), [true, false, true, true])
    }

    func testCheatsNestedStateLocationPrecedenceAndEffectiveRoot() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("nxnative-cheats-root-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        let tid = "010015100B514000"
        let bid = "B424BE150A8E7D78"

        // Nested Atmosphère definition reads/writes <root>/<BUILD_ID>.enabled
        let nestedDir = tmp.appendingPathComponent("atmosphere/contents/\(tid)/cheats", isDirectory: true)
        try fm.createDirectory(at: nestedDir, withIntermediateDirectories: true)
        let nestedTxt = nestedDir.appendingPathComponent("\(bid.lowercased()).txt")
        try "[One]\n04000000 00123460 00000001\n\n[Two]\n04000000 00123464 00000002\n"
            .write(to: nestedTxt, atomically: true, encoding: .utf8)
        let rootEnabled = tmp.appendingPathComponent("\(bid).enabled")
        try "Two\n".write(to: rootEnabled, atomically: true, encoding: .utf8)

        let nestedOverview = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: tid)
        XCTAssertEqual(nestedOverview.buildFiles.count, 1)
        let nestedBuild = try XCTUnwrap(nestedOverview.buildFiles.first)
        XCTAssertEqual(nestedBuild.enabledFileURL.standardizedFileURL, rootEnabled.standardizedFileURL)
        XCTAssertEqual(nestedBuild.entries.map(\.enabled), [false, true])

        // Flat definition wins over nested duplicate for the same build ID
        let flatTxt = tmp.appendingPathComponent("\(bid).txt")
        try "[FlatCheat]\n04000000 00123460 00000001\n".write(to: flatTxt, atomically: true, encoding: .utf8)
        let flatWins = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: tid)
        XCTAssertEqual(flatWins.buildFiles.count, 1)
        XCTAssertEqual(flatWins.buildFiles[0].fileURL.standardizedFileURL, flatTxt.standardizedFileURL)
        XCTAssertEqual(flatWins.buildFiles[0].entries.map(\.displayName), ["FlatCheat"])

        // Effective cheats root resolution: DM_CHEATS > DM_ROOT/cheats > default, relative to Application Support
        let appSupport = tmp.appendingPathComponent("AppSupport/\(tid)", isDirectory: true)
        let defaultCheats = appSupport.appendingPathComponent("cheats", isDirectory: true)
        let playerEnv = appSupport.appendingPathComponent("env.txt")
        let bundleEnv = tmp.appendingPathComponent("bundle/env.txt")
        try fm.createDirectory(at: appSupport, withIntermediateDirectories: true)
        try fm.createDirectory(at: bundleEnv.deletingLastPathComponent(), withIntermediateDirectories: true)

        XCTAssertEqual(
            CheatsStore.resolveCheatsFolder(
                defaultCheatsURL: defaultCheats,
                applicationSupportURL: appSupport,
                playerEnvURL: playerEnv,
                bundleEnvURL: bundleEnv,
                environment: [:]
            ),
            defaultCheats.standardizedFileURL
        )

        try "DM_CHEATS=rel/cheats\n".write(to: bundleEnv, atomically: true, encoding: .utf8)
        XCTAssertEqual(
            CheatsStore.resolveCheatsFolder(
                defaultCheatsURL: defaultCheats,
                applicationSupportURL: appSupport,
                playerEnvURL: playerEnv,
                bundleEnvURL: bundleEnv,
                environment: ["DM_ROOT": "/custom/root"]
            ),
            appSupport.appendingPathComponent("rel/cheats", isDirectory: true).standardizedFileURL
        )

        // Empty DM_CHEATS= in player env.txt overrides bundle DM_CHEATS and falls through to DM_ROOT/cheats
        try "DM_CHEATS=\n".write(to: playerEnv, atomically: true, encoding: .utf8)
        XCTAssertEqual(
            CheatsStore.resolveCheatsFolder(
                defaultCheatsURL: defaultCheats,
                applicationSupportURL: appSupport,
                playerEnvURL: playerEnv,
                bundleEnvURL: bundleEnv,
                environment: ["DM_ROOT": "altroot"]
            ),
            appSupport.appendingPathComponent("altroot/cheats", isDirectory: true).standardizedFileURL
        )

        // Inherited DM_CHEATS wins over env files
        XCTAssertEqual(
            CheatsStore.resolveCheatsFolder(
                defaultCheatsURL: defaultCheats,
                applicationSupportURL: appSupport,
                playerEnvURL: playerEnv,
                bundleEnvURL: bundleEnv,
                environment: ["DM_CHEATS": "/abs/cheats"]
            ),
            URL(fileURLWithPath: "/abs/cheats", isDirectory: true).standardizedFileURL
        )
    }

    /// The game page stays open while the game runs. The host rewrites `<build ID>.enabled` on every toggle in the game
    /// (docs/frontends.md, "Cheats"), so a click on the page may change only its own cheat.
    func testCheatClickKeepsWhatTheGameChangedSinceThePageLoaded() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("nxnative-cheats-page-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        let tid = "010015100B514000", bid = "B424BE150A8E7D78"
        let cheatFile = tmp.appendingPathComponent("\(bid).txt")
        let enabledFile = tmp.appendingPathComponent("\(bid).enabled")
        let code = "04000000 00123460 00000001\n"
        try ["Max HP", "Infinite Ammo", "Moon Jump", "Moon Jump"].map { "[\($0)]\n\(code)" }.joined(separator: "\n")
            .write(to: cheatFile, atomically: true, encoding: .utf8)

        // The page opens with nothing on; then two cheats are turned on in the game
        let page = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: tid)
        try CheatsStore.writeEnabledKeys(["Max HP", "Infinite Ammo"], to: enabledFile)
        try CheatsStore.setCheat("Moon Jump #2", enabled: true, buildID: bid, in: page)
        XCTAssertEqual(CheatsStore.readEnabledFile(at: enabledFile), ["Max HP", "Infinite Ammo", "Moon Jump #2"])

        // The page shows those three; then the game turns all but one off
        let later = CheatsStore.loadOverview(cheatsFolder: tmp, titleID: tid)
        try CheatsStore.writeEnabledKeys(["Infinite Ammo"], to: enabledFile)
        try CheatsStore.setCheat("Moon Jump #2", enabled: false, buildID: bid, in: later)
        XCTAssertEqual(CheatsStore.readEnabledFile(at: enabledFile), ["Infinite Ammo"])

        // The cheat file was replaced, then removed: a click on a cheat it no longer has writes nothing
        try "[Infinite Ammo]\n\(code)".write(to: cheatFile, atomically: true, encoding: .utf8)
        try CheatsStore.setCheat("Max HP", enabled: true, buildID: bid, in: later)
        try fm.removeItem(at: cheatFile)
        try CheatsStore.setCheat("Infinite Ammo", enabled: false, buildID: bid, in: later)
        XCTAssertEqual(CheatsStore.readEnabledFile(at: enabledFile), ["Infinite Ammo"])
    }

    func testCheatImportPreservesActiveAndBackupOnFailureAndSelfImport() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("nxnative-cheat-import-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: tmp) }
        let cheatsDir = tmp.appendingPathComponent("cheats", isDirectory: true)
        let incomingDir = tmp.appendingPathComponent("incoming", isDirectory: true)
        try fm.createDirectory(at: incomingDir, withIntermediateDirectories: true)

        let firstSource = incomingDir.appendingPathComponent("B424BE150A8E7D78.txt")
        try "v1".write(to: firstSource, atomically: true, encoding: .utf8)

        // 1. First installation
        let installed = try CheatsStore.importCheatFile(from: firstSource, into: cheatsDir)
        let backup = cheatsDir.appendingPathComponent("B424BE150A8E7D78.txt.bak")
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v1")
        XCTAssertFalse(fm.fileExists(atPath: backup.path))

        // 2. Valid replacement moves v1 to .bak and installs v2
        let secondSource = incomingDir.appendingPathComponent("v2.txt")
        try "v2".write(to: secondSource, atomically: true, encoding: .utf8)
        _ = try CheatsStore.importCheatFile(from: secondSource, into: cheatsDir, buildIDOverride: "B424BE150A8E7D78")
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v2")
        XCTAssertEqual(try String(contentsOf: backup, encoding: .utf8), "v1")

        // 3. Self-import (direct and via symlink) is a no-op; active and backup remain intact
        _ = try CheatsStore.importCheatFile(from: installed, into: cheatsDir)
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v2")
        XCTAssertEqual(try String(contentsOf: backup, encoding: .utf8), "v1")

        let symlink = incomingDir.appendingPathComponent("B424BE150A8E7D78.txt.link")
        try fm.createSymbolicLink(at: symlink, withDestinationURL: installed)
        _ = try CheatsStore.importCheatFile(from: symlink, into: cheatsDir, buildIDOverride: "B424BE150A8E7D78")
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v2")
        XCTAssertEqual(try String(contentsOf: backup, encoding: .utf8), "v1")

        // 4. Missing source throws without removing active copy or older backup
        let missing = incomingDir.appendingPathComponent("B424BE150A8E7D78.missing.txt")
        XCTAssertThrowsError(try CheatsStore.importCheatFile(from: missing, into: cheatsDir, buildIDOverride: "B424BE150A8E7D78"))
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v2")
        XCTAssertEqual(try String(contentsOf: backup, encoding: .utf8), "v1")

        // 5. Restoring from .bak works cleanly (v1 active, v2 becomes .bak)
        _ = try CheatsStore.importCheatFile(from: backup, into: cheatsDir, buildIDOverride: "B424BE150A8E7D78")
        XCTAssertEqual(try String(contentsOf: installed, encoding: .utf8), "v1")
        XCTAssertEqual(try String(contentsOf: backup, encoding: .utf8), "v2")
    }

    func testLogSnapshotFilteredTextFastPathAndFilters() {
        let content = "line 1\n[RED] error alpha\nline 3\n[RED] Error Beta\n"
        let snap = LogSnapshot(
            fileURL: URL(fileURLWithPath: "/tmp/test.log"),
            exists: true,
            content: content,
            redLines: ["[RED] error alpha", "[RED] Error Beta"],
            fileSize: Int64(content.utf8.count),
            modifiedAt: nil
        )
        XCTAssertEqual(snap.filteredText(redOnly: false, search: ""), content)
        XCTAssertEqual(snap.filteredText(redOnly: true, search: ""), "[RED] error alpha\n[RED] Error Beta")
        XCTAssertEqual(snap.filteredText(redOnly: false, search: "beta"), "[RED] Error Beta")
        XCTAssertEqual(snap.filteredText(redOnly: true, search: "alpha"), "[RED] error alpha")
    }
}
