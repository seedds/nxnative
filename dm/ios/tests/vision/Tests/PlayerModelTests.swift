// PlayerModel's transitions and the exact number of guest pause and resume calls they make. No engine: a counting GuestControl stands in.
import XCTest
@testable import VisionShell

@MainActor
private final class CountingGuest: GuestControl {
    var calls: [Bool] = []
    var pauses: Int { calls.filter { $0 }.count }
    var resumes: Int { calls.filter { !$0 }.count }
    func setSettingsPause(_ on: Bool) { calls.append(on) }
}

@MainActor
final class PlayerModelTests: XCTestCase {
    private var defaults: UserDefaults!
    private var suite: String!

    override func setUp() {
        super.setUp()
        suite = "PlayerModelTests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suite)
        super.tearDown()
    }

    private func running() -> (PlayerModel, CountingGuest) {
        let guest = CountingGuest()
        let model = PlayerModel(guest: guest, defaults: defaults)
        model.gameStarted()
        return (model, guest)
    }

    func testStartsInPlayUnpaused() {
        let (model, guest) = running()
        XCTAssertEqual(model.mode, .play)
        XCTAssertFalse(model.paused)
        XCTAssertEqual(guest.calls, [])
    }

    func testSettingsThenRunPausesOnceAndResumesOnce() {
        let (model, guest) = running()
        model.settingsOpened()
        XCTAssertEqual(model.mode, .settings)
        XCTAssertTrue(model.paused)
        model.settingsClosed()
        XCTAssertEqual(model.mode, .play)
        XCTAssertFalse(model.paused)
        XCTAssertEqual(guest.calls, [true, false])
    }

    // Regression: the old tray only worked for the first click. Every round trip must work and stay balanced.
    func testRepeatedRoundTripsStayBalanced() {
        let (model, guest) = running()
        for _ in 0..<5 {
            model.settingsOpened()
            XCTAssertEqual(model.mode, .settings)
            model.settingsClosed()
            XCTAssertEqual(model.mode, .play)
        }
        XCTAssertEqual(guest.pauses, 5)
        XCTAssertEqual(guest.resumes, 5)
        XCTAssertEqual(guest.calls, Array(repeating: [true, false], count: 5).flatMap { $0 })
    }

    // Run calls settingsClosed, and the window's onDisappear calls it again: still one resume.
    func testDuplicateCallsDoNotDoubleCount() {
        let (model, guest) = running()
        model.settingsOpened()
        model.settingsOpened()
        model.settingsClosed()
        model.settingsClosed()
        XCTAssertEqual(guest.calls, [true, false])
    }

    // Closing the Settings window by its close button (only onDisappear fires) resumes too.
    func testCloseByAnyRouteResumes() {
        let (model, guest) = running()
        model.settingsOpened()
        model.settingsClosed()   // the only call the close button makes, through onDisappear
        XCTAssertFalse(model.paused)
        XCTAssertEqual(guest.resumes, 1)
        model.settingsOpened()   // and Settings opens again afterwards
        XCTAssertTrue(model.paused)
        XCTAssertEqual(guest.pauses, 2)
    }

    func testPlayWhileAlreadyPlayingDoesNothing() {
        let (model, guest) = running()
        model.settingsClosed()
        XCTAssertEqual(guest.calls, [])
    }

    // Settings opened before the game started pauses only when the game starts, once.
    func testSettingsBeforeGameStartPausesAtStart() {
        let guest = CountingGuest()
        let model = PlayerModel(guest: guest, defaults: defaults)
        model.settingsOpened()
        XCTAssertEqual(guest.calls, [])
        model.gameStarted()
        XCTAssertEqual(guest.calls, [true])
        model.gameStarted()
        XCTAssertEqual(guest.calls, [true])
        model.settingsClosed()
        XCTAssertEqual(guest.calls, [true, false])
    }

    func testSettingsPersistAndClamp() {
        let (model, _) = running()
        model.dimming = .dark
        model.curved = true
        model.curveAmount = 3
        XCTAssertEqual(model.curveAmount, 1)
        model.curveAmount = -1
        XCTAssertEqual(model.curveAmount, 0)
        model.curveAmount = 0.25
        let again = PlayerModel(guest: CountingGuest(), defaults: defaults)
        XCTAssertEqual(again.dimming, .dark)
        XCTAssertTrue(again.curved)
        XCTAssertEqual(again.curveAmount, 0.25, accuracy: 1e-9)
    }

    func testDefaults() {
        let model = PlayerModel(guest: CountingGuest(), defaults: defaults)
        XCTAssertEqual(model.dimming, PlayerModel.defaultDimming)
        XCTAssertFalse(model.curved)
        XCTAssertEqual(model.curveAmount, PlayerModel.defaultCurveAmount)
    }

    func testCurveSettingsDoNotTouchThePause() {
        let (model, guest) = running()
        model.curved = true
        model.curveAmount = 0.8
        model.dimming = .off
        XCTAssertEqual(guest.calls, [])
    }
}
