import AppKit
import NxNativeCore
import SwiftUI
import UniformTypeIdentifiers

struct GameDetailView: View {
    @Bindable var state: AppState
    let game: GameBundle
    let onBack: () -> Void

    enum DetailTab: String, CaseIterable, Identifiable {
        case settings = "Settings"
        case cheats = "Cheats"
        case saves = "Saves & Data"
        case logs = "Logs"
        var id: String { rawValue }
    }

    @State private var selectedTab: DetailTab = .settings
    @State private var settingsFile: LauncherSettingsFile?
    @State private var settingValues: [String: String] = [:]
    @State private var envOverrides: [String: String] = [:]
    @State private var showAdvancedSettings = false

    @State private var cloudSavesFolder = SavedField()
    @State private var selectedUserSlot = 1
    @State private var lanPeers = SavedField()
    @State private var keyMap = SavedField()
    @State private var padMap = SavedField()
    @State private var playerEnvText = SavedField()
    @State private var envSaveFeedback: String?

    @State private var cheatsOverview: CheatsOverview?
    @State private var cheatImportError: String?
    @State private var saveSummary: SaveSummary?
    @State private var backupMessage: String?

    @State private var logSnapshot: LogSnapshot?
    @State private var showingPreviousLog = false
    @State private var logRedOnly = false
    @State private var logSearch = ""
    @State private var missingSourcePath: String?
    @State private var showingTrashConfirmation = false
    @State private var prewarmUpload = true
    @State private var prewarmStatus: String?
    @State private var updatingPrewarm = false
    @State private var copiedBuildID: String?
    @State private var isHoveringArtwork = false

    private var currentGame: GameBundle {
        state.games.first(where: { $0.id == game.id }) ?? game
    }

    private var isRunning: Bool {
        state.runningGameIDs.contains(game.id)
    }

    private var isStopping: Bool {
        state.stoppingGameIDs.contains(game.id)
    }

    private var isChangingIcon: Bool {
        state.changingIconGameIDs.contains(game.id)
    }

    var body: some View {
        VStack(spacing: 0) {
            headerSection
            Divider()
            Picker("", selection: $selectedTab) {
                ForEach(DetailTab.allCases) { tab in
                    Text(tab.rawValue).tag(tab)
                }
            }
            .pickerStyle(.segmented)
            .padding(.horizontal, 20)
            .padding(.vertical, 10)
            Divider()

            Group {
                switch selectedTab {
                case .settings:
                    settingsTab
                case .cheats:
                    cheatsTab
                case .saves:
                    savesTab
                case .logs:
                    logsTab
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .onAppear { reloadAll() }
        .onChange(of: game.id) { _, _ in reloadAll() }
        // the game, its settings window and other apps write the same choices while this page is open
        .onChange(of: isRunning) { _, running in
            if !running { reloadSaved() }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            reloadSaved()
        }
        .alert("Saved source not found", isPresented: Binding(
            get: { missingSourcePath != nil },
            set: { if !$0 { missingSourcePath = nil } }
        )) {
            Button("Choose Source…") {
                missingSourcePath = nil
                if pickSourceAndRebuild() {
                    onBack()
                }
            }
            Button("Cancel", role: .cancel) { missingSourcePath = nil }
        } message: {
            Text("\(game.name)'s saved source path does not exist:\n\(missingSourcePath ?? "")\n\nConnect the drive or choose its new location.")
        }
        .alert("Could Not Import Cheat File", isPresented: Binding(
            get: { cheatImportError != nil },
            set: { if !$0 { cheatImportError = nil } }
        )) {
            Button("OK", role: .cancel) { cheatImportError = nil }
        } message: {
            Text(cheatImportError ?? "")
        }
        .alert("Unable to Change Icon", isPresented: Binding(
            get: { state.iconChangeError != nil },
            set: { if !$0 { state.iconChangeError = nil } }
        )) {
            Button("OK", role: .cancel) { state.iconChangeError = nil }
        } message: {
            Text(state.iconChangeError?.message ?? "")
        }
        .confirmationDialog("Move \(game.name) to Trash?", isPresented: $showingTrashConfirmation, titleVisibility: .visible) {
            Button("Move to Trash", role: .destructive) {
                onBack()
                state.trashGame(game)
            }
        } message: {
            Text("\(game.appURL.path)\n\nMoves the .app bundle to the Trash. Your saves, cheats, and settings in Application Support are kept.")
        }
        .onChange(of: selectedTab) { _, newTab in
            if newTab == .logs {
                reloadLog()
            }
        }
        .onChange(of: showingPreviousLog) { _, _ in
            if selectedTab == .logs {
                reloadLog()
            } else {
                logSnapshot = nil
            }
        }
    }

    // MARK: - Header

    private var headerSection: some View {
        HStack(spacing: 16) {
            Button {
                if let imageURL = pickGameIconImage(for: currentGame.name) {
                    state.changeIcon(of: currentGame, to: imageURL)
                }
            } label: {
                GameArtworkView(
                    iconURL: currentGame.iconURL,
                    iconModificationDate: currentGame.iconModificationDate,
                    revision: state.iconRevisions[currentGame.id] ?? 0,
                    size: 76
                )
                .overlay {
                    if isChangingIcon {
                        RoundedRectangle(cornerRadius: 76 * 0.18, style: .continuous)
                            .fill(.black.opacity(0.45))
                            .overlay { ProgressView().controlSize(.small).colorScheme(.dark) }
                    } else if isHoveringArtwork && state.canChangeIcon(currentGame) {
                        RoundedRectangle(cornerRadius: 76 * 0.18, style: .continuous)
                            .fill(.black.opacity(0.42))
                            .overlay {
                                Image(systemName: "photo.badge.plus")
                                    .font(.title3.weight(.semibold))
                                    .foregroundStyle(.white)
                            }
                    }
                }
            }
            .buttonStyle(.plain)
            .disabled(!state.canChangeIcon(currentGame))
            .onHover { isHoveringArtwork = $0 }
            .help("Change app icon…")

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Text(game.name)
                        .font(.title3.weight(.bold))
                        .lineLimit(2)
                    Text(game.isSwitch2 ? "Switch 2" : "Switch")
                        .font(.caption.weight(.semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(game.isSwitch2 ? Color.red.opacity(0.18) : Color.secondary.opacity(0.15), in: Capsule())
                        .foregroundStyle(game.isSwitch2 ? .red : .secondary)
                }

                HStack(spacing: 10) {
                    Text("v\(game.version)")
                    Text("·")
                    Text(game.titleID).textSelection(.enabled)
                    if let buildID = game.buildID {
                        Text("·")
                        HStack(spacing: 4) {
                            Text("build \(buildID)").textSelection(.enabled)
                            Button {
                                copyBuildID(buildID)
                            } label: {
                                Image(systemName: copiedBuildID == buildID ? "checkmark" : "doc.on.doc")
                            }
                            .buttonStyle(.plain)
                            .help(copiedBuildID == buildID ? "Copied" : "Copy build ID (\(buildID))")
                        }
                    }
                    if let chain = game.chain {
                        Text("·")
                        Text("chain \(chain)")
                    }
                    if let commit = game.commit {
                        Text("·")
                        Text(commit)
                    }
                }
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)

                if let freshness = state.freshness[game.id] {
                    FreshnessLine(freshness: freshness)
                }

                if let result = state.lastSessionResults[game.id] {
                    HStack(spacing: 6) {
                        Image(systemName: result.outcome == "quit" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(result.outcome == "quit" ? .green : .orange)
                        Text("Last session: \(result.humanSummary) (\(formatDuration(result.durationSeconds)))")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Spacer()

            HStack(spacing: 8) {
                if isRunning {
                    Button(role: .destructive) {
                        state.stopGame(game)
                    } label: {
                        Label(isStopping ? "Force Stop" : "Stop", systemImage: "stop.fill")
                    }
                    .buttonStyle(.borderedProminent)
                } else {
                    let rebuilding = state.isRebuilding(game)
                    let queued = state.isRebuildQueued(game)
                    Button {
                        state.launchGame(game, showNativeLauncher: false)
                    } label: {
                        Label("Play", systemImage: "play.fill")
                            .padding(.horizontal, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(rebuilding || isChangingIcon)

                    Button {
                        switch state.rebuild(game) {
                        case .queued:
                            onBack()   // the builder card shows the progress
                        case .running:
                            break
                        case .noSavedBuild:
                            if pickSourceAndRebuild() {
                                onBack()
                            }
                        case .missingInput(let path):
                            missingSourcePath = path
                        }
                    } label: {
                        Label(rebuilding ? "Rebuilding…" : queued ? "Rebuild (queued)" : state.isBuildBusy ? "Queue Rebuild" : "Rebuild",
                              systemImage: "hammer")
                    }
                    .tint(state.freshness[game.id]?.needsRebuild == true ? .orange : nil)
                    .disabled(rebuilding || queued || isChangingIcon)
                    .help(state.savedBuild(for: game).map { "Rebuild over this app with its saved build settings (input \($0.inputPath))" }
                          ?? "Choose this game's source folder or .nup file and rebuild over this app in place")

                    Menu {
                        Button("Launch with Native Settings Window") {
                            state.launchGame(game, showNativeLauncher: true)
                        }
                        .disabled(rebuilding || isChangingIcon)
                        Button(isChangingIcon ? "Changing Icon…" : "Change Icon…") {
                            if let imageURL = pickGameIconImage(for: currentGame.name) {
                                state.changeIcon(of: currentGame, to: imageURL)
                            }
                        }
                        .disabled(!state.canChangeIcon(currentGame))
                        Button("Reveal .app in Finder") {
                            NSWorkspace.shared.activateFileViewerSelecting([game.appURL])
                        }
                        Divider()
                        Button("Open Application Support Folder") {
                            openOrCreateDirectory(game.applicationSupportURL)
                        }
                        Button("Open Screenshots Folder") {
                            openOrCreateDirectory(game.albumURL)
                        }
                        Divider()
                        if state.canRemoveFromLibrary(game) {
                            Button("Remove from Library", role: .destructive) {
                                state.removePinnedApp(game)
                                onBack()
                            }
                        }
                        Button("Move .app to Trash…", role: .destructive) {
                            showingTrashConfirmation = true
                        }
                        .disabled(!state.canTrash(game))
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                }

                Button("Done", action: onBack)
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(18)
    }

    // MARK: - Settings Tab

    private var settingsTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if let file = settingsFile, !file.settings.isEmpty {
                    let basicSections = file.settings.orderedSections(basicOnly: true)
                    let advancedSections = file.settings.orderedSections(basicOnly: false)

                    HStack {
                        Text("Game Settings")
                            .font(.headline)
                        Spacer()
                        Button("Reset to Tested Defaults") {
                            game.preferences.resetToDefaults(
                                settings: file.settings,
                                fixedKeys: Set(envOverrides.keys)
                            )
                            reloadSettings()
                        }
                        .controlSize(.small)
                    }

                    ForEach(basicSections, id: \.self) { section in
                        settingsSectionBox(
                            title: section,
                            rows: file.settings.filter { $0.isBasic && $0.sectionTitle == section && $0.isVisible(given: settingValues) }
                        )
                    }

                    if !advancedSections.isEmpty {
                        DisclosureGroup("Advanced Settings", isExpanded: $showAdvancedSettings) {
                            VStack(alignment: .leading, spacing: 14) {
                                ForEach(advancedSections, id: \.self) { section in
                                    let rows = file.settings.filter { !$0.isBasic && $0.sectionTitle == section && $0.isVisible(given: settingValues) }
                                    if !rows.isEmpty {
                                        settingsSectionBox(title: section, rows: rows)
                                    }
                                }
                            }
                            .padding(.top, 8)
                        }
                        .font(.headline)
                    }
                } else {
                    GroupBox("Game Settings") {
                        Text("This app bundle does not include Contents/Resources/dm/launcher.json. It launches with its built-in defaults.")
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(6)
                    }
                }

                if game.supportsPrewarmManifest || game.supportsPrewarmUpload {
                    prewarmBox
                }

                // Account, Cloud Saves, Controls, LAN
                GroupBox("Account, Cloud Saves & Controls") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("Preselected User")
                                .frame(width: 150, alignment: .leading)
                            Picker("", selection: Binding(
                                get: { selectedUserSlot },
                                set: { selectedUserSlot = $0; game.preferences.selectedUserSlot = $0 }
                            )) {
                                ForEach(saveSummary?.users ?? [LocalUserProfile(slot: 1, nickname: "Player", saveDirURL: SaveAndLogInspector.resolveSaveURL(for: game))]) { user in
                                    Text("User \(user.slot): \(user.nickname)").tag(user.slot)
                                }
                            }
                            .labelsHidden()
                            .frame(maxWidth: 260)
                        }

                        Divider()

                        HStack {
                            Text("Cloud Saves Folder")
                                .frame(width: 150, alignment: .leading)
                            TextField("Off (or 'icloud' for iCloud Drive)", text: $cloudSavesFolder.text)
                                .textFieldStyle(.roundedBorder)
                                .onSubmit { cloudSavesFolder.save(to: game.preferences, \.cloudSavesFolder) }
                            Button("Choose…") {
                                pickCloudFolder()
                            }
                            Button("iCloud") {
                                setCloudFolder("icloud")
                            }
                            if !cloudSavesFolder.text.isEmpty {
                                Button("Clear") {
                                    setCloudFolder("")
                                }
                            }
                        }

                        Divider()

                        HStack {
                            Text("LAN Peers")
                                .frame(width: 150, alignment: .leading)
                            TextField("IPv4 addresses (comma or space separated)", text: $lanPeers.text)
                                .textFieldStyle(.roundedBorder)
                                .onSubmit { lanPeers.save(to: game.preferences, \.lanPeers) }
                        }

                        HStack {
                            Text("Controller Map")
                                .frame(width: 150, alignment: .leading)
                            TextField("e.g. A=B,B=A,X=Y,Y=X", text: $padMap.text)
                                .textFieldStyle(.roundedBorder)
                                .font(.body.monospaced())
                                .onSubmit { padMap.save(to: game.preferences, \.padMap) }
                        }

                        HStack {
                            Text("Keyboard Map")
                                .frame(width: 150, alignment: .leading)
                            TextField("DM_KEYMAP override", text: $keyMap.text)
                                .textFieldStyle(.roundedBorder)
                                .font(.body.monospaced())
                                .onSubmit { keyMap.save(to: game.preferences, \.keyMap) }
                        }

                        HStack {
                            Spacer()
                            Button("Save Preferences") {
                                cloudSavesFolder.save(to: game.preferences, \.cloudSavesFolder)
                                lanPeers.save(to: game.preferences, \.lanPeers)
                                padMap.save(to: game.preferences, \.padMap)
                                keyMap.save(to: game.preferences, \.keyMap)
                            }
                            .controlSize(.small)
                        }
                    }
                    .padding(8)
                }

                // Player env.txt editor
                GroupBox("Player Environment Overrides (env.txt)") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("One KEY=VALUE per line in ~/Library/Application Support/nxnative/\(game.titleID)/env.txt. Overrides saved choices above.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextEditor(text: $playerEnvText.text)
                            .font(.system(.body, design: .monospaced))
                            .frame(minHeight: 90, maxHeight: 150)
                            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color.primary.opacity(0.15)))
                        HStack {
                            if let envSaveFeedback {
                                Text(envSaveFeedback)
                                    .font(.caption)
                                    .foregroundStyle(.green)
                            }
                            Spacer()
                            Button("Save env.txt") {
                                savePlayerEnvFile()
                            }
                            .controlSize(.small)
                        }
                    }
                    .padding(8)
                }
            }
            .padding(20)
        }
    }

    @ViewBuilder
    private func settingsSectionBox(title: String, rows: [LauncherSetting]) -> some View {
        if !rows.isEmpty {
            GroupBox(title) {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(rows.enumerated()), id: \.element.id) { idx, setting in
                        if idx > 0 { Divider() }
                        settingRow(setting)
                    }
                }
                .padding(8)
            }
        }
    }

    @ViewBuilder
    private func settingRow(_ setting: LauncherSetting) -> some View {
        let isFixed = envOverrides[setting.env] != nil
        let currentValue = settingValues[setting.env] ?? setting.defaultValue
        let isHandheld = (settingValues["DM_OPMODE"] ?? "1") == "0"

        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(setting.label)
                        .font(.body.weight(.medium))
                    if isFixed {
                        Text("Set in env.txt")
                            .font(.caption2)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1)
                            .background(.orange.opacity(0.18), in: Capsule())
                            .foregroundStyle(.orange)
                    } else if !setting.isDefault(currentValue) {
                        Circle()
                            .fill(Color.accentColor)
                            .frame(width: 6, height: 6)
                            .help("Modified from tested default")
                    }
                }
                if !setting.note.isEmpty {
                    Text(setting.note)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            Spacer(minLength: 16)

            switch setting.kind {
            case "choice":
                Picker("", selection: Binding(
                    get: { currentValue },
                    set: { newVal in
                        settingValues[setting.env] = newVal
                        game.preferences.saveSetting(setting, value: newVal)
                    }
                )) {
                    ForEach(setting.choiceOptions, id: \.value) { opt in
                        Text(opt.label).tag(opt.value)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: 230)
                .disabled(isFixed)

            case "toggle":
                Toggle("", isOn: Binding(
                    get: { currentValue == setting.onValue },
                    set: { isOn in
                        let newVal = isOn ? setting.onValue : setting.offValue
                        settingValues[setting.env] = newVal
                        game.preferences.saveSetting(setting, value: newVal)
                    }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .disabled(isFixed)

            case "range":
                if let spec = setting.rangeSpec, let numeric = setting.validRangeValue(currentValue) {
                    HStack(spacing: 10) {
                        Text(setting.formattedRangeLabel(for: numeric, handheld: isHandheld))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(minWidth: 110, alignment: .trailing)
                        Slider(
                            value: Binding(
                                get: { numeric },
                                set: { newVal in
                                    let snapped = (newVal / spec.step).rounded() * spec.step
                                    let clamped = min(max(snapped, spec.bounds.lowerBound), spec.bounds.upperBound)
                                    let formatted = String(format: "%.2f", clamped)
                                    settingValues[setting.env] = formatted
                                    game.preferences.saveSetting(setting, value: formatted)
                                }
                            ),
                            in: spec.bounds,
                            step: spec.step
                        )
                        .frame(width: 160)
                        .disabled(isFixed)
                    }
                } else {
                    Text(currentValue)
                        .font(.body.monospaced())
                        .foregroundStyle(.secondary)
                }

            default:
                Text(currentValue)
                    .font(.body.monospaced())
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - Cheats Tab

    private var cheatsTab: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                if let overview = cheatsOverview {
                    Toggle("Cheats Enabled (Master Switch)", isOn: Binding(
                        get: { !overview.masterSwitchOff },
                        set: { enabled in
                            try? CheatsStore.setMasterSwitchOff(!enabled, cheatsFolder: overview.folderURL, titleID: game.titleID)
                            reloadCheats()
                        }
                    ))
                    .toggleStyle(.switch)
                }

                Spacer()

                Button {
                    importCheatFile()
                } label: {
                    Label("Import .txt…", systemImage: "square.and.arrow.down")
                }

                Button {
                    openOrCreateDirectory(effectiveCheatsFolder)
                } label: {
                    Label("Open Cheats Folder", systemImage: "folder")
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 14)

            if !game.programBuildIDs.isEmpty {
                HStack(spacing: 10) {
                    if game.programBuildIDs.count == 1, let buildID = game.buildID {
                        Text("This game: v\(game.version) · build \(buildID)")
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                        Spacer()
                        Button {
                            copyBuildID(buildID)
                        } label: {
                            Label(copiedBuildID == buildID ? "Copied" : "Copy Build ID",
                                  systemImage: copiedBuildID == buildID ? "checkmark" : "doc.on.doc")
                        }
                        .controlSize(.small)
                    } else {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("This game: v\(game.version) · \(game.programBuildIDs.count) programs")
                                .font(.callout.monospaced())
                            HStack(spacing: 8) {
                                ForEach(game.programBuildIDs, id: \.self) { bid in
                                    HStack(spacing: 4) {
                                        Text(bid)
                                            .font(.caption.monospaced())
                                            .textSelection(.enabled)
                                        Button {
                                            copyBuildID(bid)
                                        } label: {
                                            Image(systemName: copiedBuildID == bid ? "checkmark" : "doc.on.doc")
                                                .font(.caption)
                                        }
                                        .buttonStyle(.plain)
                                        .help(copiedBuildID == bid ? "Copied" : "Copy build ID (\(bid))")
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(.quaternary, in: Capsule())
                                }
                            }
                        }
                        Spacer()
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 20)
            }

            if cheatsOverview?.safeModeFlagPresent == true && !isRunning {   // a running game with cheats on has the flag too
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.shield.fill").foregroundStyle(.orange)
                    Text("Safe-mode flag detected from a previous crash with cheats active. The host will start with cheats off until restored in the in-game Cheats window.")
                        .font(.caption)
                }
                .padding(10)
                .background(.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 20)
            }

            if let overview = cheatsOverview, !overview.buildFiles.isEmpty {
                let sortedFiles = overview.buildFiles.sorted { lhs, rhs in
                    let lm = game.matchesCheatBuildID(lhs.buildID)
                    let rm = game.matchesCheatBuildID(rhs.buildID)
                    if lm != rm { return lm }
                    return lhs.buildID.localizedCaseInsensitiveCompare(rhs.buildID) == .orderedAscending
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        ForEach(sortedFiles) { buildFile in
                            let knownBuild = !game.programBuildIDs.isEmpty
                            let isThisGame = knownBuild && game.matchesCheatBuildID(buildFile.buildID)
                            GroupBox {
                                VStack(alignment: .leading, spacing: 8) {
                                    HStack(spacing: 8) {
                                        Text("Build \(buildFile.buildID)")
                                            .font(.headline.monospaced())
                                        if knownBuild {
                                            Text(isThisGame ? "This game" : "Another version")
                                                .font(.caption2.weight(.semibold))
                                                .padding(.horizontal, 7)
                                                .padding(.vertical, 2)
                                                .background(
                                                    (isThisGame ? Color.green : Color.orange).opacity(0.16),
                                                    in: Capsule()
                                                )
                                                .foregroundStyle(isThisGame ? .green : .orange)
                                        }
                                        Spacer()
                                        let enabledCount = buildFile.entries.filter { $0.kind == .cheat && $0.enabled }.count
                                        Text("\(enabledCount) active")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    if knownBuild && !isThisGame {
                                        Text("Addresses in this file are for another version and will not load for this game.")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Divider()
                                    ForEach(buildFile.entries) { entry in
                                        HStack {
                                            if entry.kind == .cheat {
                                                Toggle(entry.displayName, isOn: Binding(
                                                    get: { entry.enabled },
                                                    set: { newVal in
                                                        try? CheatsStore.setCheat(entry.id, enabled: newVal, buildID: buildFile.buildID, in: overview)
                                                        reloadCheats()
                                                    }
                                                ))
                                            } else if entry.kind == .master {
                                                Label("\(entry.displayName) (Master — always on)", systemImage: "lock.fill")
                                                    .foregroundStyle(.secondary)
                                            } else {
                                                Text(entry.displayName)
                                                    .font(.subheadline.weight(.semibold))
                                                    .foregroundStyle(.secondary)
                                                    .padding(.top, 4)
                                            }
                                            Spacer()
                                            if let sec = entry.section {
                                                Text(sec)
                                                    .font(.caption2)
                                                    .foregroundStyle(.secondary)
                                                    .padding(.horizontal, 6)
                                                    .padding(.vertical, 2)
                                                    .background(.quaternary, in: Capsule())
                                            }
                                        }
                                    }
                                }
                                .padding(6)
                            }
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 20)
                }
            } else {
                let fileHint = game.buildID.map { "\($0).txt" } ?? "<build ID>.txt"
                ContentUnavailableView(
                    "No Cheat Files",
                    systemImage: "wand.and.stars",
                    description: Text("Import an Atmosphère \(fileHint) cheat file or drop files into \(effectiveCheatsFolder.path).")
                )
            }
        }
    }

    // MARK: - Saves & Data Tab

    private var savesTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                GroupBox("Save Data Summary") {
                    VStack(alignment: .leading, spacing: 10) {
                        if let summary = saveSummary, summary.exists {
                            LabeledContent("Total Size", value: ByteCountFormatter.string(fromByteCount: summary.totalBytes, countStyle: .file))
                            LabeledContent("Files", value: "\(summary.fileCount)")
                            if let mod = summary.lastModified {
                                LabeledContent("Last Modified", value: mod.formatted(date: .abbreviated, time: .shortened))
                            }
                            LabeledContent("Local Users", value: summary.users.map { "\($0.nickname) (User \($0.slot))" }.joined(separator: ", "))
                            LabeledContent("Device Save", value: summary.hasDeviceSave ? "Present" : "None")
                            LabeledContent("Cloud Sync Baseline", value: summary.hasSyncState ? "Synced" : "None")
                        } else {
                            Text("No local save data found yet. Launch the game once to initialize its save directory.")
                                .foregroundStyle(.secondary)
                        }

                        Divider()

                        HStack(spacing: 10) {
                            Button {
                                backupSaves()
                            } label: {
                                Label("Backup Saves…", systemImage: "archivebox")
                            }
                            .disabled(saveSummary?.exists != true)

                            Button {
                                openOrCreateDirectory(SaveAndLogInspector.resolveSaveURL(for: game))
                            } label: {
                                Label("Reveal Save Folder", systemImage: "folder")
                            }

                            Button {
                                openOrCreateDirectory(game.albumURL)
                            } label: {
                                Label("Reveal Screenshots", systemImage: "photo.on.rectangle")
                            }

                            Button {
                                openOrCreateDirectory(game.applicationSupportURL)
                            } label: {
                                Label("Application Support", systemImage: "folder.badge.gearshape")
                            }
                        }

                        if let backupMessage {
                            Text(backupMessage)
                                .font(.caption)
                                .foregroundStyle(.green)
                        }
                    }
                    .padding(8)
                }

                GroupBox("App Bundle Info") {
                    VStack(alignment: .leading, spacing: 8) {
                        LabeledContent("Bundle Path", value: game.appURL.path)
                        LabeledContent("Bundle Identifier", value: game.bundleID)
                        LabeledContent("Title ID", value: game.titleID)
                        LabeledContent("Language", value: game.language)
                        if let commit = game.commit {
                            LabeledContent("nxnative Commit", value: commit)
                        }
                        if let chain = game.chain {
                            LabeledContent("Shader Chain", value: chain)
                        }
                    }
                    .textSelection(.enabled)
                    .padding(8)
                }
            }
            .padding(20)
        }
    }

    // MARK: - Logs Tab

    private var logsTab: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Picker("Log File", selection: $showingPreviousLog) {
                    Text("Latest (.log)").tag(false)
                    Text("Previous (.prev.log)").tag(true)
                }
                .pickerStyle(.segmented)
                .frame(width: 240)

                Toggle("[RED] Only (\(logSnapshot?.redLines.count ?? 0))", isOn: $logRedOnly)
                    .toggleStyle(.checkbox)

                TextField("Filter log…", text: $logSearch)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 220)

                Spacer()

                Button {
                    reloadLog()
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }

                Button {
                    if let text = logSnapshot?.content, !text.isEmpty {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(text, forType: .string)
                    }
                } label: {
                    Label("Copy", systemImage: "doc.on.doc")
                }
                .disabled(logSnapshot?.exists != true)

                Button {
                    let target = showingPreviousLog ? game.prevLogURL : game.logURL
                    if FileManager.default.fileExists(atPath: target.path) {
                        NSWorkspace.shared.activateFileViewerSelecting([target])
                    } else {
                        openOrCreateDirectory(target.deletingLastPathComponent())
                    }
                } label: {
                    Label("Reveal", systemImage: "folder")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)

            Divider()

            if let snap = logSnapshot, snap.exists {
                let displayedText = filteredLogText(snap)
                ScrollView {
                    Text(displayedText.isEmpty ? "(No matching lines)" : displayedText)
                        .font(.system(.caption, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                        .padding(14)
                }
                .background(Color(nsColor: .textBackgroundColor))
            } else {
                ContentUnavailableView(
                    "No Log File Yet",
                    systemImage: "doc.text",
                    description: Text("Logs appear at ~/Library/Logs/nxnative/\(game.titleID).log after launching the game.")
                )
            }
        }
    }

    // MARK: - Actions & Loaders

    /// The launcher window's Prewarm rows (Launcher.swift): the community list update, run by the app itself
    /// (`--update-prewarm`), and the community upload choice (`prewarm.upload`).
    private var prewarmBox: some View {
        GroupBox("Prewarm") {
            VStack(alignment: .leading, spacing: 10) {
                if game.supportsPrewarmManifest {
                    if game.canUpdatePrewarm {
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Update prewarm list")
                                Text(prewarmStatus ?? "Download the latest community prewarm list from GitHub.")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer()
                            if updatingPrewarm { ProgressView().controlSize(.small) }
                            Button("Update") {
                                updatingPrewarm = true
                                prewarmStatus = "Checking GitHub…"
                                let target = game
                                Task.detached(priority: .userInitiated) {
                                    let result = PrewarmListUpdate.run(target)
                                    await MainActor.run {
                                        prewarmStatus = result.summary
                                        updatingPrewarm = false
                                    }
                                }
                            }
                            .disabled(updatingPrewarm)
                        }
                    } else {
                        Text("Rebuild this app to update its prewarm list from here (it was packed before it could do it without its window).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if game.supportsPrewarmUpload {
                    Toggle(isOn: Binding(get: { prewarmUpload }, set: { prewarmUpload = $0; game.preferences.prewarmUpload = $0 })) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Contribute prewarm lists automatically")
                            Text("Downloads the latest GitHub prewarm list and sends only added pso_user.tsv rows, the game title ID, and version to the nxnative inbox.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .toggleStyle(.switch)
                }
            }
            .padding(6)
        }
    }

    /// The page opens, or shows another game: text typed before is not this game's.
    private func reloadAll() {
        cheatImportError = nil
        cloudSavesFolder = SavedField()
        lanPeers = SavedField()
        keyMap = SavedField()
        padMap = SavedField()
        playerEnvText = SavedField()
        prewarmStatus = nil
        reloadSaved()
        if selectedTab == .logs {
            reloadLog()
        } else {
            logSnapshot = nil
        }
    }

    /// What is saved now; text that is not saved yet stays.
    private func reloadSaved() {
        reloadSettings()
        reloadCheats()
        saveSummary = SaveAndLogInspector.inspectSaves(for: game)
    }

    private func reloadSettings() {
        let overrides = PreferencesStore.mergedEnvOverrides(
            playerEnvURL: game.playerEnvURL,
            bundleEnvURL: game.bundleEnvURL
        )
        if !updatingPrewarm, prewarmStatus == nil || overrides != envOverrides {   // the answer of an update stays
            prewarmStatus = PrewarmListUpdate.installedSummary(for: game, envOverrides: overrides)
        }
        envOverrides = overrides
        settingsFile = game.loadSettingsFile()
        if let file = settingsFile {
            settingValues = game.preferences.loadValues(for: file.settings, envOverrides: overrides)
        } else {
            settingValues = [:]
        }

        cloudSavesFolder.reload(game.preferences.cloudSavesFolder)
        prewarmUpload = game.preferences.prewarmUpload
        selectedUserSlot = game.preferences.selectedUserSlot
        lanPeers.reload(game.preferences.lanPeers)
        keyMap.reload(game.preferences.keyMap)
        padMap.reload(game.preferences.padMap)
        playerEnvText.reload((try? String(contentsOf: game.playerEnvURL, encoding: .utf8)) ?? "")
        envSaveFeedback = nil
    }

    private var effectiveCheatsFolder: URL {
        cheatsOverview?.folderURL ?? CheatsStore.resolveCheatsFolder(for: game)
    }

    private func reloadCheats() {
        let folder = CheatsStore.resolveCheatsFolder(for: game)
        cheatsOverview = CheatsStore.loadOverview(cheatsFolder: folder, titleID: game.titleID)
    }

    private func reloadLog() {
        let target = showingPreviousLog ? game.prevLogURL : game.logURL
        logSnapshot = SaveAndLogInspector.readLog(at: target)
    }

    private func filteredLogText(_ snap: LogSnapshot) -> String {
        snap.filteredText(redOnly: logRedOnly, search: logSearch)
    }

    private func copyBuildID(_ buildID: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(buildID, forType: .string)
        copiedBuildID = buildID
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
            if copiedBuildID == buildID {
                copiedBuildID = nil
            }
        }
    }

    private func importCheatFile() {
        let panel = NSOpenPanel()
        panel.title = "Import Atmosphère Cheat File (.txt)"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.plainText]
        if panel.runModal() == .OK, let url = panel.url {
            do {
                _ = try CheatsStore.importCheatFile(from: url, into: effectiveCheatsFolder)
                cheatImportError = nil
                reloadCheats()
            } catch {
                cheatImportError = error.localizedDescription
            }
        }
    }

    private func pickCloudFolder() {
        let panel = NSOpenPanel()
        panel.title = "Choose Cloud Saves Folder"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            setCloudFolder(url.path)
        }
    }

    private func setCloudFolder(_ folder: String) {
        game.preferences.cloudSavesFolder = folder
        cloudSavesFolder = SavedField(game.preferences.cloudSavesFolder)
    }

    private func savePlayerEnvFile() {
        do {
            if playerEnvText.isEdited {   // else the file may be newer than the text
                let text = playerEnvText.text
                try FileManager.default.createDirectory(at: game.applicationSupportURL, withIntermediateDirectories: true)
                if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    if FileManager.default.fileExists(atPath: game.playerEnvURL.path) {
                        try FileManager.default.removeItem(at: game.playerEnvURL)
                    }
                } else {
                    try (text.hasSuffix("\n") ? text : text + "\n")
                        .write(to: game.playerEnvURL, atomically: true, encoding: .utf8)
                }
            }
            playerEnvText = SavedField()
            reloadSaved()
            envSaveFeedback = "Saved"
        } catch {
            envSaveFeedback = "Error: \(error.localizedDescription)"
        }
    }

    private func backupSaves() {
        let panel = NSOpenPanel()
        panel.title = "Choose Destination Folder for Save Backup"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            do {
                let dest = try SaveAndLogInspector.backupSaves(for: game, to: url)
                backupMessage = "Backup created at \(dest.lastPathComponent)"
                NSWorkspace.shared.activateFileViewerSelecting([dest])
            } catch {
                backupMessage = "Backup failed: \(error.localizedDescription)"
            }
        }
    }

    private func pickSourceAndRebuild() -> Bool {
        let panel = NSOpenPanel()
        panel.title = "Choose Source Folder or .nup File for \(game.name)"
        panel.message = "Select the NSP/XCI folder, dump folder, existing build folder, or Switch 2 .nup file for \(game.name). nxnative will remember it for future rebuilds."
        panel.prompt = "Rebuild"
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else { return false }
        return state.rebuild(game, withInputPath: url.path)
    }

    private func openOrCreateDirectory(_ url: URL) {
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        NSWorkspace.shared.open(url)
    }

    private func formatDuration(_ seconds: Double) -> String {
        let s = Int(seconds)
        if s < 60 { return "\(s)s" }
        let m = s / 60
        let rem = s % 60
        return "\(m)m \(rem)s"
    }
}
