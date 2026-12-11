// Drives the real windows in the visionOS simulator with the stub engine: Settings, Run, Settings again, close by Play, the curved screen,
// checking the guest's pause and resume counts after each step (the stub's "guest.state" label).
// XCUITest on the visionOS simulator delivers a tap aimed at an ornament to the window behind it (measured: the stub's flat view counted the touch),
// so these tests tap the harness-only in-window copy of the same ModeOrnament view ("inwindow." identifiers, DmVisionApp.swift VISION_SHELL),
// and check that the real ornament's buttons exist. The ornament's own hit-testing and its gaze expansion need a headset.
import XCTest

final class VisionShellUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments = ["--reset-settings"]
        app.launch()
    }

    private func waitState(_ prefix: String, file: StaticString = #filePath, line: UInt = #line) {
        let label = app.staticTexts["guest.state"]
        let ok = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label BEGINSWITH %@", prefix), object: label)
        XCTAssertEqual(XCTWaiter().wait(for: [ok], timeout: 10), .completed, "guest state was \(label.label)", file: file, line: line)
    }

    private var settingsButton: XCUIElement { app.buttons["inwindow.mode.settings"] }
    private var playButton: XCUIElement { app.buttons["inwindow.mode.play"] }
    private var runButton: XCUIElement { app.buttons["settings.run"] }

    private func ready() {
        XCTAssertTrue(app.buttons["mode.settings"].waitForExistence(timeout: 15), "the ornament's Settings button")
        XCTAssertTrue(app.buttons["mode.play"].exists, "the ornament's Play button")
        XCTAssertTrue(app.buttons["mode.play"].isSelected, "Play is highlighted while playing")
        XCTAssertTrue(settingsButton.waitForExistence(timeout: 5))
        waitState("running · pauses 0 · resumes 0")
    }

    func testSettingsRunSettingsAgain() {
        ready()

        settingsButton.tap()
        XCTAssertTrue(runButton.waitForExistence(timeout: 10), "Settings window opened")
        waitState("paused · pauses 1 · resumes 0")
        XCTAssertTrue(app.buttons["mode.settings"].isSelected, "Settings is highlighted while open")
        XCTAssertFalse(app.buttons["mode.play"].isSelected)

        runButton.tap()
        XCTAssertTrue(runButton.waitForNonExistence(timeout: 10), "Run closed the Settings window")
        waitState("running · pauses 1 · resumes 1")
        XCTAssertTrue(app.buttons["mode.play"].isSelected)

        settingsButton.tap()   // the old tray failed here: only the first click worked
        XCTAssertTrue(runButton.waitForExistence(timeout: 10), "Settings opened a second time")
        waitState("paused · pauses 2 · resumes 1")

        settingsButton.tap()   // Settings while Settings is open: still one window, no second pause
        sleep(1)
        XCTAssertEqual(app.buttons.matching(identifier: "settings.run").count, 1, "one Settings window")
        waitState("paused · pauses 2 · resumes 1")

        playButton.tap()
        XCTAssertTrue(runButton.waitForNonExistence(timeout: 10), "Play closed the Settings window")
        waitState("running · pauses 2 · resumes 2")

        for round in 3...5 {   // a few more round trips stay balanced
            settingsButton.tap()
            XCTAssertTrue(runButton.waitForExistence(timeout: 10), "round \(round)")
            runButton.tap()
            XCTAssertTrue(runButton.waitForNonExistence(timeout: 10), "round \(round)")
            waitState("running · pauses \(round) · resumes \(round)")
        }
    }

    func testCurvedScreenAppearsInsideThePlayWindow() {
        ready()
        settingsButton.tap()
        let curved = app.switches["settings.curved"]
        XCTAssertTrue(curved.waitForExistence(timeout: 10))
        if (curved.value as? String) != "1" { curved.tap() }
        let screen = app.descendants(matching: .any)["play.curved"]
        XCTAssertTrue(screen.waitForExistence(timeout: 10), "the curved screen is in the Play window")
        waitState("paused · pauses 1 · resumes 0 · touches 0 · curved")
        runButton.tap()
        waitState("running · pauses 1 · resumes 1 · touches 0 · curved")
        // Leave the harness flat for the next run.
        settingsButton.tap()
        XCTAssertTrue(curved.waitForExistence(timeout: 10))
        curved.tap()
        XCTAssertTrue(screen.waitForNonExistence(timeout: 10), "the curved screen goes away when turned off")
        runButton.tap()
        waitState("running · pauses 2 · resumes 2 · touches 0")
    }

    // 11 Dec 2026: turning the curve off while a mirrored frame was still on the GPU crashed the app in RealityKit's present completion
    // (VisionMirror). Flip the curve on and off many times with frames flowing; the app must still be running at the end.
    func testTogglingTheCurveRepeatedlyKeepsRunning() {
        ready()
        settingsButton.tap()
        let curved = app.switches["settings.curved"]
        XCTAssertTrue(curved.waitForExistence(timeout: 10))
        for _ in 0..<30 {
            curved.tap()
            Thread.sleep(forTimeInterval: 0.15)
        }
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(app.state, .runningForeground, "the app survived the curve going on and off")
        runButton.tap()
        waitState("running · pauses 1 · resumes 1 · touches 0")
    }
}
