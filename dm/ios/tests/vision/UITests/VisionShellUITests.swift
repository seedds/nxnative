// Drives the real windows in the visionOS simulator with the stub engine: Settings (which must not pause), the Play button's pause and resume, Done, the curved screen,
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

    func testSettingsKeepsRunningAndPlayToggles() {
        ready()

        settingsButton.tap()
        XCTAssertTrue(runButton.waitForExistence(timeout: 10), "Settings window opened")
        waitState("running · pauses 0 · resumes 0")   // Settings does not pause
        XCTAssertTrue(app.buttons["mode.settings"].isSelected, "Settings is highlighted while open")
        XCTAssertFalse(app.buttons["mode.play"].isSelected)

        playButton.tap()   // pause with Settings still open
        waitState("paused · pauses 1 · resumes 0")
        XCTAssertTrue(runButton.exists, "Play leaves the Settings window open")

        runButton.tap()   // Done: closing Settings does not resume a chosen pause
        XCTAssertTrue(runButton.waitForNonExistence(timeout: 10), "Done closed the Settings window")
        waitState("paused · pauses 1 · resumes 0")
        XCTAssertTrue(app.buttons["mode.play"].isSelected)

        settingsButton.tap()   // opening it again does not either
        XCTAssertTrue(runButton.waitForExistence(timeout: 10), "Settings opened a second time")
        waitState("paused · pauses 1 · resumes 0")

        settingsButton.tap()   // Settings while Settings is open: still one window
        sleep(1)
        XCTAssertEqual(app.buttons.matching(identifier: "settings.run").count, 1, "one Settings window")

        playButton.tap()   // Play resumes
        waitState("running · pauses 1 · resumes 1")

        for _ in 1...3 {   // a few more round trips change nothing
            runButton.tap()
            XCTAssertTrue(runButton.waitForNonExistence(timeout: 10))
            settingsButton.tap()
            XCTAssertTrue(runButton.waitForExistence(timeout: 10))
            waitState("running · pauses 1 · resumes 1")
        }
        runButton.tap()
    }

    func testCurvedScreenAppearsInsideThePlayWindow() {
        ready()
        settingsButton.tap()
        let curved = app.switches["settings.curved"]
        XCTAssertTrue(curved.waitForExistence(timeout: 10))
        if (curved.value as? String) != "1" { curved.tap() }
        let screen = app.descendants(matching: .any)["play.curved"]
        XCTAssertTrue(screen.waitForExistence(timeout: 10), "the curved screen is in the Play window")
        waitState("running · pauses 0 · resumes 0 · touches 0 · curved")
        runButton.tap()
        waitState("running · pauses 0 · resumes 0 · touches 0 · curved")
        // Frames reach the curved screen: the stub presents like the headset (2560x1440, an event after the frame) and shows the mirror's count.
        let label = app.staticTexts["guest.state"]
        let mirrored = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label MATCHES %@", ".*mirrored [0-9]{2,}.*"), object: label)
        XCTAssertEqual(XCTWaiter().wait(for: [mirrored], timeout: 10), .completed, "frames copied to the curve: \(label.label)")
        // Leave the harness flat for the next run.
        settingsButton.tap()
        XCTAssertTrue(curved.waitForExistence(timeout: 10))
        curved.tap()
        XCTAssertTrue(screen.waitForNonExistence(timeout: 10), "the curved screen goes away when turned off")
        runButton.tap()
        waitState("running · pauses 0 · resumes 0 · touches 0")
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
        waitState("running · pauses 0 · resumes 0 · touches 0")
    }

    // 11 Dec 2026: with the curve already on at launch, the curved screen stayed black in about half of all starts (the headset showed the
    // same): the mirror asked the DrawableQueue for a drawable before RealityKit had taken its texture in, and the queue then refused every
    // frame. Start with the curve on several times; frames must reach it every time.
    func testCurveOnAtLaunchShowsFrames() {
        for start in 1...4 {
            app.terminate()
            app.launchArguments = ["-vision.curved", "YES", "-vision.curveAmount", start % 2 == 0 ? "1.0" : "0.15"]
            app.launch()
            let label = app.staticTexts["guest.state"]
            XCTAssertTrue(label.waitForExistence(timeout: 15))
            let mirrored = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label MATCHES %@", ".*curved · mirrored [0-9]{2,}.*"), object: label)
            XCTAssertEqual(XCTWaiter().wait(for: [mirrored], timeout: 10), .completed, "start \(start): frames copied to the curve: \(label.label)")
        }
    }

    // The curve is laid out with one depth, PlayLayout.sceneDepth (200 pt), at any curvature (on the headset the window jumped and its controls went
    // when the depth followed the curve). The real tray follows the curved screen's left edge, which moves right as the chord shrinks, so its x grows
    // with the curvature and is unchanged at curvature 0; its y never changes.
    // The depth is read from the curve's own GeometryReader3D (CurvedScreen.swift shows it as play.curved.depth in this harness only). A flat window has
    // no curve to read, and onGeometryChange3D on its root content reports depth 0 in the simulator (the headset reports the real depth in its log:
    // "play window: content ... pt deep"), so flat is checked by the tray's position only.
    func testSceneDepthAndTrayStayPutWhateverTheCurvature() {
        func read(_ args: [String]) -> (depth: Int?, tray: CGRect) {
            app.terminate()
            app.launchArguments = args
            app.launch()
            let tray = app.buttons["mode.settings"]
            XCTAssertTrue(tray.waitForExistence(timeout: 15))
            Thread.sleep(forTimeInterval: 3)   // the curve and its queue settle
            let curve = app.staticTexts["play.curved.depth"]
            let depth = curve.exists ? Int(curve.label.split(separator: " ").last ?? "") : nil
            return (depth, tray.frame)
        }
        let flat = read(["--reset-settings"])
        XCTAssertNil(flat.depth, "flat: no curve in the window")
        for amount in ["0.0", "0.3", "1.0"] {
            let curved = read(["-vision.curved", "YES", "-vision.curveAmount", amount])
            XCTAssertEqual(curved.depth, 200, "curved at \(amount): the curve is laid out with PlayLayout.sceneDepth")
            if amount == "0.0" { XCTAssertEqual(curved.tray.minX, flat.tray.minX, accuracy: 1, "tray x at \(amount)") }
            else { XCTAssertGreaterThan(curved.tray.minX, flat.tray.minX + 1, "tray x follows the edge right at \(amount)") }
            XCTAssertEqual(curved.tray.minY, flat.tray.minY, accuracy: 1, "tray y at \(amount)")
        }
    }
}
