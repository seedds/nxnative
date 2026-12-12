// visionOS player: two windows and one model.
// Play (Window "play") shows the game, flat in its UIKit Metal view or curved on a RealityKit mesh inside the same window (CurvedScreen.swift).
// A leading ornament holds Play/Pause and Settings (ModeOrnament.swift). Settings (Window "settings") opens in front of Play; the game keeps running
// behind it, and only the Play button pauses (PlayerModel). There is no immersive space: dimming is the windows' preferredSurroundingsEffect.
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
        // Default (glass) style: the glass is what gives a window its floor shadow; .plain had none.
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
    @Environment(\.physicalMetrics) private var metrics
    // The Play window's content size in points, for the tray to follow the curved screen's edge (PlayLayout.trayFollow).
    @State private var contentSize = CGSize.zero
    private var curvedShowing: Bool { model.curved && model.gameRunning }
    // Curved, how far the tray moves with the curved screen's left edge, forwards and right, keeping trayGap from it (PlayLayout.trayFollow).
    // Flat, none. The curvature is not animated anywhere, so the tray is not either: it follows the slider as the mesh does.
    private var trayFollow: (dx: CGFloat, dz: CGFloat) {
        guard curvedShowing else { return (0, 0) }
        return PlayLayout.trayFollow(windowWidth: contentSize.width, windowHeight: contentSize.height, aspect: model.pictureAspect,
                                     amount: model.curveAmount, metrics: metrics)
    }

    var body: some View {
        ZStack {
            // A point in front of the window glass: on it, the two z-fight.
            GameHostView { shaper.scene = $0 }.offset(z: 1)
            if curvedShowing {
                CurvedScreen(model: model)
            }
        }
        // One depth for the window's content whatever the mode: turning the curve on must not change the scene's bounds (the window may move,
        // the controls may go, when content depth changes). Content is at the back, on the glass, and comes forward at most this far.
        .frame(depth: PlayLayout.sceneDepth, alignment: .back)
        .onGeometryChange3D(for: CGSize.self, of: { CGSize(width: $0.size.width, height: $0.size.height) }) { contentSize = $0 }
        .onGeometryChange3D(for: [Int].self, of: { [Int($0.size.width), Int($0.size.height), Int($0.size.depth)] }) { size in
            Engine.log("play window: content \(size[0]) x \(size[1]) pt, \(size[2]) pt deep, \(curvedShowing ? "curved" : "flat")")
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
        // The anchor is the window's left edge (x = 0) moved right by the curve's dx, so the whole ornament frame moves, unclipped; dz and the
        // standoff are the tray's depth: forward with the curve's edge, back by the distance visionOS floats an ornament in front of its anchor.
        .ornament(visibility: model.gameRunning ? .visible : .hidden,
                  attachmentAnchor: .scene(UnitPoint(x: contentSize.width > 0 ? trayFollow.dx / contentSize.width : 0, y: 0.5)),
                  contentAlignment: .trailing) {
            ModeOrnament(model: model).padding(.trailing, PlayLayout.trayGap)
                .offset(z: trayFollow.dz - PlayLayout.trayStandoff)
        }
        .preferredSurroundingsEffect(model.dimming.effect)
        .onChange(of: curvedShowing, initial: true) { _, on in Engine.showCurved(on) }
        .onChange(of: (model.curveAmount * 100).rounded()) { _, percent in Engine.log("curved: curvature \(Int(percent)) %") }
        .onChange(of: model.pictureAspect) { _, aspect in shaper.shape(aspect: aspect) }
        .onChange(of: scenePhase) { _, phase in
            Engine.log("play window: \(phase)")
            Engine.focus(phase)
            // Not playWindowGone here: Play can pass through the background while still open (opening Settings did, and Settings then closed
            // itself as soon as it appeared). Only the window's own disappearance counts.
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
        .onAppear { model.playWindowGone(false) }
        .onDisappear {
            // The game window closed: Settings has nothing left to sit in front of. It also closes itself (playGone), which does not depend on this
            // dying scene's dismissWindow still working: closing the Play window with Settings open left Settings behind, unclosable.
            model.playWindowGone(true)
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
