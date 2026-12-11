// The present thread copies frames into the curved screen's DrawableQueue while the main thread may drop that queue at any moment (the
// curve is turned off, the window resizes, the format changes). A frame already in flight must keep its queue alive until the GPU is done:
// on 11 Dec 2026 the harness crashed in RealityKit's present completion (EXC_BAD_ACCESS in REDrawablePresentWithCommandBuffer) when
// Settings turned the curve off while a mirrored frame was still in flight.
import Metal
import RealityKit
import XCTest
@testable import VisionShell

@MainActor
final class VisionMirrorTests: XCTestCase {
    // Like the app: frames arrive on another thread while the main thread binds a queue to a texture, then drops both (curve off, resize).
    func testDroppingTheQueueWhileFramesAreInFlightIsSafe() throws {
        let device = try XCTUnwrap(MTLCreateSystemDefaultDevice())
        let w = 256, h = 144
        let sourceDesc = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: w, height: h, mipmapped: false)
        sourceDesc.usage = [.shaderRead, .renderTarget]
        let source = try XCTUnwrap(device.makeTexture(descriptor: sourceDesc))
        let mirror = VisionMirror()
        let stop = Stopwatch()
        let presenter = Thread {
            while !stop.done { mirror.copy(source); usleep(500) }
        }
        presenter.start()
        let black = try XCTUnwrap(CGContext(data: nil, width: 2, height: 2, bitsPerComponent: 8, bytesPerRow: 8, space: CGColorSpaceCreateDeviceRGB(),
                                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)?.makeImage())
        let end = Date().addingTimeInterval(3)
        var installs = 0
        while Date() < end {
            try autoreleasepool {
                let texture = try TextureResource(image: black, options: .init(semantic: .color, mipmapsMode: .none))
                let queue = try TextureResource.DrawableQueue(.init(pixelFormat: VisionMirror.queueFormat(for: .bgra8Unorm), width: w, height: h,
                                                                    usage: [.shaderRead, .pixelFormatView], mipmapsMode: .none))
                texture.replace(withDrawables: queue)
                mirror.install(queue, width: w, height: h, sourceFormat: .bgra8Unorm)
                RunLoop.main.run(until: Date().addingTimeInterval(0.004))
                mirror.clear()
                installs += 1
            }
        }
        stop.done = true
        // Let every command buffer complete; a released queue crashes the process in RealityKit's present completion handler.
        RunLoop.main.run(until: Date().addingTimeInterval(1.5))
        XCTAssertGreaterThan(installs, 50)
        XCTAssertEqual(VisionMirror.queueFormat(for: .bgra8Unorm), .bgra8Unorm_srgb)
        XCTAssertEqual(VisionMirror.queueFormat(for: .rgba16Float), .rgba16Float)
    }
}

private final class Stopwatch: @unchecked Sendable {
    var done = false
}
