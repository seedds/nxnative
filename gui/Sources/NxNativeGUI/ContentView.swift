import AppKit
import NxNativeCore
import SwiftUI
import UniformTypeIdentifiers

/// Single-page macOS GUI for nxnative: Environment Check & Repair, Game Builder, and Game Library.
struct ContentView: View {
    @Bindable var state: AppState
    @State private var searchText = ""
    @State private var showMoreBuildOptions = false
    @State private var showBuildLogs = false
    @State private var isDropTargeted = false
    @State private var cleanConfirmation: (game: GameBundle, target: CleanableBuildTarget)?
    @State private var gameToTrash: GameBundle?
    @State private var missingSourceGame: (game: GameBundle, path: String)?
    @State private var rebuildBatchReport: RebuildBatchReport?

    private var filteredGames: [GameBundle] {
        guard !searchText.isEmpty else { return state.games }
        return state.games.filter {
            $0.name.localizedCaseInsensitiveContains(searchText)
                || $0.titleID.localizedCaseInsensitiveContains(searchText)
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if state.showEnvironmentPanel || state.isRepairing || state.environmentIssueCount > 0 {
                    environmentCard
                }

                buildCard

                librarySection
            }
            .padding(20)
        }
        .navigationTitle("nxnative")
        .toolbar {
            if state.updateStatus.availableRelease != nil {
                ToolbarItem(placement: .automatic) {
                    updateToolbarButton
                }
            }

            ToolbarItem(placement: .automatic) {
                environmentToolbarButton
            }

            ToolbarItem(placement: .automatic) {
                Button {
                    state.refreshLibrary()
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .help("Rescan built Mac games")
            }

            ToolbarItem(placement: .automatic) {
                Button {
                    state.showingSettingsSheet = true
                } label: {
                    Label("Settings", systemImage: "gearshape")
                }
                .help("Configure repository, Python, library folders, and cloud saves")
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            handleDrop(providers)
        }
        .overlay {
            if isDropTargeted {
                RoundedRectangle(cornerRadius: 12)
                    .strokeBorder(Color.accentColor, style: StrokeStyle(lineWidth: 3, dash: [8]))
                    .background(Color.accentColor.opacity(0.08))
                    .padding(12)
                    .allowsHitTesting(false)
            }
        }
        .sheet(item: $state.selectedGameForSheet) { game in
            GameDetailView(state: state, game: game) {
                state.selectedGameForSheet = nil
            }
            .frame(minWidth: 740, idealWidth: 820, minHeight: 560, idealHeight: 660)
        }
        .sheet(isPresented: $state.showingSettingsSheet) {
            AppSettingsView(state: state) {
                state.showingSettingsSheet = false
            }
            .frame(minWidth: 580, idealWidth: 640, minHeight: 460, idealHeight: 520)
        }
        .sheet(isPresented: $state.showingUpdateSheet) {
            AppUpdateSheetView(state: state) {
                state.showingUpdateSheet = false
            }
            .frame(minWidth: 460, idealWidth: 500, minHeight: 230, idealHeight: 260)
        }
        .alert("Unable to Launch Game", isPresented: Binding(
            get: { state.launchErrorMessage != nil },
            set: { if !$0 { state.launchErrorMessage = nil } }
        )) {
            Button("OK") { state.launchErrorMessage = nil }
        } message: {
            Text(state.launchErrorMessage ?? "")
        }
        .alert("Unable to Move App to Trash", isPresented: Binding(
            get: { state.trashError != nil },
            set: { if !$0 { state.trashError = nil } }
        )) {
            Button("Reveal .app in Finder") {
                if let game = state.trashError?.game {
                    NSWorkspace.shared.activateFileViewerSelecting([game.appURL])
                }
                state.trashError = nil
            }
            Button("OK", role: .cancel) { state.trashError = nil }
        } message: {
            Text(state.trashError?.message ?? "")
        }
        .alert("Unable to Change Icon", isPresented: Binding(
            get: { state.iconChangeError != nil && state.selectedGameForSheet == nil },
            set: { if !$0 { state.iconChangeError = nil } }
        )) {
            Button("OK", role: .cancel) { state.iconChangeError = nil }
        } message: {
            Text(state.iconChangeError?.message ?? "")
        }
        .alert("Saved source not found", isPresented: Binding(
            get: { missingSourceGame != nil },
            set: { if !$0 { missingSourceGame = nil } }
        )) {
            Button("Choose Source…") {
                if let item = missingSourceGame {
                    missingSourceGame = nil
                    pickSourceAndRebuild(item.game)
                }
            }
            Button("Cancel", role: .cancel) { missingSourceGame = nil }
        } message: {
            Text("\(missingSourceGame?.game.name ?? "This game")'s saved source path does not exist:\n\(missingSourceGame?.path ?? "")\n\nConnect the drive or choose its new location.")
        }
        .alert(rebuildBatchReport?.alertTitle ?? "Rebuild All", isPresented: Binding(
            get: { rebuildBatchReport != nil },
            set: { if !$0 { rebuildBatchReport = nil } }
        )) {
            Button("OK") { rebuildBatchReport = nil }
        } message: {
            Text(rebuildBatchReport?.alertMessage ?? "")
        }
        .alert("Clean Build Folder", isPresented: Binding(
            get: { state.cleanMessage != nil },
            set: { if !$0 { state.cleanMessage = nil } }
        )) {
            Button("OK") { state.cleanMessage = nil }
        } message: {
            Text(state.cleanMessage ?? "")
        }
        .confirmationDialog("Delete the build folder of \(cleanConfirmation?.game.name ?? "")?", isPresented: Binding(
            get: { cleanConfirmation != nil },
            set: { if !$0 { cleanConfirmation = nil } }
        ), titleVisibility: .visible) {
            Button("Delete Build Folder", role: .destructive) {
                if let item = cleanConfirmation {
                    state.cleanBuildFolder(titleID: item.game.titleID, name: item.game.name, expectedTarget: item.target)
                }
                cleanConfirmation = nil
            }
        } message: {
            Text("\(cleanConfirmation?.target.folder.path ?? "")\n\nThe app keeps working. The next build or Rebuild makes the folder again, from extraction on, so it takes longer.")
        }
        .confirmationDialog("Move \(gameToTrash?.name ?? "") to Trash?", isPresented: Binding(
            get: { gameToTrash != nil },
            set: { if !$0 { gameToTrash = nil } }
        ), titleVisibility: .visible) {
            Button("Move to Trash", role: .destructive) {
                if let game = gameToTrash { state.trashGame(game) }
                gameToTrash = nil
            }
        } message: {
            Text("\(gameToTrash?.appURL.path ?? "")\n\nMoves the .app bundle to the Trash. Your saves, cheats, and settings in Application Support are kept.")
        }
    }

    // MARK: - Toolbar Status Pills

    @ViewBuilder
    private var updateToolbarButton: some View {
        switch state.updateStatus {
        case .available(let release):
            Button {
                state.showingUpdateSheet = true
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "arrow.down.circle.fill")
                    Text("Update Available")
                }
            }
            .buttonStyle(.borderedProminent)
            .help("Version \(release.version) of NxNative.app is available")
        case .downloading(_, let frac, _, _):
            Button {
                state.showingUpdateSheet = true
            } label: {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text(frac.map { "Updating \(Int(($0 * 100).rounded()))%" } ?? "Updating…")
                }
            }
            .help("Downloading NxNative.app update")
        case .installing:
            Button {
                state.showingUpdateSheet = true
            } label: {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("Installing…")
                }
            }
        case .readyToOpenDMG:
            Button {
                state.showingUpdateSheet = true
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "shippingbox.fill").foregroundStyle(.green)
                    Text("Open Update DMG")
                }
            }
        case .idle, .checking, .upToDate, .failed:
            EmptyView()
        }
    }

    private var environmentToolbarButton: some View {
        Button {
            withAnimation(.easeInOut(duration: 0.18)) {
                state.showEnvironmentPanel.toggle()
            }
        } label: {
            HStack(spacing: 6) {
                if state.isPreparingBundledRepo || state.isCheckingHealth || state.isRepairing {
                    ProgressView().controlSize(.mini)
                    Text(state.isRepairing ? "Repairing…" : "Checking…")
                } else if state.environmentIssueCount == 0 && !state.healthChecks.isEmpty {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                    Text("Environment Ready")
                } else {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    Text("\(state.environmentIssueCount) Env Issue\(state.environmentIssueCount == 1 ? "" : "s")")
                }
            }
        }
        .help("Show or hide Environment Check & Repair")
    }

    // MARK: - 1. Environment Check & Repair Card

    private var environmentCard: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 10) {
                    Image(systemName: state.environmentIssueCount == 0 && !state.healthChecks.isEmpty ? "checkmark.shield.fill" : "wrench.and.screwdriver.fill")
                        .font(.title3)
                        .foregroundStyle(state.environmentIssueCount == 0 && !state.healthChecks.isEmpty ? .green : .orange)

                    VStack(alignment: .leading, spacing: 2) {
                        Text("Environment Check & Repair")
                            .font(.headline)
                        Text(environmentSubtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }

                    Spacer()

                    if state.isRepairing {
                        Button(role: .destructive) {
                            state.cancelRepair()
                        } label: {
                            Label("Cancel", systemImage: "xmark.circle")
                        }
                        .controlSize(.small)
                    } else {
                        if !state.automatedRepairActions.isEmpty {
                            Button {
                                state.repairAll()
                            } label: {
                                Label("Repair All", systemImage: "wrench.fill")
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)
                        }

                        Button {
                            state.runHealthCheck()
                        } label: {
                            Label("Recheck", systemImage: "arrow.clockwise")
                        }
                        .controlSize(.small)
                        .disabled(state.isCheckingHealth || (state.isPreparingBundledRepo && state.repoRootURL == nil))

                        if state.environmentIssueCount == 0 {
                            Button {
                                withAnimation { state.showEnvironmentPanel = false }
                            } label: {
                                Image(systemName: "xmark")
                            }
                            .buttonStyle(.borderless)
                            .help("Hide environment panel")
                        }
                    }
                }

                if !state.healthChecks.isEmpty {
                    Divider()
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(state.healthChecks) { item in
                            HStack(spacing: 10) {
                                envStatusIcon(item.status)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.name)
                                        .font(.subheadline.weight(.medium))
                                    Text(item.detail)
                                        .font(.caption.monospaced())
                                        .foregroundStyle(.secondary)
                                        .lineLimit(2)
                                        .textSelection(.enabled)
                                }
                                Spacer()
                                if !item.isOK {
                                    if item.id == "repo" {
                                        Button("Choose Repo…") {
                                            pickRepoFolder()
                                        }
                                        .controlSize(.small)
                                    } else if let action = item.repairAction {
                                        Button(action.buttonTitle) {
                                            state.performRepair([action])
                                        }
                                        .controlSize(.small)
                                        .disabled(state.isRepairing)
                                    }
                                }
                            }
                        }
                    }
                }

                if state.isRepairing || !state.repairLogs.isEmpty {
                    Divider()
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 8) {
                            if state.isRepairing {
                                ProgressView().controlSize(.small)
                                Text("Running repair…")
                                    .font(.caption.weight(.medium))
                            } else if let summary = state.repairSummary {
                                Image(systemName: state.repairSucceeded == true ? "checkmark.circle.fill" : "xmark.octagon.fill")
                                    .foregroundStyle(state.repairSucceeded == true ? .green : .red)
                                    .font(.caption)
                                Text(summary)
                                    .font(.caption.weight(.medium))
                            }
                            Spacer()
                            if !state.isRepairing {
                                Button("Clear Log") {
                                    state.repairLogs = []
                                    state.repairSummary = nil
                                }
                                .buttonStyle(.borderless)
                                .font(.caption)
                            }
                        }

                        ScrollViewReader { proxy in
                            ScrollView {
                                LazyVStack(alignment: .leading, spacing: 2) {
                                    ForEach(Array(state.repairLogs.enumerated()), id: \.offset) { idx, line in
                                        Text(line)
                                            .font(.system(.caption2, design: .monospaced))
                                            .foregroundStyle(line.hasPrefix("$ ") ? Color.accentColor : .primary)
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                            .textSelection(.enabled)
                                            .id(idx)
                                    }
                                }
                                .padding(8)
                            }
                            .frame(minHeight: 80, maxHeight: 150)
                            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 6))
                            .onChange(of: state.repairLogs.count) { _, count in
                                if count > 0 { proxy.scrollTo(count - 1, anchor: .bottom) }
                            }
                        }
                    }
                }
            }
            .padding(8)
        }
    }

    private var environmentSubtitle: String {
        if state.isPreparingBundledRepo { return "Preparing built-in nxnative build files…" }
        if state.isCheckingHealth { return "Checking Xcode, Metal toolchain, Homebrew tools, and Python packages…" }
        if state.isRepairing { return "Installing missing components…" }
        if state.healthChecks.isEmpty { return "Click Recheck to verify your Mac's build environment." }
        if state.environmentIssueCount == 0 { return "All required tools and Python packages are installed." }
        return "\(state.environmentIssueCount) requirement\(state.environmentIssueCount == 1 ? "" : "s") need attention before building games."
    }

    @ViewBuilder
    private func envStatusIcon(_ status: ToolCheckItem.Status) -> some View {
        switch status {
        case .ok:
            Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
        case .warning:
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
        case .missing:
            Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
        }
    }

    // MARK: - 2. Build a Game Card

    private var buildCard: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Label("Build a Game", systemImage: "hammer.fill")
                        .font(.headline)
                    Spacer()
                    Picker("Target", selection: $state.buildConfig.platform) {
                        ForEach(BuildPlatform.allCases) { p in
                            Text(p.shortName).tag(p)
                        }
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 200)
                }

                // Input & Keys row
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 8) {
                        Text("Game Input")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .frame(width: 82, alignment: .leading)
                        TextField("Drop NSP/XCI/dump folder or Switch 2 .nup file here…", text: $state.buildConfig.inputPath)
                            .textFieldStyle(.roundedBorder)
                        Button("Choose…") { pickInputPath() }
                    }

                    HStack(spacing: 8) {
                        Text("prod.keys")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .frame(width: 82, alignment: .leading)
                        TextField(
                            state.buildConfig.inputPath.isEmpty || state.buildConfig.likelyRequiresKeys
                                ? "Required for Switch 1 NSP/XCI"
                                : "Optional for Switch 2 .nup / dump",
                            text: $state.buildConfig.keysPath
                        )
                        .textFieldStyle(.roundedBorder)
                        Button("Choose…") { pickKeysFile() }
                    }
                }

                // Primary action bar + More Options toggle
                HStack(spacing: 12) {
                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            showMoreBuildOptions.toggle()
                        }
                    } label: {
                        Label(showMoreBuildOptions ? "Hide Options" : "More Options", systemImage: showMoreBuildOptions ? "chevron.up" : "chevron.down")
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)

                    Spacer()

                    if state.isBuilding {
                        Button(role: .destructive) {
                            state.cancelBuild()
                        } label: {
                            Label("Cancel Build", systemImage: "xmark.circle.fill")
                        }
                        .help("Stop the running build; the queue goes on with the next")
                    }
                    Button {
                        state.startBuild()
                    } label: {
                        Label(state.isBuilderConfigQueued ? "Already Queued"
                              : state.isBuildBusy ? "Add to Queue"
                              : "Build \(state.buildConfig.platform.shortName)",
                              systemImage: state.isBuilderConfigQueued ? "checkmark.circle"
                              : state.isBuildBusy ? "text.badge.plus"
                              : "hammer.fill")
                            .padding(.horizontal, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(state.repoRootURL == nil
                              || state.buildConfig.inputPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                              || state.isBuilderConfigQueued)
                }

                if showMoreBuildOptions {
                    Divider()
                    moreBuildOptionsView
                }

                // Inline live progress / completion
                if state.isBuilding || state.buildExitStatus != nil {
                    Divider()
                    buildProgressInlineView
                }

                if !state.buildQueue.isEmpty || showFinishedBuilds {
                    Divider()
                    buildQueueView
                }
            }
            .padding(8)
        }
    }

    private var moreBuildOptionsView: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("Output")
                    .font(.caption).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
                TextField(state.appsFolder.isEmpty ? "Default: beside the build folder" : "Default: Apps folder, \(state.appsFolder)",
                          text: $state.buildConfig.outputPath)
                    .textFieldStyle(.roundedBorder)
                Button("Choose…") { pickOutputPath() }
            }
            HStack(spacing: 8) {
                Text("Work Dir")
                    .font(.caption).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
                TextField(state.buildsFolder.isEmpty ? "Optional build cache folder (--work-dir)" : "Default: Builds folder, \(state.buildsFolder)",
                          text: $state.buildConfig.workDir)
                    .textFieldStyle(.roundedBorder)
                Button("Choose…") { pickFolderInto($state.buildConfig.workDir) }
            }
            HStack(spacing: 8) {
                Text("DLC Folder")
                    .font(.caption).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
                TextField("Optional NUP separate DLC folder (--aoc-dir)", text: $state.buildConfig.aocDir)
                    .textFieldStyle(.roundedBorder)
                Button("Choose…") { pickFolderInto($state.buildConfig.aocDir) }
            }
            HStack(spacing: 8) {
                Text("RomFS Mods")
                    .font(.caption).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
                TextField("Optional mod romfs folders, separated by : (--romfs-overlay)", text: $state.buildConfig.romfsOverlayDir)
                    .textFieldStyle(.roundedBorder)
                    .help("Each mod's romfs folder, packed into the app over the game's own files. Where two mods replace the same file, the first folder wins.")
                Button("Add…") { pickRomFSOverlays() }
            }
            HStack(spacing: 8) {
                Text("Custom Icon")
                    .font(.caption).foregroundStyle(.secondary).frame(width: 82, alignment: .leading)
                TextField("Optional PNG/JPEG (--icon)", text: $state.buildConfig.iconPath)
                    .textFieldStyle(.roundedBorder)
                Button("Choose…") { pickFileInto($state.buildConfig.iconPath) }
            }

            HStack(spacing: 10) {
                TextField("App Name", text: $state.buildConfig.appName).textFieldStyle(.roundedBorder)
                TextField("Bundle ID", text: $state.buildConfig.bundleID).textFieldStyle(.roundedBorder)
                TextField("Version (-p v…)", text: $state.buildConfig.packageVersion).textFieldStyle(.roundedBorder)
                TextField("Language", text: $state.buildConfig.language).textFieldStyle(.roundedBorder)
            }

            if state.buildConfig.platform == .ios {
                HStack(spacing: 14) {
                    Picker("RomFS", selection: $state.buildConfig.romfsMode) {
                        ForEach(RomFSMode.allCases) { m in Text(m.displayName).tag(m) }
                    }
                    .frame(maxWidth: 260)
                    Toggle("Split shaders (--shader-files)", isOn: $state.buildConfig.shaderFiles)
                    Toggle("Xcode project (--prepare-xcode)", isOn: $state.buildConfig.prepareXcode)
                }
            }

            HStack(spacing: 14) {
                if state.buildConfig.platform == .macApp {
                    Toggle("Playtested shaders only (--seen-shaders)", isOn: $state.buildConfig.seenShadersOnly)
                }
                Toggle("Prebake pipelines", isOn: $state.buildConfig.prebakePipelines)
                Toggle("Motion", isOn: $state.buildConfig.enableMotion)
                Toggle("Allow other Metal", isOn: $state.buildConfig.allowOtherMetal)
                Toggle("Delete build folder after build", isOn: $state.buildConfig.cleanAfterBuild)
                    .help("After a build that succeeded, delete the game's <title ID>_build folder. The app keeps working; the next build makes the folder again, from extraction on.")
            }
            .font(.caption)
        }
    }

    private var showFinishedBuilds: Bool {
        !state.finishedBuilds.isEmpty
            && (state.finishedBuilds.count > 1 || state.isBuildBusy || state.buildExitStatus == nil)
    }

    /// The builds waiting behind the running one, and those finished this session.
    private var buildQueueView: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !state.buildQueue.isEmpty {
                HStack {
                    Text("Up next (\(state.buildQueue.pending.count))").font(.subheadline.weight(.semibold))
                    Spacer()
                    Button("Clear Queue") { state.clearQueue() }
                        .controlSize(.small)
                }
                ForEach(state.buildQueue.pending) { job in
                    HStack(spacing: 8) {
                        Image(systemName: job.appPath == nil ? "hammer" : "arrow.triangle.2.circlepath")
                            .foregroundStyle(.secondary)
                        Text(job.title).lineLimit(1)
                        Text(job.appPath == nil ? "build" : "rebuild")
                            .font(.caption).foregroundStyle(.secondary)
                        Spacer()
                        Button { state.removeQueued(job.id) } label: { Image(systemName: "xmark.circle") }
                            .buttonStyle(.borderless)
                            .help("Remove from the queue")
                    }
                    .font(.callout)
                }
            }
            if showFinishedBuilds {
                HStack {
                    Text("Done").font(.subheadline.weight(.semibold))
                    Spacer()
                    Button("Clear") { state.clearFinishedBuilds() }
                        .controlSize(.small)
                }
                ForEach(state.finishedBuilds) { done in
                    HStack(spacing: 8) {
                        Image(systemName: done.succeeded ? "checkmark.circle.fill" : "xmark.octagon.fill")
                            .foregroundStyle(done.succeeded ? .green : .red)
                        Text(done.title).lineLimit(1)
                        Text(done.summary).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.tail)
                        Spacer()
                    }
                    .font(.callout)
                    .help(done.summary)
                }
            }
        }
    }

    private var buildProgressInlineView: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                if let img = state.buildDetectedIcon {
                    Image(nsImage: img)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                        .frame(width: 44, height: 44)
                        .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                }
                VStack(alignment: .leading, spacing: 2) {
                    if let info = state.buildDetectedGame {
                        Text("\(info.name) (v\(info.version))")
                            .font(.subheadline.weight(.semibold))
                    } else if let current = state.currentBuild {
                        Text(current.title)
                            .font(.subheadline.weight(.semibold))
                    }
                    if state.isBuilding {
                        Text(state.buildStageTotal > 0
                             ? "Stage \(state.buildStageIndex) of \(state.buildStageTotal): \(state.buildStageName)"
                             : state.buildStageName)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else if let status = state.buildExitStatus {
                        HStack(spacing: 6) {
                            Image(systemName: status.isSuccess ? "checkmark.circle.fill" : "xmark.octagon.fill")
                                .foregroundStyle(status.isSuccess ? .green : .red)
                            Text(status.summary)
                                .font(.caption)
                        }
                    }
                }
                Spacer()
                if state.isBuilding, let eta = state.buildETASeconds, eta > 0 {
                    Text("ETA \(formatSeconds(eta))")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                } else if let status = state.buildExitStatus, status.isSuccess, let out = state.buildDetectedGame?.outPath {
                    Button("Reveal Output") {
                        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: out)])
                    }
                    .controlSize(.small)
                }
            }

            if state.isBuilding {
                if let frac = state.buildFraction {
                    ProgressView(value: min(max(frac, 0), 1))
                        .progressViewStyle(.linear)
                } else {
                    ProgressView()
                        .progressViewStyle(.linear)
                }
            }

            DisclosureGroup("Build Output (\(state.buildLogs.count) lines)", isExpanded: $showBuildLogs) {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            ForEach(state.buildLogs) { line in
                                Text(line.text)
                                    .font(.system(.caption2, design: .monospaced))
                                    .foregroundStyle(line.isError ? .red : (line.isStderr ? .orange : .primary))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .textSelection(.enabled)
                                    .id(line.id)
                            }
                        }
                        .padding(8)
                    }
                    .frame(minHeight: 110, maxHeight: 200)
                    .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 6))
                    .onChange(of: state.buildLogs.count) { _, _ in
                        if let last = state.buildLogs.last { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }
            }
            .font(.caption)
        }
    }

    // MARK: - 3. Your Games Section

    private var librarySection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Label("Your Games (\(state.games.count))", systemImage: "gamecontroller.fill")
                    .font(.headline)

                Spacer()

                if !state.games.isEmpty {
                    TextField("Search…", text: $searchText)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 190)

                    rebuildAllControl
                }

                Button {
                    pickAppBundle()
                } label: {
                    Label("Add .app", systemImage: "plus.app")
                }
                .controlSize(.small)

                Button {
                    pickScanFolder()
                } label: {
                    Label("Scan Folder", systemImage: "folder.badge.plus")
                }
                .controlSize(.small)
            }

            if state.games.isEmpty && state.isScanningLibrary {
                GroupBox {
                    VStack(spacing: 8) {
                        ProgressView()
                        Text("Scanning for built Mac games…")
                            .font(.subheadline.weight(.medium))
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 24)
                }
            } else if state.games.isEmpty {
                GroupBox {
                    VStack(spacing: 8) {
                        Image(systemName: "square.grid.2x2")
                            .font(.title)
                            .foregroundStyle(.secondary)
                        Text("No built Mac games yet")
                            .font(.subheadline.weight(.medium))
                        Text("Build a Mac app above, drop a built .app bundle onto this window, or click Scan Folder.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 24)
                }
            } else if filteredGames.isEmpty {
                Text("No games match \"\(searchText)\".")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 12)
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 200, maximum: 240), spacing: 14)], spacing: 14) {
                    ForEach(filteredGames) { game in
                        let rebuilding = state.isRebuilding(game)
                        let queued = state.isRebuildQueued(game)
                        let trashing = state.trashingGameIDs.contains(game.id)
                        let changingIcon = state.changingIconGameIDs.contains(game.id)
                        SimpleGameCard(
                            game: game,
                            iconRevision: state.iconRevisions[game.id] ?? 0,
                            isRunning: state.runningGameIDs.contains(game.id),
                            isStopping: state.stoppingGameIDs.contains(game.id),
                            isRebuilding: rebuilding,
                            isChangingIcon: changingIcon,
                            freshness: state.freshness[game.id],
                            canClean: !state.isBuildBusy && state.cleanableBuildFolder(for: game) != nil,
                            canRebuild: !state.runningGameIDs.contains(game.id) && !rebuilding && !queued && !trashing && !changingIcon,
                            canChangeIcon: state.canChangeIcon(game),
                            canRemoveFromLibrary: state.canRemoveFromLibrary(game),
                            canTrash: state.canTrash(game),
                            rebuildLabel: rebuilding ? "Rebuilding…"
                                : queued ? "Rebuild (queued)"
                                : state.isBuildBusy ? "Queue Rebuild"
                                : state.freshness[game.id]?.needsRebuild == true ? "Rebuild (shaders out of date)" : "Rebuild",
                            onPlay: { state.launchGame(game) },
                            onStop: { state.stopGame(game) },
                            onConfigure: { state.selectedGameForSheet = game },
                            onChangeIcon: {
                                if let imageURL = pickGameIconImage(for: game.name) {
                                    state.changeIcon(of: game, to: imageURL)
                                }
                            },
                            onReveal: { NSWorkspace.shared.activateFileViewerSelecting([game.appURL]) },
                            onClean: {
                                if let target = state.cleanableBuildTarget(for: game) {
                                    cleanConfirmation = (game, target)
                                }
                            },
                            onRebuild: { handleRebuild(game) },
                            onRemoveFromLibrary: { state.removePinnedApp(game) },
                            onTrash: { gameToTrash = game }
                        )
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var rebuildAllControl: some View {
        let outdatedCount = state.outdatedGames.count
        let anyIdle = state.games.contains {
            !state.runningGameIDs.contains($0.id) && !state.isRebuilding($0) && !state.isRebuildQueued($0)
        }
        if outdatedCount > 0 {
            Menu {
                Button("Rebuild Outdated (\(outdatedCount))") {
                    triggerRebuildAll(outdatedOnly: true)
                }
                Button("Rebuild All (\(state.games.count))") {
                    triggerRebuildAll(outdatedOnly: false)
                }
            } label: {
                Label("Rebuild Outdated (\(outdatedCount))", systemImage: "arrow.triangle.2.circlepath")
            } primaryAction: {
                triggerRebuildAll(outdatedOnly: true)
            }
            .controlSize(.small)
            .tint(.orange)
            .disabled(state.repoRootURL == nil || !anyIdle)
            .help("Rebuild all outdated games, or open the menu to rebuild every game")
        } else {
            Button {
                triggerRebuildAll(outdatedOnly: false)
            } label: {
                Label("Rebuild All", systemImage: "arrow.triangle.2.circlepath")
            }
            .controlSize(.small)
            .disabled(state.repoRootURL == nil || !anyIdle)
            .help("Queue a rebuild for every game with saved build settings")
        }
    }

    private func handleRebuild(_ game: GameBundle) {
        switch state.rebuild(game) {
        case .queued, .running:
            break
        case .noSavedBuild:
            pickSourceAndRebuild(game)
        case .missingInput(let path):
            missingSourceGame = (game, path)
        }
    }

    private func pickSourceAndRebuild(_ game: GameBundle) {
        let panel = NSOpenPanel()
        panel.title = "Choose Source Folder or .nup File for \(game.name)"
        panel.message = "Select the NSP/XCI folder, dump folder, existing build folder, or Switch 2 .nup file for \(game.name). nxnative will remember it for future rebuilds."
        panel.prompt = "Rebuild"
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            _ = state.rebuild(game, withInputPath: url.path)
        }
    }

    private func triggerRebuildAll(outdatedOnly: Bool) {
        let report = state.rebuildAll(outdatedOnly: outdatedOnly)
        if report.needsUserNotice {
            rebuildBatchReport = report
        }
    }

    // MARK: - Pickers & Drag-and-Drop

    private func pickRepoFolder() {
        let panel = NSOpenPanel()
        panel.title = "Select nxnative Repository Folder"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            state.repoRootPath = url.path
            state.runHealthCheck()
        }
    }

    private func pickInputPath() {
        let panel = NSOpenPanel()
        panel.title = "Choose Game Folder or Switch 2 .nup File"
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            state.buildConfig.inputPath = url.path
        }
    }

    private func pickKeysFile() {
        let panel = NSOpenPanel()
        panel.title = "Select prod.keys"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url {
            state.buildConfig.keysPath = url.path
            state.defaultKeysPath = url.path
        }
    }

    private func pickOutputPath() {
        let panel = NSSavePanel()
        panel.title = "Choose Output Path"
        panel.nameFieldStringValue = state.buildConfig.platform == .macApp ? "Game.app" : "Game.ipa"
        if panel.runModal() == .OK, let url = panel.url {
            state.buildConfig.outputPath = url.path
        }
    }

    private func pickFolderInto(_ binding: Binding<String>) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url { binding.wrappedValue = url.path }
    }

    private func pickRomFSOverlays() {
        let panel = NSOpenPanel()
        panel.title = "Add RomFS Mod Folders"
        panel.message = "Select each mod's romfs folder. Folders are added after those already listed; the first one wins where two replace the same file."
        panel.prompt = "Add"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        if panel.runModal() == .OK {
            state.buildConfig.addRomFSOverlays(panel.urls.map(\.path))
        }
    }

    private func pickFileInto(_ binding: Binding<String>) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url { binding.wrappedValue = url.path }
    }

    private func pickAppBundle() {
        let panel = NSOpenPanel()
        panel.title = "Select Built nxnative Mac App"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.applicationBundle]
        if panel.runModal() == .OK {
            _ = state.addAppBundles(at: panel.urls)
        }
    }

    private func pickScanFolder() {
        let panel = NSOpenPanel()
        panel.title = "Choose Folder to Scan for Games"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            state.addLibraryFolder(url)
        }
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        var accepted = false
        for provider in providers where provider.canLoadObject(ofClass: URL.self) {
            accepted = true
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                guard let url else { return }
                Task { @MainActor in
                    let ext = url.pathExtension.lowercased()
                    if ext == "app" {
                        _ = state.addAppBundle(at: url)
                    } else if ext == "keys" {
                        state.buildConfig.keysPath = url.path
                    } else {
                        state.buildConfig.inputPath = url.path
                    }
                }
            }
        }
        return accepted
    }

    private func formatSeconds(_ seconds: Double) -> String {
        let s = max(0, Int(seconds.rounded()))
        if s < 60 { return "\(s)s" }
        let m = s / 60
        let rem = s % 60
        if m < 60 { return "\(m)m \(rem)s" }
        return "\(m / 60)h \(m % 60)m"
    }
}

private struct SimpleGameCard: View {
    let game: GameBundle
    let iconRevision: Int
    let isRunning: Bool
    let isStopping: Bool
    let isRebuilding: Bool
    let isChangingIcon: Bool
    let freshness: AppFreshness?
    let canClean: Bool
    let canRebuild: Bool
    let canChangeIcon: Bool
    let canRemoveFromLibrary: Bool
    let canTrash: Bool
    let rebuildLabel: String
    let onPlay: () -> Void
    let onStop: () -> Void
    let onConfigure: () -> Void
    let onChangeIcon: () -> Void
    let onReveal: () -> Void
    let onClean: () -> Void
    let onRebuild: () -> Void
    let onRemoveFromLibrary: () -> Void
    let onTrash: () -> Void
    @State private var isHovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ZStack(alignment: .topTrailing) {
                GameArtworkView(
                    iconURL: game.iconURL,
                    iconModificationDate: game.iconModificationDate,
                    revision: iconRevision,
                    size: 96
                )
                .overlay {
                    if isChangingIcon {
                        RoundedRectangle(cornerRadius: 96 * 0.18, style: .continuous)
                            .fill(.black.opacity(0.45))
                            .overlay { ProgressView().controlSize(.small).colorScheme(.dark) }
                    }
                }
                .frame(maxWidth: .infinity)
                .padding(.top, 12)

                if let freshness, let badge = FreshnessBadge(freshness) {
                    badge
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                }

                HStack(spacing: 4) {
                    if isRunning {
                        Text(isStopping ? "Stopping…" : "Running")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(isStopping ? .orange : .green, in: Capsule())
                    }
                    Text(game.isSwitch2 ? "SW2" : "SW1")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(game.isSwitch2 ? .white : .secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(game.isSwitch2 ? Color.red.opacity(0.85) : Color.secondary.opacity(0.16), in: Capsule())
                }
                .padding(8)
            }

            VStack(alignment: .leading, spacing: 2) {
                Text(game.name)
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text("v\(game.version) · \(game.titleID)")
                    .font(.caption2.monospaced())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            .padding(.horizontal, 10)

            HStack(spacing: 6) {
                if isRunning {
                    Button(role: .destructive, action: onStop) {
                        Label(isStopping ? "Force Stop" : "Stop", systemImage: "stop.fill").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                } else {
                    Button(action: onPlay) {
                        Label("Play", systemImage: "play.fill").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(isRebuilding || isChangingIcon)
                }

                Button(action: onConfigure) {
                    Image(systemName: "slider.horizontal.3")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .help("Settings, cheats, saves, and logs")
            }
            .padding([.horizontal, .bottom], 10)
        }
        .background(.background, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(isHovering ? Color.accentColor.opacity(0.6) : Color.primary.opacity(0.1), lineWidth: 1)
        )
        .shadow(color: .black.opacity(isHovering ? 0.12 : 0.05), radius: isHovering ? 6 : 3, y: 2)
        .onHover { isHovering = $0 }
        .onTapGesture(count: 2) {
            if !isRebuilding && !isChangingIcon { onPlay() }
        }
        .onTapGesture(count: 1) { onConfigure() }
        .contextMenu {
            Button("Play", action: onPlay).disabled(isRunning || isRebuilding || isChangingIcon)
            if isRunning { Button(isStopping ? "Force Stop" : "Stop", role: .destructive, action: onStop) }
            Divider()
            Button("Settings, Cheats & Logs", action: onConfigure)
            Button(isChangingIcon ? "Changing Icon…" : "Change Icon…", action: onChangeIcon)
                .disabled(!canChangeIcon)
            Button("Reveal .app in Finder", action: onReveal)
            Divider()
            Button(rebuildLabel, action: onRebuild)
                .disabled(!canRebuild)
            Button("Clean Build Folder…", action: onClean)
                .disabled(!canClean)
            Divider()
            if canRemoveFromLibrary {
                Button("Remove from Library", role: .destructive, action: onRemoveFromLibrary)
            }
            Button("Move .app to Trash…", role: .destructive, action: onTrash)
                .disabled(!canTrash)
            if let freshness {
                Divider()
                Text(freshness.summary)
            }
        }
    }
}

@MainActor
func pickGameIconImage(for gameName: String) -> URL? {
    let panel = NSOpenPanel()
    panel.title = "Choose Icon for \(gameName)"
    panel.message = "Select a PNG, JPEG, WebP, HEIC, TIFF, or ICNS image. Non-square images are cropped to their center square."
    panel.prompt = "Set Icon"
    panel.canChooseFiles = true
    panel.canChooseDirectories = false
    panel.allowsMultipleSelection = false
    panel.allowedContentTypes = [.image, .icns]
    return panel.runModal() == .OK ? panel.url : nil
}

struct GameArtworkView: View {
    let iconURL: URL?
    var iconModificationDate: Date? = nil
    var revision: Int = 0
    let size: CGFloat

    var body: some View {
        let _ = iconModificationDate
        let _ = revision
        Group {
            if let iconURL, let data = try? Data(contentsOf: iconURL), let image = NSImage(data: data) {
                Image(nsImage: image)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fit)
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: size * 0.18, style: .continuous)
                        .fill(LinearGradient(colors: [.accentColor.opacity(0.25), .secondary.opacity(0.15)], startPoint: .topLeading, endPoint: .bottomTrailing))
                    Image(systemName: "gamecontroller.fill")
                        .font(.system(size: size * 0.38))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: size * 0.18, style: .continuous))
        .shadow(color: .black.opacity(0.14), radius: 4, y: 2)
    }
}
