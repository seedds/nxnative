import AppKit
import NxNativeCore
import SwiftUI

struct AppSettingsView: View {
    @Bindable var state: AppState
    let onClose: () -> Void
    @State private var cloudAppliedFeedback = false

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Settings")
                    .font(.title3.weight(.semibold))
                Spacer()
                Button("Done", action: onClose)
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    GroupBox("Paths") {
                        VStack(alignment: .leading, spacing: 10) {
                            pathRow(
                                title: "Repository Root",
                                placeholder: state.hasBundledRepo ? "Built-in (bundled with NxNative.app)" : "Path to nxnative checkout",
                                text: $state.repoRootPath,
                                chooseDirectories: true,
                                trailingButton: state.hasBundledRepo && !state.repoRootPath.isEmpty
                                    ? ("Use Bundled", { state.useBundledRepo() })
                                    : nil
                            ) {
                                state.runHealthCheck()
                            }

                            if state.hasBundledRepo && state.repoRootPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                if state.isPreparingBundledRepo {
                                    Text("Preparing built-in nxnative build files…")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                } else if let err = state.bundledRepoError {
                                    Text(err)
                                        .font(.caption)
                                        .foregroundStyle(.red)
                                } else {
                                    let commitNote = state.bundledCommit.map { " (\($0))" } ?? ""
                                    Text("Using built-in nxnative build files\(commitNote). Leave empty to use the bundled copy, or choose a local checkout to override.")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }

                            // A venv folder or an interpreter. Symlinks are kept: a venv's bin/python3 is a
                            // symlink to its base interpreter, which lacks the venv's packages.
                            pathRow(
                                title: "Python 3 Path",
                                placeholder: "venv folder, or /opt/homebrew/bin/python3",
                                text: $state.pythonPath,
                                chooseFiles: true,
                                chooseDirectories: true,
                                keepSymlinks: true,
                                selection: RepoLocator.pythonPath(forSelection:)
                            ) {
                                // A typed venv folder becomes its bin/python3; an explicit interpreter path is kept as given.
                                let typed = state.pythonPath.trimmingCharacters(in: .whitespacesAndNewlines)
                                if !typed.isEmpty {
                                    let picked = RepoLocator.pythonPath(forSelection: URL(fileURLWithPath: typed))
                                    if picked != state.pythonPath {
                                        state.pythonPath = picked
                                    }
                                }
                                state.runHealthCheck()
                            }

                            pathRow(
                                title: "Default prod.keys",
                                placeholder: "Optional default for Switch 1 builds",
                                text: $state.defaultKeysPath,
                                chooseDirectories: false
                            ) {
                                if state.buildConfig.keysPath.isEmpty {
                                    state.buildConfig.keysPath = state.defaultKeysPath
                                }
                            }
                        }
                        .padding(6)
                    }

                    GroupBox("Build Folders") {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Used by every build that leaves Output or Work Dir empty. Both folders must exist when a build starts, so a drive that is not connected stops the build instead of filling your startup disk.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                            pathRow(
                                title: "Apps Folder",
                                placeholder: "Default: beside the build folder",
                                text: $state.appsFolder,
                                chooseDirectories: true
                            ) {
                                // its apps show in the library
                                if !state.appsFolder.isEmpty {
                                    state.addLibraryFolder(URL(fileURLWithPath: state.appsFolder))
                                }
                            }
                            pathRow(
                                title: "Builds Folder",
                                placeholder: "Default: the input's folder",
                                text: $state.buildsFolder,
                                chooseDirectories: true
                            ) {}
                            Text("Each game builds in <Builds Folder>/<title ID>_build.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(6)
                    }

                    GroupBox("Library Scan Folders") {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(state.libraryFolders, id: \.self) { folder in
                                HStack {
                                    Image(systemName: "folder").foregroundStyle(.secondary)
                                    Text(folder)
                                        .font(.caption.monospaced())
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                    Spacer()
                                    Button(role: .destructive) {
                                        state.removeLibraryFolder(folder)
                                    } label: {
                                        Image(systemName: "trash")
                                    }
                                    .buttonStyle(.borderless)
                                }
                            }

                            HStack {
                                Button {
                                    pickLibraryFolder()
                                } label: {
                                    Label("Add Folder…", systemImage: "folder.badge.plus")
                                }
                                .controlSize(.small)

                                Button("Rescan") {
                                    state.refreshLibrary()
                                }
                                .controlSize(.small)
                            }
                        }
                        .padding(6)
                    }

                    GroupBox("Shared Cloud Saves Folder") {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Applies one cloud saves folder (<title ID>/save.dmsync) to every built Mac app in your library.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            HStack(spacing: 8) {
                                TextField("Folder path or 'icloud'", text: $state.globalCloudSavesFolder)
                                    .textFieldStyle(.roundedBorder)
                                Button("Choose…") {
                                    let panel = NSOpenPanel()
                                    panel.canChooseFiles = false
                                    panel.canChooseDirectories = true
                                    if panel.runModal() == .OK, let url = panel.url {
                                        state.globalCloudSavesFolder = url.path
                                    }
                                }
                                Button("iCloud") {
                                    state.globalCloudSavesFolder = "icloud"
                                }
                            }
                            HStack {
                                Button("Apply to All \(state.games.count) Games") {
                                    state.applyGlobalCloudSavesToAllGames()
                                    cloudAppliedFeedback = true
                                }
                                .controlSize(.small)
                                .disabled(state.games.isEmpty)

                                if cloudAppliedFeedback {
                                    Text("Updated cloudSaves.folder for all library apps.")
                                        .font(.caption)
                                        .foregroundStyle(.green)
                                }
                            }
                        }
                        .padding(6)
                    }

                    GroupBox("App Updates") {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("NxNative.app \(state.currentAppVersion)")
                                        .font(.subheadline.weight(.medium))
                                    Text(updateSummaryText)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                if let release = state.updateStatus.availableRelease {
                                    Button("Update…") {
                                        onClose()
                                        state.showingUpdateSheet = true
                                    }
                                    .buttonStyle(.borderedProminent)
                                    .controlSize(.small)
                                    .help("Update to \(release.version)")
                                }
                                Button("Check for Updates") {
                                    onClose()
                                    state.checkForUpdates(userInitiated: true)
                                }
                                .controlSize(.small)
                                .disabled(state.updateStatus.isBusy)
                            }
                        }
                        .padding(6)
                    }
                }
                .padding(20)
            }
        }
    }

    private var updateSummaryText: String {
        switch state.updateStatus {
        case .idle: return "Checks GitHub Releases automatically on launch."
        case .checking: return "Checking GitHub Releases…"
        case .upToDate: return "You are running the latest release."
        case .available(let r): return "Version \(r.version) is available."
        case .downloading(let r, let frac, _, _):
            return frac.map { "Downloading \(r.version) (\(Int(($0 * 100).rounded()))%)…" } ?? "Downloading \(r.version)…"
        case .installing(_, let stage): return stage
        case .readyToOpenDMG(let r, _, _): return "Downloaded \(r.assetName). Open the DMG to install."
        case .failed(let msg): return msg
        }
    }

    private func pathRow(
        title: String,
        placeholder: String,
        text: Binding<String>,
        chooseFiles: Bool? = nil,
        chooseDirectories: Bool,
        keepSymlinks: Bool = false,
        selection: @escaping (URL) -> String = { $0.path },
        trailingButton: (title: String, action: () -> Void)? = nil,
        onChanged: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 10) {
            Text(title)
                .font(.subheadline)
                .frame(width: 120, alignment: .leading)
            TextField(placeholder, text: text)
                .textFieldStyle(.roundedBorder)
                .onSubmit { onChanged() }
            Button("Choose…") {
                let panel = NSOpenPanel()
                panel.canChooseFiles = chooseFiles ?? !chooseDirectories
                panel.canChooseDirectories = chooseDirectories
                if keepSymlinks {
                    panel.resolvesAliases = false
                    panel.showsHiddenFiles = true  // .venv
                }
                if panel.runModal() == .OK, let url = panel.url {
                    text.wrappedValue = selection(url)
                    onChanged()
                }
            }
            if let trailingButton {
                Button(trailingButton.title, action: trailingButton.action)
            }
        }
    }

    private func pickLibraryFolder() {
        let panel = NSOpenPanel()
        panel.title = "Add Library Scan Folder"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            state.addLibraryFolder(url)
        }
    }
}
