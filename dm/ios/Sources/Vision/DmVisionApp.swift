// visionOS player: two windows and one model.
// Play (Window "play") shows the game, flat in its UIKit Metal view or curved on a RealityKit mesh inside the same window (CurvedScreen.swift).
// A leading ornament holds Play and Settings (ModeOrnament.swift). Settings (Window "settings") opens in front of Play; while it is on screen
// the guest is paused (PlayerModel). There is no immersive space: dimming is the windows' preferredSurroundingsEffect.
import SwiftUI
import UIKit

@main
struct DmVisionApp: App {
    @State private var model: PlayerModel

    init() {
        _ = front_player_prepare()   // main.m: log, environment and preload, before any view asks for the game controller
        _model = State(initialValue: PlayerModel(guest: EngineGuest()))
    }

    var body: some Scene {
        Window("Play", id: SceneID.play) {
            PlayWindow(model: model)
        }
        .windowStyle(.plain)
        .defaultSize(width: 1280, height: 720)

        Window("Settings", id: SceneID.settings) {
            SettingsView(model: model)
        }
        .windowResizability(.contentSize)
        .defaultLaunchBehavior(.suppressed)
        .restorationBehavior(.disabled)
        .defaultWindowPlacement { _, _ in WindowPlacement(.utilityPanel) }
    }
}

extension Dimming {
    var effect: SurroundingsEffect? {
        switch self {
        case .off: return nil
        case .semiDark: return .semiDark
        case .dark: return .dark
        }
    }
}

struct PlayWindow: View {
    @Bindable var model: PlayerModel
    @Environment(\.dismissWindow) private var dismissWindow
    @Environment(\.scenePhase) private var scenePhase
    @State private var shaper = WindowShaper()
    @State private var curveEdgeDepth: CGFloat = 0

    // The curved screen's edges stand in front of the window plane, and seen from in front they cover a strip just outside the window's
    // left edge, where the tray sits. The tray moves out by that strip: roughly 0.6 of the edge depth for a viewer a metre or two away.
    private var trayClearance: CGFloat { curvedShowing ? curveEdgeDepth * 0.6 + 12 : 0 }

    private var curvedShowing: Bool { model.curved && model.gameRunning }

    var body: some View {
        ZStack {
            GameHostView { shaper.scene = $0 }
            if curvedShowing {
                CurvedScreen(model: model, edgeDepth: $curveEdgeDepth)
            }
        }
        .background(curvedShowing ? Color.clear : Color.black)
        #if VISION_SHELL
        // Simulator harness only (dm/ios/tests/vision): XCUITest on the visionOS simulator delivers taps aimed at an ornament to the window
        // behind it, so the UI test drives this in-window copy of the same tray. The app itself never compiles this. It gets its own strip
        // under the picture, so neither the flat view nor the curved screen sits over it.
        .safeAreaInset(edge: .bottom) {
            if model.gameRunning { ModeOrnament(model: model, idPrefix: "inwindow.").padding(12) }
        }
        #endif
        .ornament(visibility: model.gameRunning ? .visible : .hidden, attachmentAnchor: .scene(.leading), contentAlignment: .trailing) {
            ModeOrnament(model: model).padding(.trailing, trayClearance)
        }
        .preferredSurroundingsEffect(model.dimming.effect)
        .onChange(of: curvedShowing, initial: true) { _, on in Engine.showCurved(on) }
        .onChange(of: model.pictureAspect) { _, aspect in shaper.shape(aspect: aspect) }
        .onChange(of: scenePhase) { _, phase in
            Engine.log("play window: \(phase)")
            Engine.focus(phase)
        }
        .onReceive(NotificationCenter.default.publisher(for: EngineNote.play)) { _ in
            model.gameStarted()
            shaper.shape(aspect: model.pictureAspect)
        }
        .onReceive(NotificationCenter.default.publisher(for: EngineNote.picture)) { note in
            let w = (note.userInfo?["w"] as? NSNumber)?.doubleValue ?? 0
            let h = (note.userInfo?["h"] as? NSNumber)?.doubleValue ?? 0
            model.notePicture(width: w, height: h)
        }
        .onReceive(NotificationCenter.default.publisher(for: EngineNote.hdr)) { _ in model.frameFormatChanged() }
        .onDisappear {
            // The game window closed: Settings has nothing left to sit in front of.
            dismissWindow(id: SceneID.settings)
            model.settingsClosed()
        }
    }
}

// Keeps the Play window at the picture's shape and lets it resize only uniformly, so the picture never letterboxes.
@MainActor
final class WindowShaper {
    weak var scene: UIWindowScene?
    private var shapedAspect: Double = 0

    func shape(aspect: Double) {
        guard let scene, aspect > 0.2, abs(aspect - shapedAspect) > 0.001 else { return }
        shapedAspect = aspect
        let width = max(scene.effectiveGeometry.coordinateSpace.bounds.width, 400)
        let prefs = UIWindowScene.GeometryPreferences.Vision(size: CGSize(width: width, height: width / aspect),
                                                             minimumSize: CGSize(width: 400, height: 400 / aspect),
                                                             maximumSize: CGSize(width: 4000, height: 4000 / aspect),
                                                             resizingRestrictions: .uniform)
        scene.requestGeometryUpdate(prefs) { error in Engine.log("window shape: \(error.localizedDescription)") }
    }
}
