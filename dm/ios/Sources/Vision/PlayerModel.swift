// The visionOS player's state, owned once by the App and shared by its two windows (DmVisionApp.swift).
// Mode is derived from the Settings window: its appearance means Settings, its disappearance (Run, the window's close button, or any other route) means Play.
// The guest is paused exactly once on the way into Settings and resumed exactly once on the way out, through GuestControl (EngineBridge.swift in the app,
// a counting fake in the tests). Nothing here calls the engine directly, so the transitions run in unit tests without a game.
import Foundation
import Observation

enum PlayerMode: String, Sendable {
    case play
    case settings
}

// How dark the room around the windows gets (preferredSurroundingsEffect). Off leaves passthrough alone.
enum Dimming: String, CaseIterable, Identifiable, Sendable {
    case off
    case semiDark
    case dark

    var id: String { rawValue }

    var title: String {
        switch self {
        case .off: return "Off"
        case .semiDark: return "Dim"
        case .dark: return "Dark"
        }
    }
}

@MainActor
protocol GuestControl: AnyObject {
    // On: the guest clock parks (front_vision.m vision_settings_pause, DM_CLOCK_VISION_UI). Off: it runs again.
    func setSettingsPause(_ on: Bool)
}

@MainActor
@Observable
final class PlayerModel {
    // Settings while the Settings window is on screen, Play otherwise.
    private(set) var mode: PlayerMode = .play
    // True once the game view exists and the guest is starting (front_vision.m startGame posts dm.vision.play). The ornament shows only then.
    private(set) var gameRunning = false
    // Whether this model has parked the guest clock. Changes only through syncPause, so each direction calls the guest once.
    private(set) var paused = false
    // The presented picture's width / height (front_picture_shape), for the window's shape and the curved mesh.
    var pictureAspect: Double = 16.0 / 9.0
    // Bumped when the presented frame's format changes (HDR on or off), so the curved mesh makes a matching texture.
    private(set) var frameGeneration = 0

    var dimming: Dimming { didSet { if dimming != oldValue { save() } } }
    var curved: Bool { didSet { if curved != oldValue { save() } } }
    // 0 is flat, 1 the strongest wrap the window allows (curve_geom.c dm_curve_radius_for).
    var curveAmount: Double {
        didSet {
            let clamped = Self.clamp(curveAmount)
            if clamped != curveAmount { curveAmount = clamped; return }
            if curveAmount != oldValue { save() }
        }
    }

    static let defaultCurveAmount = 0.5
    static let defaultDimming = Dimming.semiDark

    @ObservationIgnored private let guest: GuestControl
    @ObservationIgnored private let defaults: UserDefaults

    init(guest: GuestControl, defaults: UserDefaults = .standard) {
        self.guest = guest
        self.defaults = defaults
        dimming = defaults.string(forKey: Keys.dimming).flatMap(Dimming.init(rawValue:)) ?? Self.defaultDimming
        curved = defaults.bool(forKey: Keys.curved)
        curveAmount = defaults.object(forKey: Keys.curveAmount) == nil ? Self.defaultCurveAmount : Self.clamp(defaults.double(forKey: Keys.curveAmount))
    }

    // The game presented its first frame. If Settings is already open, the pause starts now.
    func gameStarted() {
        guard !gameRunning else { return }
        gameRunning = true
        syncPause()
    }

    // The Settings window appeared. Idempotent: a second call is not a second pause.
    func settingsOpened() {
        mode = .settings
        syncPause()
    }

    // The Settings window went away, by Run, by its close button, or because the app is closing. Idempotent.
    func settingsClosed() {
        mode = .play
        syncPause()
    }

    func notePicture(width: Double, height: Double) {
        guard width > 1, height > 1 else { return }
        pictureAspect = width / height
    }

    func frameFormatChanged() { frameGeneration += 1 }

    private func syncPause() {
        let want = mode == .settings && gameRunning
        guard want != paused else { return }
        paused = want
        guest.setSettingsPause(want)
    }

    private func save() {
        defaults.set(dimming.rawValue, forKey: Keys.dimming)
        defaults.set(curved, forKey: Keys.curved)
        defaults.set(curveAmount, forKey: Keys.curveAmount)
    }

    private static func clamp(_ value: Double) -> Double {
        guard value.isFinite else { return defaultCurveAmount }
        return min(max(value, 0), 1)
    }

    private enum Keys {
        static let dimming = "vision.dimming"
        static let curved = "vision.curved"
        static let curveAmount = "vision.curveAmount"
    }
}
