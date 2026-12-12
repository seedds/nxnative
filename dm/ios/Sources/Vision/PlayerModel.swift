// The visionOS player's state, owned once by the App and shared by its two windows (DmVisionApp.swift).
// Mode is derived from the Settings window: its appearance means Settings, its disappearance (Done, the window's close button, or any other route) means Play.
// The Play button toggles the pause: the guest is paused exactly once on the way in and resumed exactly once on the way out, through GuestControl (EngineBridge.swift
// in the app, a counting fake in the tests). Settings does not pause: the game runs behind it, and opening or closing it never changes a pause the person chose.
// Nothing here calls the engine directly, so the transitions run in unit tests without a game.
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
    // On: the guest clock and its sound park (front_vision.m vision_pause, DM_CLOCK_VISION_UI). Off: they run again.
    func setPaused(_ on: Bool)
    // The Settings window is open or closed (front_vision.m vision_settings_open): the game keeps its focus while Play sits inactive behind it.
    func setSettingsOpen(_ on: Bool)
}

@MainActor
@Observable
final class PlayerModel {
    // Settings while the Settings window is on screen, Play otherwise.
    private(set) var mode: PlayerMode = .play
    // True once the game view exists and the guest is starting (front_vision.m startGame posts dm.vision.play). The ornament shows only then.
    private(set) var gameRunning = false
    // The person paused with the Play button. Only the button changes it, so Settings opening or closing cannot undo it.
    private(set) var userPaused = false
    // Whether this model has parked the guest. Changes only through syncPause, so each direction calls the guest once.
    private(set) var paused = false
    // Whether the guest was told Settings is open. Changes only through syncSettings, for the same once-per-transition rule.
    @ObservationIgnored private var settingsReported = false
    // The presented picture's width / height (front_picture_shape), for the window's shape and the curved mesh.
    var pictureAspect: Double = 16.0 / 9.0
    // Bumped when the presented frame's format changes (HDR on or off), so the curved mesh makes a matching texture.
    private(set) var frameGeneration = 0
    // The frame-rate counter (DM_SHOW_FPS): shown or not, and its latest rate in whole frames a second, nil before the first second is counted
    // (front_vision.m vision_fps_state, dm.vision.fps / dm.vision.fpsShown).
    private(set) var fpsShown = false
    private(set) var fps: Int?

    func noteFPS(shown: Bool, fps: Int?) {
        if shown != fpsShown { fpsShown = shown }
        if fps != self.fps { self.fps = fps }
    }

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

    // The game presented its first frame.
    func gameStarted() {
        guard !gameRunning else { return }
        gameRunning = true
    }

    // The Play button: pause the running game, or let a paused one run. Before the game exists there is nothing to pause.
    func togglePause() {
        guard gameRunning else { return }
        userPaused.toggle()
        syncPause()
    }

    // The Settings window appeared. Idempotent: a second call tells the guest nothing new.
    func settingsOpened() {
        mode = .settings
        syncSettings()
    }

    // The Settings window went away, by Done, by its close button, or because the app is closing. Idempotent.
    func settingsClosed() {
        mode = .play
        syncSettings()
    }

    // The Play window was closed or went to the background (true), or is back (false). The Settings window watches it and closes itself.
    private(set) var playGone = false
    func playWindowGone(_ gone: Bool) { if gone != playGone { playGone = gone } }

    func notePicture(width: Double, height: Double) {
        guard width > 1, height > 1 else { return }
        pictureAspect = width / height
    }

    func frameFormatChanged() { frameGeneration += 1 }

    private func syncPause() {
        let want = userPaused && gameRunning
        guard want != paused else { return }
        paused = want
        guest.setPaused(want)
    }

    private func syncSettings() {
        let open = mode == .settings
        guard open != settingsReported else { return }
        settingsReported = open
        guest.setSettingsOpen(open)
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
