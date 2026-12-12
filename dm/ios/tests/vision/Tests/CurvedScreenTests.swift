// The curved mesh lives inside the Play window: it fits the window's width and height, its centre is exactly on the glass (the root's origin: the
// view puts the root at z = -depth/2 of its fixed frame), and its edges never come further forward than PlayLayout.sceneDepth, the depth of the
// window's content. The touch slab is collision only and may reach CurvedScreenEntity.slab behind the glass.
import RealityKit
import XCTest
@testable import VisionShell

@MainActor
final class CurvedScreenTests: XCTestCase {
    private func bounds(width: Float, height: Float, depth: Float, amount: Float) -> (BoundingBox, Float) {
        let screen = CurvedScreenEntity()
        screen.update(size: .init(windowWidth: width, windowHeight: height, depth: depth), aspect: 16 / 9, amount: amount, frameGeneration: 0)
        return (screen.picture.visualBounds(relativeTo: screen.root), screen.appliedAmount)
    }

    func testFlatFillsTheWindowOnItsPlane() {
        let (box, applied) = bounds(width: 1.28, height: 0.72, depth: 0.3, amount: 0)
        XCTAssertEqual(applied, 0)
        XCTAssertEqual(box.extents.x, 1.28, accuracy: 0.002)
        XCTAssertEqual(box.extents.y, 0.72, accuracy: 0.002)
        XCTAssertEqual(box.extents.z, 0, accuracy: 0.001)
    }

    // The window's content is PlayLayout.sceneDepth deep, flat and curved. The curve must stay inside it for every curvature and window size:
    // nothing past it (the system may clip it or hide the window's controls) and nothing behind the glass.
    private var sceneDepthMetres: Float { Float(PlayLayout.sceneDepth) / 1360 }   // about 1360 pt to the metre

    func testCurveStaysInsideTheWindowForEveryCurvatureAndSize() {
        let depth = sceneDepthMetres
        for width: Float in [0.5, 0.94, 1.28, 2.5, 4] {
            for step in 0...20 {
                let amount = Float(step) / 20
                let screen = CurvedScreenEntity()
                screen.update(size: .init(windowWidth: width, windowHeight: width * 9 / 16, depth: depth), aspect: 16 / 9, amount: amount, frameGeneration: 0)
                let box = screen.picture.visualBounds(relativeTo: screen.root)
                let what = "width \(width) m, curvature \(amount)"
                XCTAssertLessThanOrEqual(box.max.z, depth + 0.0005, "edges inside the window's depth: \(what)")
                XCTAssertGreaterThanOrEqual(box.min.z, -0.0005, "the visible surface is never behind the glass: \(what)")
                XCTAssertEqual(box.min.z, 0, accuracy: 0.0005, "the centre is exactly on the glass: \(what)")
                XCTAssertLessThanOrEqual(box.extents.x, width + 0.002, what)
                XCTAssertEqual(box.center.y, 0, accuracy: 0.001, what)
                XCTAssertEqual(box.center.x, 0, accuracy: 0.001, what)
                // The touch slab is collision only: it reaches the slab's thickness behind the glass and no further forward than the surface.
                let hull = screen.picture.components[CollisionComponent.self]?.shapes.first?.bounds
                XCTAssertNotNil(hull, what)
                XCTAssertGreaterThanOrEqual(hull?.min.z ?? 1, -CurvedScreenEntity.slab - 0.0005, "slab behind the glass by its thickness: \(what)")
                XCTAssertLessThanOrEqual(hull?.max.z ?? 1, depth + 0.0005, what)
            }
        }
    }

    // The slider's whole range does something: more curvature, more wrap, up to what the depth allows.
    func testCurvatureGrowsAcrossTheWholeSlider() {
        var last: Float = -1
        var depthLast: Float = -1
        for step in 0...10 {
            let screen = CurvedScreenEntity()
            screen.update(size: .init(windowWidth: 1.28, windowHeight: 0.72, depth: sceneDepthMetres), aspect: 16 / 9, amount: Float(step) / 10, frameGeneration: 0)
            XCTAssertGreaterThan(screen.appliedAmount, last - 0.0001)
            XCTAssertGreaterThan(screen.edgeDepthMetres, depthLast - 0.0001)
            last = screen.appliedAmount
            depthLast = screen.edgeDepthMetres
        }
        XCTAssertGreaterThan(last, 0.1, "the slider's top is a real curve")
        XCTAssertLessThan(last, 1, "limited by the depth")
        XCTAssertEqual(depthLast, sceneDepthMetres, accuracy: 0.002, "full slider: the edges reach the window's depth")
    }

    func testDeeperBudgetAllowsMoreCurve() {
        let shallow = CurvedScreenEntity(), deep = CurvedScreenEntity()
        shallow.update(size: .init(windowWidth: 1.28, windowHeight: 0.72, depth: 0.03), aspect: 16 / 9, amount: 1, frameGeneration: 0)
        deep.update(size: .init(windowWidth: 1.28, windowHeight: 0.72, depth: 0.3), aspect: 16 / 9, amount: 1, frameGeneration: 0)
        XCTAssertLessThan(shallow.edgeDepthMetres, deep.edgeDepthMetres)
    }

    func testTallWindowFitsByWidth() {
        let (box, _) = bounds(width: 0.8, height: 1.0, depth: 0.3, amount: 0)
        XCTAssertEqual(box.extents.x, 0.8, accuracy: 0.002)
        XCTAssertEqual(box.extents.y, 0.45, accuracy: 0.002)
    }

    // One depth for the window's content whatever the mode (DmVisionApp.swift applies PlayLayout.sceneDepth to the root content, flat and
    // curved); the curve may use at most that depth, whatever the window proposes. The UI test reads the laid-out depth in both modes.
    func testSceneDepthIsOneConstantAndTheCurveNeverExceedsIt() {
        XCTAssertEqual(CurvedScreen.maxDepth, PlayLayout.sceneDepth)
        XCTAssertEqual(PlayLayout.sceneDepth, 200)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: 0), 0)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: 50), 50)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: 540), PlayLayout.sceneDepth)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: 5000), PlayLayout.sceneDepth)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: -1), 0)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: .nan), 0)
        XCTAssertEqual(CurvedScreen.depthBudget(proposed: .infinity), 0)
    }

    // The tray's gap to the screen's left edge, flat and curved alike (curved, the tray follows the edge: PlayLayout.trayFollow).
    func testTrayGap() {
        XCTAssertEqual(PlayLayout.trayGap, 14)
    }

    // A new curved screen asks for its texture queue only after RealityKit has run a few scene updates with it in the scene. A queue made in the
    // pass that adds the entity got no drawable for a second on the headset.
    func testTextureQueueWaitsForSceneUpdates() {
        let screen = CurvedScreenEntity()
        let mirror = VisionMirror()
        mirror.log = { _ in }
        screen.mirror = mirror
        screen.frameProvider = { (2560, 1440, false) }
        screen.update(size: .init(windowWidth: 1.28, windowHeight: 0.72, depth: 0.06), aspect: 16 / 9, amount: 0.5, frameGeneration: 0)
        XCTAssertEqual(screen.textureState, .waiting(updates: 0), "no queue made by the pass that adds the entity")
        for n in 1..<CurvedScreenEntity.updatesBeforeQueue {
            screen.sceneUpdated()
            XCTAssertEqual(screen.textureState, .waiting(updates: n))
        }
        screen.sceneUpdated()
        XCTAssertEqual(screen.textureState, .ready, "queue made once the scene has updated \(CurvedScreenEntity.updatesBeforeQueue) times")
        // A change of frame size or format asks again and waits again.
        screen.frameProvider = { (1280, 720, false) }
        screen.update(size: .init(windowWidth: 1.28, windowHeight: 0.72, depth: 0.06), aspect: 16 / 9, amount: 0.5, frameGeneration: 0)
        XCTAssertEqual(screen.textureState, .waiting(updates: 0))
    }

    func testNoDepthMeansFlat() {
        let (box, applied) = bounds(width: 1.28, height: 0.72, depth: 0, amount: 1)
        XCTAssertEqual(applied, 0)
        XCTAssertEqual(box.extents.z, 0, accuracy: 0.001)
    }
}
