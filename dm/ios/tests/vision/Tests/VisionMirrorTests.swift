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
        mirror.log = { _ in }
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
                let queue = try TextureResource.DrawableQueue(VisionMirror.queueDescriptor(width: w, height: h, sourceFormat: .bgra8Unorm))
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

    // The headset's frame: 2560x1440 BGRA8Unorm (front_vision.m locks the drawable at the window's pixel size), sRGB-encoded values.
    // The copy into the BGRA8Unorm_sRGB queue must give back the same bytes: RealityKit then decodes them as the layer's colorspace would.
    func testHeadsetFrameCopiesByteForByte() throws {
        let device = try XCTUnwrap(MTLCreateSystemDefaultDevice())
        let w = 2560, h = 1440
        let source = try texture(device, .bgra8Unorm, w, h)
        var bytes = [UInt8](repeating: 0, count: w * h * 4)
        for y in 0..<h { for x in 0..<w {
            let i = (y * w + x) * 4
            bytes[i] = UInt8(x & 255); bytes[i + 1] = UInt8(y & 255); bytes[i + 2] = UInt8((x + y) & 255); bytes[i + 3] = 255
        } }
        source.replace(region: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0, withBytes: bytes, bytesPerRow: w * 4)
        let target = try texture(device, VisionMirror.queueFormat(for: .bgra8Unorm), w, h)
        try render(device, source, target)
        var out = [UInt8](repeating: 0, count: w * h * 4)
        target.getBytes(&out, bytesPerRow: w * 4, from: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0)
        var worst = 0
        for i in stride(from: 0, to: out.count, by: 97) { worst = max(worst, abs(Int(out[i]) - Int(bytes[i]))) }
        XCTAssertLessThanOrEqual(worst, 1, "bytes changed by up to \(worst)")
    }

    // A frame of another size than the queue (the window resized, the game changed resolution) is scaled, not skipped.
    func testOtherSizeIsScaledNotSkipped() throws {
        let device = try XCTUnwrap(MTLCreateSystemDefaultDevice())
        let source = try texture(device, .bgra8Unorm, 1920, 1080)
        let colour: [UInt8] = [40, 160, 220, 255]   // B G R A
        source.replace(region: MTLRegionMake2D(0, 0, 1920, 1080), mipmapLevel: 0,
                       withBytes: [UInt8]((0..<(1920 * 1080)).flatMap { _ in colour }), bytesPerRow: 1920 * 4)
        let target = try texture(device, .bgra8Unorm_srgb, 2560, 1440)
        try render(device, source, target)
        var px = [UInt8](repeating: 0, count: 4)
        target.getBytes(&px, bytesPerRow: 4, from: MTLRegionMake2D(1280, 720, 1, 1), mipmapLevel: 0)
        for c in 0..<4 { XCTAssertEqual(Int(px[c]), Int(colour[c]), accuracy: 1) }
    }

    // HDR frames (RGBA16Float, linear, values above 1) go through unchanged.
    func testHDRFramePassesThrough() throws {
        let device = try XCTUnwrap(MTLCreateSystemDefaultDevice())
        let source = try texture(device, .rgba16Float, 64, 36)
        let v: [Float16] = [2.5, 0.25, 1, 1]
        source.replace(region: MTLRegionMake2D(0, 0, 64, 36), mipmapLevel: 0, withBytes: [Float16]((0..<(64 * 36)).flatMap { _ in v }), bytesPerRow: 64 * 8)
        XCTAssertEqual(VisionMirror.queueFormat(for: .rgba16Float), .rgba16Float)
        let target = try texture(device, .rgba16Float, 64, 36)
        try render(device, source, target)
        var px = [Float16](repeating: 0, count: 4)
        target.getBytes(&px, bytesPerRow: 8, from: MTLRegionMake2D(10, 10, 1, 1), mipmapLevel: 0)
        for c in 0..<4 { XCTAssertEqual(Float(px[c]), Float(v[c]), accuracy: 0.01) }
    }

    // The path through a DrawableQueue needs RealityKit rendering the texture to hand out drawables, so it is checked end to end in the UI test
    // (the stub presents like the headset: 2560x1440, an event after the frame, the mirror called straight after the commit; "mirrored N").

    private func texture(_ device: MTLDevice, _ format: MTLPixelFormat, _ w: Int, _ h: Int) throws -> MTLTexture {
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: format, width: w, height: h, mipmapped: false)
        d.usage = [.shaderRead, .renderTarget]
        d.storageMode = .shared
        return try XCTUnwrap(device.makeTexture(descriptor: d))
    }

    private func render(_ device: MTLDevice, _ source: MTLTexture, _ target: MTLTexture) throws {
        let queue = try XCTUnwrap(device.makeCommandQueue()), buffer = try XCTUnwrap(queue.makeCommandBuffer())
        let mirror = VisionMirror()
        mirror.log = { _ in }
        XCTAssertTrue(mirror.encodeCopy(from: source, to: target, in: buffer))
        buffer.commit()
        buffer.waitUntilCompleted()
        XCTAssertNil(buffer.error)
    }
}

private final class Stopwatch: @unchecked Sendable {
    var done = false
}
