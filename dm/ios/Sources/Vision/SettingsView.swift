// The Settings window. It opens in front of Play and the game keeps running behind it; Done, or any other close, only closes it
// (PlayerModel.settingsOpened / settingsClosed). Pausing is the Play button's job. Every control applies at once: the Play window reads the same model.
import SwiftUI
import UIKit

struct SettingsView: View {
    @Bindable var model: PlayerModel
    @Environment(\.dismissWindow) private var dismissWindow
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            HStack(spacing: 14) {
                if let icon = Self.gameIcon {
                    Image(uiImage: icon).resizable().frame(width: 56, height: 56)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(Self.gameName).font(.title2.weight(.semibold))
                    Text(model.paused ? "Paused" : "Running").font(.callout).foregroundStyle(.secondary)
                        .accessibilityIdentifier("settings.state")
                }
            }

            row("Dimming", "Darkens the room around the windows.") {
                Picker("Dimming", selection: $model.dimming) {
                    ForEach(Dimming.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                .accessibilityIdentifier("settings.dimming")
            }

            row("Curved screen", "Bends the picture inside the game window, edges toward you.") {
                Toggle("Curved screen", isOn: $model.curved)
                    .labelsHidden()
                    .accessibilityIdentifier("settings.curved")
            }

            row("Curvature", "From gentle to the strongest wrap the window has room for.") {
                Slider(value: $model.curveAmount, in: 0...1)
                    .disabled(!model.curved)
                    .accessibilityIdentifier("settings.curveAmount")
            }

            Spacer(minLength: 0)

            Button {
                Engine.log("settings: Done")
                model.settingsClosed()
                dismissWindow(id: SceneID.settings)
            } label: {
                Label("Done", systemImage: "checkmark").frame(maxWidth: .infinity)   // not "Run": closing Settings no longer starts anything
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .accessibilityIdentifier("settings.run")
        }
        .padding(28)
        .frame(width: 460, height: 520)
        .preferredSurroundingsEffect(model.dimming.effect)   // the effect follows the active scene, so both windows ask for it
        .onChange(of: scenePhase) { _, phase in Engine.log("settings window: \(phase)") }
        .onAppear {
            Engine.log("settings: window appeared")
            model.settingsOpened()
            if model.playGone { dismissWindow(id: SceneID.settings) }
        }
        // The Play window closed with Settings open: nothing is left to set, and the app's last window must be able to go, so close from here.
        .onChange(of: model.playGone) { _, gone in
            if gone { Engine.log("settings: the Play window is gone, closing"); dismissWindow(id: SceneID.settings) }
        }
        // Closing the Play window fires no onDisappear there (its scene just goes). front_vision.m sees that scene, and only that one, disconnect and
        // says so; the model's flag then closes this window (the onChange above). The session ends right after, so this is only tidiness.
        .onReceive(NotificationCenter.default.publisher(for: EngineNote.playClosed)) { _ in model.playWindowGone(true) }
        .onDisappear {
            Engine.log("settings: window closed")
            model.settingsClosed()
        }
    }

    private func row<Control: View>(_ title: String, _ detail: String, @ViewBuilder control: () -> Control) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.headline)
            Text(detail).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            control()
        }
    }

    private static var gameName: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String)
            ?? (Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String) ?? "Game"
    }

    private static var gameIcon: UIImage? {
        if let icons = Bundle.main.infoDictionary?["CFBundleIcons"] as? [String: Any],
           let primary = icons["CFBundlePrimaryIcon"] as? [String: Any],
           let files = primary["CFBundleIconFiles"] as? [String],
           let name = files.last, let image = UIImage(named: name) { return image }
        return UIImage(named: "AppIcon")
    }
}
