// The curved mesh lives inside the Play window: it fits the window's width and height, its centre stays on the window plane (never at a room
// position such as the floor), and its edges never come further forward than the depth budget.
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

    func testCurveStaysInsideTheWindowAndTheDepthBudget() {
        for amount: Float in [0.1, 0.5, 1] {
            let (box, applied) = bounds(width: 1.28, height: 0.72, depth: 0.15, amount: amount)
            XCTAssertLessThanOrEqual(applied, amount)
            XCTAssertLessThanOrEqual(box.extents.x, 1.28 + 0.002, "amount \(amount)")
            XCTAssertLessThanOrEqual(box.max.z, 0.15 + 0.002, "edges within the depth budget at \(amount)")
            XCTAssertGreaterThanOrEqual(box.min.z, -0.001, "nothing behind the window plane at \(amount)")
            XCTAssertEqual(box.center.y, 0, accuracy: 0.001, "vertically centred on the window, not on the floor")
            XCTAssertEqual(box.center.x, 0, accuracy: 0.001)
        }
    }

    func testDeeperBudgetAllowsMoreCurve() {
        let (_, shallow) = bounds(width: 1.28, height: 0.72, depth: 0.05, amount: 1)
        let (_, deep) = bounds(width: 1.28, height: 0.72, depth: 1, amount: 1)
        XCTAssertLessThan(shallow, deep)
        XCTAssertEqual(deep, 1)
    }

    func testTallWindowFitsByWidth() {
        let (box, _) = bounds(width: 0.8, height: 1.0, depth: 0.3, amount: 0)
        XCTAssertEqual(box.extents.x, 0.8, accuracy: 0.002)
        XCTAssertEqual(box.extents.y, 0.45, accuracy: 0.002)
    }
}
