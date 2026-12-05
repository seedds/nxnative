import AppKit
import Foundation
import NxNativeCore
import Observation

public struct BuildStageRecord: Identifiable, Equatable {
    public let id = UUID()
    public let k: Int
    public let name: String
    public let ok: Bool
    public let warn: Bool
    public let summary: String
    public let elapsedSeconds: Double
}

public struct BuildLogLine: Identifiable, Equatable {
    public let id = UUID()
    public let timestamp: Date
    public let text: String
    public let isError: Bool
    public let isStderr: Bool
}

@MainActor
@Observable
public final class AppState {
    // Active sheets / panels
    public var selectedGameForSheet: GameBundle?
    public var showingSettingsSheet = false
    public var showEnvironmentPanel = false

    // Configuration (persisted in UserDefaults)
    public var repoRootPath: String {
        didSet { defaults.set(repoRootPath, forKey: Keys.repoRoot) }
    }
    public var pythonPath: String {
        didSet { defaults.set(pythonPath, forKey: Keys.pythonPath) }
    }
    public var defaultKeysPath: String {
        didSet { defaults.set(defaultKeysPath, forKey: Keys.defaultKeys) }
    }
    public var libraryFolders: [String] {
        didSet { defaults.set(libraryFolders, forKey: Keys.libraryFolders) }
    }
    public var pinnedAppPaths: [String] {
        didSet { defaults.set(pinnedAppPaths, forKey: Keys.pinnedApps) }
    }
    public var globalCloudSavesFolder: String {
        didSet { defaults.set(globalCloudSavesFolder, forKey: Keys.globalCloudFolder) }
    }

    // Library & Running Sessions
    public var games: [GameBundle] = []
    public var runningGameIDs: Set<String> = []
    public var lastSessionResults: [String: GameSessionResult] = [:]
    public var launchErrorMessage: String?

    // Builder State
    public var buildConfig = BuildJobConfig()
    public var isBuilding = false
    public var buildStageIndex = 0
    public var buildStageTotal = 0
    public var buildStageName = ""
    public var buildStepName = ""
    public var buildFraction: Double?
    public var buildDone: Double = 0
    public var buildTotal: Double = 0
    public var buildUnit = ""
    public var buildNote = ""
    public var buildETASeconds: Double?
    public var buildElapsedSeconds: Double = 0
    public var buildDetectedGame: BuildEvent.GameInfo?
    public var buildDetectedIcon: NSImage?
    public var buildStages: [BuildStageRecord] = []
    public var buildLogs: [BuildLogLine] = []
    public var buildExitStatus: BuildExitStatus?

    // Environment Check & Repair
    public var healthChecks: [ToolCheckItem] = []
    public var isCheckingHealth = false
    public var isRepairing = false
    public var repairLogs: [String] = []
    public var repairSummary: String?
    public var repairSucceeded: Bool?

    private let defaults = UserDefaults.standard
    private let gameLauncher = GameLauncher()
    private let buildRunner = BuildRunner()
    private let repairRunner = EnvironmentRepairRunner()

    private enum Keys {
        static let repoRoot = "gui.repoRoot"
        static let pythonPath = "gui.pythonPath"
        static let defaultKeys = "gui.defaultKeys"
        static let libraryFolders = "gui.libraryFolders"
        static let pinnedApps = "gui.pinnedApps"
        static let globalCloudFolder = "gui.globalCloudFolder"
    }

    public init() {
        let savedRepo = UserDefaults.standard.string(forKey: Keys.repoRoot)
        let detectedRepo = RepoLocator.autoDetectRepoRoot(savedPath: savedRepo)
        self.repoRootPath = detectedRepo?.path ?? savedRepo ?? ""

        let savedPy = UserDefaults.standard.string(forKey: Keys.pythonPath)
        self.pythonPath = RepoLocator.autoDetectPython(savedPath: savedPy)

        let savedKeys = UserDefaults.standard.string(forKey: Keys.defaultKeys) ?? ""
        let resolvedKeys = RepoLocator.autoDetectProdKeys(savedPath: savedKeys.isEmpty ? nil : savedKeys) ?? savedKeys
        self.defaultKeysPath = resolvedKeys

        let defaultFolders = [
            FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications").path,
            "/Applications"
        ]
        self.libraryFolders = UserDefaults.standard.stringArray(forKey: Keys.libraryFolders) ?? defaultFolders
        self.pinnedAppPaths = UserDefaults.standard.stringArray(forKey: Keys.pinnedApps) ?? []
        self.globalCloudSavesFolder = UserDefaults.standard.string(forKey: Keys.globalCloudFolder) ?? ""

        self.buildConfig.keysPath = resolvedKeys
        if savedKeys.isEmpty && !resolvedKeys.isEmpty {
            UserDefaults.standard.set(resolvedKeys, forKey: Keys.defaultKeys)
        }
        refreshLibrary()
        runHealthCheck()
    }

    public var repoRootURL: URL? {
        guard !repoRootPath.isEmpty else { return nil }
        let url = URL(fileURLWithPath: repoRootPath)
        return RepoLocator.isValidRepoRoot(url) ? url : nil
    }

    public var environmentIssueCount: Int {
        healthChecks.filter { !$0.isOK }.count
    }

    public var automatedRepairActions: [RepairAction] {
        healthChecks.compactMap { item in
            guard !item.isOK, let action = item.repairAction, action.isAutomated else { return nil }
            return action
        }
    }

    // MARK: - Library Management

    public func refreshLibrary() {
        let urls = (libraryFolders + pinnedAppPaths)
            .filter { !$0.isEmpty }
            .map { URL(fileURLWithPath: $0) }
        games = GameBundle.discover(in: urls)
    }

    @discardableResult
    public func addAppBundle(at url: URL) -> Bool {
        guard let bundle = GameBundle.inspect(appURL: url) else { return false }
        if !pinnedAppPaths.contains(bundle.id) {
            pinnedAppPaths.append(bundle.id)
        }
        refreshLibrary()
        return true
    }

    public func addLibraryFolder(_ url: URL) {
        let path = url.standardizedFileURL.path
        if !libraryFolders.contains(path) {
            libraryFolders.append(path)
            refreshLibrary()
        }
    }

    public func removeLibraryFolder(_ path: String) {
        libraryFolders.removeAll { $0 == path }
        refreshLibrary()
    }

    public func removePinnedApp(_ game: GameBundle) {
        pinnedAppPaths.removeAll { $0 == game.id }
        refreshLibrary()
    }

    // MARK: - Launching Games

    public func launchGame(_ game: GameBundle, showNativeLauncher: Bool = false) {
        guard !runningGameIDs.contains(game.id) else { return }
        launchErrorMessage = nil
        let options = LaunchOptions(skipNativeLauncher: !showNativeLauncher)
        do {
            try gameLauncher.launch(game: game, options: options) { [weak self] result in
                Task { @MainActor in
                    self?.runningGameIDs.remove(result.gameID)
                    self?.lastSessionResults[result.gameID] = result
                }
            }
            runningGameIDs.insert(game.id)
        } catch {
            launchErrorMessage = error.localizedDescription
        }
    }

    public func stopGame(_ game: GameBundle) {
        gameLauncher.stop(gameID: game.id)
    }

    // MARK: - Building Games

    public func startBuild() {
        guard !isBuilding else { return }
        guard let repoURL = repoRootURL else {
            buildExitStatus = .failed(code: 1, lastError: "Select a valid nxnative repository folder in Settings first.")
            return
        }

        let errors = buildConfig.validationErrors(repoRoot: repoURL, pythonExecutable: pythonPath)
        if !errors.isEmpty {
            buildExitStatus = .invalidArguments(code: 2)
            buildLogs = errors.map { BuildLogLine(timestamp: Date(), text: $0, isError: true, isStderr: true) }
            return
        }

        if !buildConfig.keysPath.isEmpty && defaultKeysPath.isEmpty {
            defaultKeysPath = buildConfig.keysPath
        }

        isBuilding = true
        buildStageIndex = 0
        buildStageTotal = 0
        buildStageName = "Starting build…"
        buildStepName = ""
        buildFraction = nil
        buildDone = 0
        buildTotal = 0
        buildUnit = ""
        buildNote = ""
        buildETASeconds = nil
        buildElapsedSeconds = 0
        buildDetectedGame = nil
        buildDetectedIcon = nil
        buildStages = []
        buildLogs = []
        buildExitStatus = nil

        let callbacks = BuildRunner.Callbacks(
            onEvent: { [weak self] event in
                Task { @MainActor in
                    self?.handleBuildEvent(event)
                }
            },
            onStderrLine: { [weak self] line in
                Task { @MainActor in
                    self?.appendBuildLog(line, isError: line.contains("[RED]") || line.lowercased().contains("error"), isStderr: true)
                }
            },
            onRawStdoutLine: { [weak self] line in
                Task { @MainActor in
                    self?.appendBuildLog(line, isError: line.hasPrefix("[RED] "), isStderr: false)
                }
            },
            onComplete: { [weak self] status in
                Task { @MainActor in
                    self?.handleBuildCompletion(status)
                }
            }
        )

        do {
            try buildRunner.start(
                pythonExecutable: pythonPath,
                repoRoot: repoURL,
                config: buildConfig,
                callbacks: callbacks
            )
        } catch {
            isBuilding = false
            buildExitStatus = .failed(code: 1, lastError: error.localizedDescription)
            appendBuildLog(error.localizedDescription, isError: true, isStderr: true)
        }
    }

    public func cancelBuild() {
        guard isBuilding else { return }
        appendBuildLog("Cancelling build (sending SIGTERM)…", isError: false, isStderr: false)
        buildRunner.cancel()
    }

    private func handleBuildEvent(_ event: BuildEvent) {
        switch event {
        case .stage(let info):
            buildStageIndex = info.k
            buildStageTotal = info.n
            buildStageName = info.name
            buildStepName = info.step
            buildFraction = nil
            buildDone = 0
            buildTotal = 0
            buildNote = ""
            buildETASeconds = nil
        case .step(let info):
            buildStageIndex = info.k
            buildStageName = info.name
            buildStepName = info.step
            buildFraction = nil
            buildDone = 0
            buildTotal = 0
            buildNote = ""
            buildETASeconds = nil
        case .progress(let info):
            buildStageIndex = info.k
            buildStageName = info.name
            buildStepName = info.step
            buildDone = info.done
            buildTotal = info.total
            buildUnit = info.unit
            buildNote = info.note
            buildFraction = info.fraction
            buildETASeconds = info.etaSeconds
            buildElapsedSeconds = info.elapsedSeconds
        case .stageEnd(let info):
            buildStages.append(BuildStageRecord(
                k: info.k,
                name: info.name,
                ok: info.ok,
                warn: info.warn,
                summary: info.summary,
                elapsedSeconds: info.elapsedSeconds
            ))
        case .shadersStale(let info):
            let msg = "Rebuilding \(info.count) shader libraries (\(info.reason): \(info.oldValue) → \(info.newValue))"
            appendBuildLog(msg, isError: false, isStderr: false)
        case .game(let info):
            buildDetectedGame = info
            if let iconPath = info.iconPath, let image = NSImage(contentsOfFile: iconPath) {
                buildDetectedIcon = image
            }
        case .say(let info):
            appendBuildLog(info.message, isError: info.isError, isStderr: false)
        case .unknown:
            break
        }
    }

    private func handleBuildCompletion(_ status: BuildExitStatus) {
        isBuilding = false
        buildExitStatus = status
        if status.isSuccess {
            buildFraction = 1.0
            if let outPath = buildDetectedGame?.outPath {
                let outURL = URL(fileURLWithPath: outPath)
                if outURL.pathExtension.lowercased() == "app" {
                    _ = addAppBundle(at: outURL)
                }
            }
        }
    }

    private func appendBuildLog(_ text: String, isError: Bool, isStderr: Bool) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        buildLogs.append(BuildLogLine(timestamp: Date(), text: trimmed, isError: isError, isStderr: isStderr))
        if buildLogs.count > 2000 {
            buildLogs.removeFirst(buildLogs.count - 2000)
        }
    }

    // MARK: - Environment Check & Repair

    public func runHealthCheck() {
        guard !isCheckingHealth else { return }
        isCheckingHealth = true
        let repo = repoRootURL
        let py = pythonPath
        Task.detached(priority: .userInitiated) {
            let results = RepoLocator.runHealthCheck(repoRoot: repo, pythonExecutable: py)
            await MainActor.run {
                self.healthChecks = results
                self.isCheckingHealth = false
                if results.contains(where: { !$0.isOK }) {
                    self.showEnvironmentPanel = true
                }
            }
        }
    }

    public func performRepair(_ actions: [RepairAction]) {
        guard !isRepairing else { return }
        let automated = actions.filter(\.isAutomated)
        if automated.isEmpty {
            if case .openURL(let url, _)? = actions.first {
                NSWorkspace.shared.open(url)
            }
            return
        }

        isRepairing = true
        showEnvironmentPanel = true
        repairLogs = []
        repairSummary = nil
        repairSucceeded = nil

        repairRunner.run(
            actions: automated,
            onLine: { [weak self] line in
                Task { @MainActor in
                    self?.repairLogs.append(line)
                    if (self?.repairLogs.count ?? 0) > 1000 {
                        self?.repairLogs.removeFirst(100)
                    }
                }
            },
            onComplete: { [weak self] ok, summary in
                Task { @MainActor in
                    self?.isRepairing = false
                    self?.repairSucceeded = ok
                    self?.repairSummary = summary
                    self?.runHealthCheck()
                }
            }
        )
    }

    public func repairAll() {
        performRepair(automatedRepairActions)
    }

    public func cancelRepair() {
        guard isRepairing else { return }
        repairLogs.append("Cancelling repair…")
        repairRunner.cancel()
    }

    public func applyGlobalCloudSavesToAllGames() {
        for game in games {
            game.preferences.cloudSavesFolder = globalCloudSavesFolder
        }
    }
}
