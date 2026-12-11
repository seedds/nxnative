// The Swift side of the visionOS front's C interface (vision_front.h, front_vision.m). The views and PlayerModel reach the engine only through here,
// so the simulator UI harness (dm/ios/tests/vision) swaps the engine for a stub by linking its own vision_front.h implementation.
import Metal
import RealityKit
import SwiftUI
import UIKit

enum SceneID {
    static let play = "play"
    static let settings = "settings"
}

// Notifications front_vision.m posts on the main queue.
enum EngineNote {
    static let play = Notification.Name("dm.vision.play")          // the game view exists and the guest is starting
    static let picture = Notification.Name("dm.vision.picture")    // userInfo w, h: the presented picture's shape
    static let hdr = Notification.Name("dm.vision.hdr")            // userInfo mode: the layer's format changed
    static let pads = Notification.Name("dm.vision.pads")          // a controller came or went
}

@MainActor
final class EngineGuest: GuestControl {
    func setSettingsPause(_ on: Bool) { vision_settings_pause(on ? 1 : 0) }
}

@MainActor
enum Engine {
    // Curved: the flat picture keeps presenting (the mirror copies each frame) but is not shown, and touches come from the mesh instead.
    static func showCurved(_ on: Bool) {
        if !on { VisionMirror.shared.clear() }
        vision_mirror_set(on ? 1 : 0)
        vision_picture_hidden(on ? 1 : 0)
        if !on { vision_touch_replace(nil, nil, nil, 0) }
    }

    static func focus(_ phase: ScenePhase) {
        switch phase {
        case .inactive: vision_focus(0)
        case .background: vision_focus(1)
        case .active:
            vision_focus(2)
            vision_focus(3)
        @unknown default: break
        }
    }

    // The presented frame's pixel size and whether it is RGBA16Float. Nil until the game view has a drawable.
    static func frame() -> (width: Int, height: Int, hdr: Bool)? {
        var w: Int32 = 0, h: Int32 = 0, hdr: Int32 = 0
        guard vision_frame_desc(&w, &h, &hdr) != 0, w > 1, h > 1 else { return nil }
        return (Int(w), Int(h), hdr != 0)
    }

    static func touches(_ touches: [(id: UInt32, u: Float, v: Float)]) {
        guard !touches.isEmpty else { vision_touch_replace(nil, nil, nil, 0); return }
        let ids = touches.map(\.id), us = touches.map(\.u), vs = touches.map(\.v)
        ids.withUnsafeBufferPointer { ip in
            us.withUnsafeBufferPointer { up in
                vs.withUnsafeBufferPointer { vp in
                    vision_touch_replace(ip.baseAddress, up.baseAddress, vp.baseAddress, Int32(touches.count))
                }
            }
        }
    }

    static func log(_ line: String) { vision_log(line) }
}

// The game's UIKit view controller (front_vision.m DmVisionVC): the launcher first, then the Metal view the guest presents to.
struct GameHostView: UIViewControllerRepresentable {
    let onScene: (UIWindowScene) -> Void

    func makeUIViewController(context: Context) -> UIViewController { vision_root_controller() }

    func updateUIViewController(_ controller: UIViewController, context: Context) {
        if let scene = controller.view.window?.windowScene { onScene(scene) }
    }
}

// The present thread copies each presented frame into a DrawableQueue that textures the curved mesh. Size and format are cached here so that
// thread never reads main-actor state; a frame of another size or format is skipped until the mesh installs a matching queue.
// An 8-bit layer holds sRGB-encoded values in a BGRA8Unorm texture (the layer's colorspace does the rest). RealityKit would read such a texture as
// linear and wash the picture out, so the queue is BGRA8Unorm_sRGB and the copy writes through a BGRA8Unorm view of each drawable.
final class VisionMirror: @unchecked Sendable {
    static let shared = VisionMirror()
    private let lock = NSLock()
    private var queue: TextureResource.DrawableQueue?
    private var width = 0
    private var height = 0
    private var format: MTLPixelFormat = .invalid   // the presented frame's format
    private var commands: MTLCommandQueue?

    // The queue's format for a presented format: the sRGB variant for 8-bit frames, the same format otherwise.
    static func queueFormat(for source: MTLPixelFormat) -> MTLPixelFormat {
        switch source {
        case .bgra8Unorm: return .bgra8Unorm_srgb
        case .rgba8Unorm: return .rgba8Unorm_srgb
        default: return source
        }
    }

    func install(_ queue: TextureResource.DrawableQueue, width: Int, height: Int, sourceFormat: MTLPixelFormat) {
        queue.allowsNextDrawableTimeout = true
        lock.lock()
        self.queue = queue
        self.width = width
        self.height = height
        self.format = sourceFormat
        lock.unlock()
    }

    func clear() {
        lock.lock()
        queue = nil
        width = 0
        height = 0
        format = .invalid
        lock.unlock()
    }

    func copy(_ source: MTLTexture) {
        lock.lock()
        let queue = self.queue, width = self.width, height = self.height, format = self.format
        if commands == nil || commands?.device !== source.device { commands = source.device.makeCommandQueue() }
        let commands = self.commands
        lock.unlock()
        guard let queue, let commands, source.width == width, source.height == height, source.pixelFormat == format else { return }
        guard let drawable = try? queue.nextDrawable() else { return }
        let target = drawable.texture.pixelFormat == format ? drawable.texture : drawable.texture.makeTextureView(pixelFormat: format)
        guard let target, let buffer = commands.makeCommandBuffer(), let blit = buffer.makeBlitCommandEncoder() else { return }
        blit.copy(from: source, sourceSlice: 0, sourceLevel: 0, sourceOrigin: MTLOrigin(), sourceSize: MTLSize(width: width, height: height, depth: 1),
                  to: target, destinationSlice: 0, destinationLevel: 0, destinationOrigin: MTLOrigin())
        blit.endEncoding()
        buffer.present(drawable)
        // Hold the frame, the drawable and its queue until the GPU is done. RealityKit's present completion runs on this buffer and uses the
        // queue; if the main thread had dropped it meanwhile (curve off, resize, format change) that completion crashed (11 Dec 2026, simulator:
        // EXC_BAD_ACCESS in REDrawablePresentWithCommandBuffer). Handlers run in the order added, so this one outlives RealityKit's.
        buffer.addCompletedHandler { _ in withExtendedLifetime((source, drawable, target, queue)) {} }
        buffer.commit()
    }
}

// Called on the present thread (nvn_mtl.m present_now through dm_present_mirror_set) while the curved screen shows.
@_cdecl("vision_present_mirror")
func vision_present_mirror(_ raw: UnsafeMutableRawPointer?) {
    guard let raw else { return }
    VisionMirror.shared.copy(Unmanaged<MTLTexture>.fromOpaque(raw).takeUnretainedValue())
}
