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
                                placeholder: "Path to nxnative checkout",
                                text: $state.repoRootPath,
                                chooseDirectories: true
                            ) {
                                state.runHealthCheck()
                            }

                            pathRow(
                                title: "Python 3 Path",
                                placeholder: "/opt/homebrew/bin/python3",
                                text: $state.pythonPath,
                                chooseDirectories: false
                            ) {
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
                }
                .padding(20)
            }
        }
    }

    private func pathRow(
        title: String,
        placeholder: String,
        text: Binding<String>,
        chooseDirectories: Bool,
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
                panel.canChooseFiles = !chooseDirectories
                panel.canChooseDirectories = chooseDirectories
                if panel.runModal() == .OK, let url = panel.url {
                    text.wrappedValue = url.path
                    onChanged()
                }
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
