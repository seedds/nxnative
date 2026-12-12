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
    static let playClosed = Notification.Name("dm.vision.playClosed")   // the Play window's scene disconnected; the session is ending
    static let fps = Notification.Name("dm.vision.fps")            // userInfo fps: the frame-rate counter's rate changed (counted from the presents)
    static let fpsShown = Notification.Name("dm.vision.fpsShown")  // userInfo on: the frame-rate counter (DM_SHOW_FPS) was turned on or off
}

@MainActor
final class EngineGuest: GuestControl {
    func setPaused(_ on: Bool) { vision_pause(on ? 1 : 0) }
    func setSettingsOpen(_ on: Bool) { vision_settings_open(on ? 1 : 0) }
}

@MainActor
enum Engine {
    // Curved: the flat picture keeps presenting (the mirror copies each frame) but is not shown, and touches come from the mesh instead.
    // The frame-rate counter's setting and latest rate (front_vision.m), read when the Play window starts listening and on each counter note.
    static func fpsState() -> (shown: Bool, fps: Int?) {
        var fps: Int32 = -1
        let shown = vision_fps_state(&fps) != 0
        return (shown, fps >= 0 ? Int(fps) : nil)
    }

    static func showCurved(_ on: Bool) {
        log("curved: \(on ? "on" : "off")")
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

// Copies each presented frame onto the curved mesh (CurvedScreen.swift), in two steps so the game's present thread never waits for RealityKit.
//
// 1. On the caller's thread (nvn_mtl.m present_now): a small render pass draws the presented texture into one of three textures of our own, the
//    size and format of the curve's DrawableQueue. It waits for the shared event present_now signals once its Metal 4 queue has drawn the frame,
//    which this classic queue does not otherwise follow. It scales (any frame size works) and, for an 8-bit frame, decodes its sRGB-encoded
//    values so the sRGB queue re-encodes the same bytes (RealityKit reads a non-sRGB 8-bit texture as linear, which washes the picture out).
//    HDR frames (RGBA16Float) pass through. Nothing here blocks.
// 2. On the mirror's own thread: take the newest finished texture, wait for a drawable from the queue (TextureResource.DrawableQueue.nextDrawable
//    blocks until RealityKit hands one back) and blit into it. Frames that arrive meanwhile replace the waiting one.
//
// Calling nextDrawable on the caller's thread, as the first version did, could keep the curve black: in the simulator harness, which presents on
// the main thread, the queue then never handed out a drawable (3 runs in 4, 11 Dec 2026); on the headset it would hold the game's present thread
// for up to a second per frame.
//
// The game log says "curved mirror:" when a queue is installed or removed, on the first frame shown, the first time a frame is skipped and why,
// and a count every 600 frames presented, so a headset run shows whether frames reach the curve.
final class VisionMirror: @unchecked Sendable {
    static let shared = VisionMirror()

    struct Stats: Equatable {
        var calls = 0, staged = 0, copied = 0, noQueue = 0, noDrawable = 0, noPipeline = 0
    }

    private let cond = NSCondition()   // guards everything below
    private var queue: TextureResource.DrawableQueue?
    private var queueID = 0
    private var width = 0, height = 0
    private var format: MTLPixelFormat = .invalid
    private var staging: [MTLTexture] = []
    private var stagingInFlight = Set<Int>()   // being drawn on the GPU (step 1)
    private var ready: Int?                    // the newest finished one, waiting for step 2
    private var reading: Int?                  // the one step 2 is copying from
    private var nextSlot = 0
    private var commands: MTLCommandQueue?
    private var pipelines: [UInt: MTLRenderPipelineState] = [:]
    private var logged = Set<String>()
    private var worker: Thread?
    private var _stats = Stats()
    var stats: Stats { cond.lock(); defer { cond.unlock() }; return _stats }
    var log: (String) -> Void = { line in vision_log("curved mirror: " + line) }
    // Called (on the mirror's thread) when the queue has given no drawable for stuckAfter frames in a row; CurvedScreen makes a new queue.
    private var onStuck: (@Sendable () -> Void)?
    static let stuckAfter = 60
    private var failedInARow = 0

    // The queue's format for a presented format: the sRGB variant for 8-bit frames, the same format otherwise.
    static func queueFormat(for source: MTLPixelFormat) -> MTLPixelFormat {
        switch source {
        case .bgra8Unorm, .bgra8Unorm_srgb: return .bgra8Unorm_srgb
        case .rgba8Unorm, .rgba8Unorm_srgb: return .rgba8Unorm_srgb
        default: return source
        }
    }

    static func queueDescriptor(width: Int, height: Int, sourceFormat: MTLPixelFormat) -> TextureResource.DrawableQueue.Descriptor {
        .init(pixelFormat: queueFormat(for: sourceFormat), width: max(width, 1), height: max(height, 1), usage: [.shaderRead, .renderTarget], mipmapsMode: .none)
    }

    func install(_ queue: TextureResource.DrawableQueue, width: Int, height: Int, sourceFormat: MTLPixelFormat, onStuck: (@Sendable () -> Void)? = nil) {
        queue.allowsNextDrawableTimeout = true
        cond.lock()
        self.onStuck = onStuck
        self.queue = queue
        queueID += 1
        self.width = max(width, 1)
        self.height = max(height, 1)
        format = Self.queueFormat(for: sourceFormat)
        staging = []
        ready = nil
        failedInARow = 0
        logged.remove("copied")
        logged.remove("noDrawable")
        if worker == nil {
            let t = Thread { self.run() }   // lives as long as the process; the shared mirror is never released
            t.name = "curved-mirror"
            t.qualityOfService = .userInteractive
            worker = t
            t.start()
        }
        cond.broadcast()
        cond.unlock()
        log("queue \(width)x\(height) \(Self.name(format)) installed")
    }

    func clear() {
        cond.lock()
        let had = queue != nil
        queue = nil
        queueID += 1
        ready = nil
        let copied = _stats.copied
        cond.broadcast()
        cond.unlock()
        if had { log("queue removed after \(copied) frames shown") }
    }

    // Step 1. source: the presented texture. event/value: wait for the present queue's signal first (nil when the frame is already complete).
    func copy(_ source: MTLTexture, after event: MTLSharedEvent? = nil, value: UInt64 = 0) {
        cond.lock()
        _stats.calls += 1
        if _stats.calls % 600 == 0 { let st = _stats; cond.unlock(); log("\(st.calls) frames presented: \(st.staged) staged, \(st.copied) shown; skipped: no queue \(st.noQueue), no drawable \(st.noDrawable), busy or no pipeline \(st.noPipeline)"); cond.lock() }
        guard queue != nil else { cond.unlock(); return skip("noQueue", "a frame arrived with no queue installed") }
        if commands == nil || commands?.device !== source.device { commands = source.device.makeCommandQueue(); pipelines = [:]; staging = [] }
        if staging.isEmpty {
            let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: format, width: width, height: height, mipmapped: false)
            d.usage = [.renderTarget, .shaderRead]
            d.storageMode = .private
            staging = (0..<3).compactMap { _ in source.device.makeTexture(descriptor: d) }
            stagingInFlight = []
            ready = nil
            reading = nil
        }
        // A slot neither drawn, waiting nor being read. With three there is always one unless two frames are still on the GPU: then skip this one.
        guard staging.count == 3, let slot = (0..<3).map({ (nextSlot + $0) % 3 }).first(where: { !stagingInFlight.contains($0) && $0 != ready && $0 != reading }),
              let commands = self.commands, let buffer = commands.makeCommandBuffer() else {
            cond.unlock(); return skip("busy", "a frame arrived while the previous ones were still being copied; skipped")
        }
        nextSlot = (slot + 1) % 3
        stagingInFlight.insert(slot)
        let target = staging[slot], id = queueID
        cond.unlock()
        if let event { buffer.encodeWaitForEvent(event, value: value) }
        guard encodeCopy(from: source, to: target, in: buffer) else {
            cond.lock(); stagingInFlight.remove(slot); cond.unlock()
            return skip("noPipeline", "no copy pipeline for \(Self.name(target.pixelFormat))")
        }
        buffer.addCompletedHandler { [weak self] b in
            withExtendedLifetime(source) {}
            guard let self else { return }
            self.cond.lock()
            self.stagingInFlight.remove(slot)
            if b.error == nil, id == self.queueID {
                self.ready = slot
                self._stats.staged += 1
                self.cond.broadcast()
            }
            self.cond.unlock()
        }
        buffer.commit()
    }

    // Step 2, on the mirror's thread.
    private func run() {
        while true {
            cond.lock()
            while ready == nil || queue == nil { cond.wait() }
            let slot = ready!, queue = self.queue!, id = queueID, texture = staging[slot], commands = self.commands
            ready = nil
            reading = slot
            cond.unlock()
            let done = { [weak self] in
                guard let self else { return }
                self.cond.lock(); if self.reading == slot { self.reading = nil }; self.cond.broadcast(); self.cond.unlock()
            }
            let drawable: TextureResource.Drawable
            do { drawable = try queue.nextDrawable() } catch {
                done()
                skip("noDrawable", "no drawable from the queue: \(error.localizedDescription)")
                cond.lock()
                failedInARow += 1
                let stuck = failedInARow == Self.stuckAfter && id == queueID, onStuck = self.onStuck
                cond.unlock()
                if stuck { log("no drawable for \(Self.stuckAfter) frames in a row"); onStuck?() }
                continue
            }
            cond.lock(); let current = id == queueID; cond.unlock()
            guard current, let commands, let buffer = commands.makeCommandBuffer(), let blit = buffer.makeBlitCommandEncoder() else { done(); continue }
            blit.copy(from: texture, to: drawable.texture)
            blit.endEncoding()
            buffer.present(drawable)
            // Hold the drawable and its queue until the GPU is done. RealityKit's present completion runs on this buffer and uses the queue; if
            // the main thread had dropped it meanwhile (curve off, resize, format change) that completion crashed (11 Dec 2026, simulator:
            // EXC_BAD_ACCESS in REDrawablePresentWithCommandBuffer). Handlers run in the order added, so this one outlives RealityKit's.
            buffer.addCompletedHandler { _ in withExtendedLifetime((drawable, queue, texture)) {}; done() }
            buffer.commit()
            cond.lock()
            failedInARow = 0
            _stats.copied += 1
            let first = logged.insert("copied").inserted
            cond.unlock()
            if first { log("showing frames: \(texture.width)x\(texture.height) \(Self.name(texture.pixelFormat))") }
        }
    }

    private func skip(_ reason: String, _ line: String) {
        cond.lock()
        switch reason {
        case "noQueue": _stats.noQueue += 1
        case "noDrawable": _stats.noDrawable += 1
        default: _stats.noPipeline += 1
        }
        let first = logged.insert(reason).inserted
        cond.unlock()
        if first { log(line) }
    }

    // Draws source over the whole of target, scaled, decoding sRGB values when target is an sRGB format and source is not.
    func encodeCopy(from source: MTLTexture, to target: MTLTexture, in buffer: MTLCommandBuffer) -> Bool {
        guard let pipeline = pipeline(for: target.pixelFormat, decodeSRGB: Self.isSRGB(target.pixelFormat) && !Self.isSRGB(source.pixelFormat), device: target.device) else { return false }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = target
        pass.colorAttachments[0].loadAction = .dontCare
        pass.colorAttachments[0].storeAction = .store
        guard let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return false }
        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentTexture(source, index: 0)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        return true
    }

    private func pipeline(for format: MTLPixelFormat, decodeSRGB: Bool, device: MTLDevice) -> MTLRenderPipelineState? {
        let key = format.rawValue << 1 | (decodeSRGB ? 1 : 0)
        cond.lock(); defer { cond.unlock() }
        if let p = pipelines[key] { return p }
        do {
            let library = try device.makeLibrary(source: Self.shaders, options: nil)
            let desc = MTLRenderPipelineDescriptor()
            desc.vertexFunction = library.makeFunction(name: "mirror_vertex")
            desc.fragmentFunction = library.makeFunction(name: decodeSRGB ? "mirror_decode_srgb" : "mirror_copy")
            desc.colorAttachments[0].pixelFormat = format
            let p = try device.makeRenderPipelineState(descriptor: desc)
            pipelines[key] = p
            return p
        } catch {
            vision_log("curved mirror: copy pipeline: \(error.localizedDescription)")
            return nil
        }
    }

    static func isSRGB(_ f: MTLPixelFormat) -> Bool { f == .bgra8Unorm_srgb || f == .rgba8Unorm_srgb }

    static func name(_ f: MTLPixelFormat) -> String {
        switch f {
        case .bgra8Unorm: return "BGRA8Unorm"
        case .bgra8Unorm_srgb: return "BGRA8Unorm_sRGB"
        case .rgba8Unorm: return "RGBA8Unorm"
        case .rgba8Unorm_srgb: return "RGBA8Unorm_sRGB"
        case .rgba16Float: return "RGBA16Float"
        default: return "format \(f.rawValue)"
        }
    }

    private static let shaders = """
    #include <metal_stdlib>
    using namespace metal;
    struct V { float4 position [[position]]; float2 uv; };
    vertex V mirror_vertex(uint id [[vertex_id]]) {
        float2 p = float2((id << 1) & 2, id & 2);          // (0,0) (2,0) (0,2): one triangle covering the target
        V v; v.position = float4(p * 2 - 1, 0, 1); v.uv = float2(p.x, 1 - p.y); return v;
    }
    constexpr sampler linear_clamp(filter::linear, address::clamp_to_edge);
    fragment float4 mirror_copy(V in [[stage_in]], texture2d<float> src [[texture(0)]]) { return src.sample(linear_clamp, in.uv); }
    fragment float4 mirror_decode_srgb(V in [[stage_in]], texture2d<float> src [[texture(0)]]) {
        float4 c = src.sample(linear_clamp, in.uv);
        float3 lo = c.rgb / 12.92, hi = pow((c.rgb + 0.055) / 1.055, 2.4);
        return float4(select(hi, lo, c.rgb <= 0.04045), c.a);
    }
    """
}

// Called on the present thread (nvn_mtl.m present_now through dm_present_mirror_set) while the curved screen shows. event: an MTLSharedEvent the
// present queue signals with value once it has drawn this frame (present_mirror.h).
@_cdecl("vision_present_mirror")
func vision_present_mirror(_ raw: UnsafeMutableRawPointer?, _ event: UnsafeMutableRawPointer?, _ value: UInt64) {
    guard let raw else { return }
    let texture = Unmanaged<MTLTexture>.fromOpaque(raw).takeUnretainedValue()
    let shared = event.map { Unmanaged<MTLSharedEvent>.fromOpaque($0).takeUnretainedValue() }
    VisionMirror.shared.copy(texture, after: shared, value: value)
}

// Frames copied to the curved screen so far (VisionMirror.stats.copied), for the simulator harness's on-screen state.
@_cdecl("vision_mirror_copied")
func vision_mirror_copied() -> Int { VisionMirror.shared.stats.copied }
