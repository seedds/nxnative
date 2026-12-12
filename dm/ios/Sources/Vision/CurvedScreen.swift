// The curved picture, drawn inside the Play window: a RealityKit mesh (curve_geom.c) textured with the frames the game presents (VisionMirror).
// It is part of the window's content, so it moves, resizes and closes with the window. Nothing is anchored to the room or the head.
// The mesh's centre is exactly on the glass (the back of the window's content) and its edges come forward by at most PlayLayout.sceneDepth.
// The window's content has that one depth flat and curved alike, so nothing of the visible curve is outside the window's bounds and turning it on
// changes nothing about the scene. The placement is constant: the RealityView has a fixed frame (window width x height x PlayLayout.sceneDepth),
// its content origin is the centre of that frame, and the back face (the glass) is therefore at z = -depth/2 in content-local space.
import RealityKit
import SwiftUI
import GameController   // its SwiftUI overlay provides handlesGameControllerEvents(matching:)

struct CurvedScreen: View {
    let model: PlayerModel
    @Environment(\.physicalMetrics) private var metrics
    @State private var screen = CurvedScreenEntity()

    // The most the edges may come forward, in points: the depth of the window's content.
    static let maxDepth: CGFloat = PlayLayout.sceneDepth

    // The depth the curve may use: what the window proposes, never more than maxDepth. Not a number or negative counts as none (the picture
    // stays flat).
    // How far the picture stands in front of the window glass, in metres: on the glass itself the two z-fight.
    static let glassLift: Float = 0.001

    static func depthBudget(proposed: CGFloat) -> CGFloat {
        guard proposed.isFinite, proposed > 0 else { return 0 }
        return min(proposed, maxDepth)
    }

    var body: some View {
        GeometryReader3D { proxy in
            // Everything is known in advance relative to the window: its size in points and the fixed depth.
            let widthM = Float(metrics.convert(proxy.size.width, to: .meters))
            let heightM = Float(metrics.convert(proxy.size.height, to: .meters))
            let depthM = Float(metrics.convert(PlayLayout.sceneDepth, to: .meters))
            let budget = Self.depthBudget(proposed: proxy.size.depth)
            // The picture sits glassLift in front of the glass (no z-fighting with the window glass when flat), so the curve gets that much less depth.
            let size = CurvedScreenEntity.Size(windowWidth: widthM, windowHeight: heightM, depth: depthM - Self.glassLift)
            let aspect = Float(model.pictureAspect), amount = Float(model.curveAmount), generation = model.frameGeneration
            RealityView { content in
                content.add(screen.root)
                screen.updates = content.subscribe(to: SceneEvents.Update.self) { _ in
                    MainActor.assumeIsolated { screen.sceneUpdated() }
                }
            } update: { _ in
                // The content origin is the centre of the fixed frame, so the glass (the back face) is at z = -depth/2.
                screen.root.position = SIMD3(0, 0, -depthM / 2 + Self.glassLift)
                screen.notePlacement(z: -depthM / 2 + Self.glassLift, width: widthM, height: heightM, depth: depthM)
                screen.update(size: size, aspect: aspect, amount: amount, frameGeneration: generation)
            }
            .frame(width: proxy.size.width, height: proxy.size.height)
            .frame(depth: PlayLayout.sceneDepth)
            // Curved, the game view is hidden and this screen is what the person looks at: ask for gamepad input through the Game Controller framework here too.
            .handlesGameControllerEvents(matching: .gamepad)
            .gesture(
                SpatialEventGesture()
                    .targetedToEntity(screen.picture)
                    .onChanged { screen.touch($0) }
                    .onEnded { _ in screen.liftTouches() }
            )
            #if VISION_SHELL
            // Simulator harness only: the depth this view is laid out with, for the UI test (the proxy of the curve's own GeometryReader3D).
            .overlay(alignment: .topLeading) {
                Text("curve depth \(Int(proxy.size.depth))").font(.caption2).opacity(0.7).padding(6).accessibilityIdentifier("play.curved.depth")
            }
            #endif
            .accessibilityElement()
            .accessibilityIdentifier("play.curved")
            .accessibilityValue(String(format: "%.3f", screen.appliedAmount))
            .onChange(of: proxy.size.depth, initial: true) { _, depth in
                Engine.log(String(format: "curved: the window proposes %.0f pt of depth, the curve may use %.0f", depth, budget))
            }
        }
        .onDisappear { screen.liftTouches() }
    }
}

@MainActor
@Observable
final class CurvedScreenEntity {
    struct Size: Equatable {
        var windowWidth: Float
        var windowHeight: Float
        var depth: Float
    }

    let root = Entity()
    let picture = ModelEntity()
    // The amount actually drawn, after the depth limit (dm_curve_amount_within). Shown to accessibility for the UI test.
    private(set) var appliedAmount: Float = 0
    // How far the drawn edges stand in front of the window plane (dm_curve_depth_mm), in metres.
    private(set) var edgeDepthMetres: Float = 0

    @ObservationIgnored private var meshKey = ""
    @ObservationIgnored private var textureKey = ""
    @ObservationIgnored private var widthMM: Float = 0
    @ObservationIgnored private var heightMM: Float = 0
    @ObservationIgnored private var radiusMM: Float = 0
    @ObservationIgnored private var slots: [SpatialEventCollection.Event.ID: UInt32] = [:]
    @ObservationIgnored var updates: EventSubscription?

    // The thickness of the touch slab behind the surface, in metres. It is collision only (never drawn), so it may reach this far behind the glass
    // while the visible mesh stays within the window's depth.
    static let slab: Float = 0.004


    // Where frames come from and where they go: the engine and the shared mirror in the app, stand-ins in the tests.
    @ObservationIgnored var frameProvider: () -> (width: Int, height: Int, hdr: Bool)? = { Engine.frame() }
    @ObservationIgnored var mirror: VisionMirror = .shared

    // A texture queue is made only after RealityKit has run a few scene updates with this entity in the scene (sceneUpdated). A queue made in the
    // same pass that adds the entity (a new curved screen: curve turned on, or on again while Settings had the game paused) was never handed a
    // drawable on the headset (Timeout reached while waiting for next drawable, for a second, until a second queue made later worked at once), so
    // the curve stayed black for that second.
    enum TextureState: Equatable { case none, waiting(updates: Int), ready }
    @ObservationIgnored private(set) var textureState = TextureState.none
    @ObservationIgnored private var wanted: (width: Int, height: Int, hdr: Bool)?
    static let updatesBeforeQueue = 5
    @ObservationIgnored private var lastPlacement = ""

    init() {
        root.name = "curved"
        picture.name = "picture"
        root.addChild(picture)
        picture.components.set(InputTargetComponent(allowedInputTypes: .all))
        // A .plain window has no glass, so no system floor shadow; the picture casts its own onto the room (follows the curve).
        picture.components.set(GroundingShadowComponent(castsShadow: true))
    }

    func update(size: Size, aspect: Float, amount: Float, frameGeneration: Int) {
        guard size.windowWidth > 0.01, size.windowHeight > 0.01 else { return }
        let a = aspect > 0.2 ? aspect : 16 / 9
        // The picture fits the window like the flat view does; the arc keeps that width.
        let width = min(size.windowWidth, size.windowHeight * a) * 1000
        let height = width / a
        // The slider's whole range is used: 1 is the strongest wrap this window's depth allows, not a fixed angle that a shallow depth clips.
        let usable = max(size.depth, 0)
        let fitted = min(max(amount, 0), 1) * dm_curve_amount_within(width, usable * 1000)
        let radius = dm_curve_radius_for(width, fitted)
        let key = "\(width)-\(height)-\(radius)"
        if key != meshKey {
            Engine.log(String(format: "curved: mesh %.0f x %.0f mm, curvature %.2f, edges %.0f mm forward",
                              width, height, min(max(amount, 0), 1), dm_curve_depth_mm(width, radius)))
            meshKey = key
            widthMM = width
            heightMM = height
            radiusMM = radius
            appliedAmount = fitted
            edgeDepthMetres = dm_curve_depth_mm(width, radius) / 1000
            rebuildMesh()
        }
        if let frame = frameProvider() {
            let tkey = "\(frame.width)x\(frame.height)-\(frame.hdr)-\(frameGeneration)"
            if tkey != textureKey { requestTexture(frame, key: tkey) }
        }
    }

    private func rebuildMesh() {
        let cols = 64, rows = 2
        var positions: [SIMD3<Float>] = []
        var uvs: [SIMD2<Float>] = []
        for row in 0...rows {
            for col in 0...cols {
                let u = Float(col) / Float(cols), v = Float(row) / Float(rows)
                let p = dm_curve_map(u, v, widthMM, heightMM, radiusMM)
                positions.append(SIMD3(p.x, p.y, p.z) / 1000)
                uvs.append(SIMD2(u, 1 - v))
            }
        }
        var indices: [UInt32] = []
        let stride = cols + 1
        for row in 0..<rows {
            for col in 0..<cols {
                let tl = UInt32(row * stride + col), tr = tl + 1, bl = tl + UInt32(stride), br = bl + 1
                indices.append(contentsOf: [tl, bl, br, tl, br, tr])
            }
        }
        var desc = MeshDescriptor(name: "curved")
        desc.positions = MeshBuffer(positions)
        desc.textureCoordinates = MeshBuffer(uvs)
        desc.primitives = .triangles(indices)
        do {
            let mesh = try MeshResource.generate(from: [desc])
            if var model = picture.model { model.mesh = mesh; picture.model = model }
            else { picture.model = ModelComponent(mesh: mesh, materials: [UnlitMaterial(color: .black)]) }
            // A slab a few millimetres deep behind the surface, so a pinch on any part of the picture lands on the entity. Collision only: it is
            // never drawn, and the visible surface (centre on the glass, edges forward) stays within the window's depth.
            // One convex hull per run of 8 columns, not one for the whole arc: the hull of a curved surface is the solid between the arc and the chord
            // joining its edges, so one hull was an invisible block filling everything in front of the picture up to the edges' depth. Once that was
            // deep enough (about 70 % curvature) its front edge sat in the way of the gaze and pinch for the window's bar under the picture.
            let run = 8
            var shapes: [ShapeResource] = []
            for first in Swift.stride(from: 0, to: cols, by: run) {   // Swift.: a local named stride is in scope
                var hull: [SIMD3<Float>] = []
                for row in 0...rows {
                    for col in first...(first + run) {
                        let p = positions[row * (cols + 1) + col]
                        hull.append(p)
                        hull.append(p - SIMD3<Float>(0, 0, Self.slab))
                    }
                }
                shapes.append(ShapeResource.generateConvex(from: hull))
            }
            picture.components.set(CollisionComponent(shapes: shapes, isStatic: true))
        } catch {
            Engine.log("curved mesh: \(error.localizedDescription)")
        }
    }

    // Asks for a texture queue for this frame format and size; it is made after a few scene updates (sceneUpdated).
    private func requestTexture(_ frame: (width: Int, height: Int, hdr: Bool), key: String) {
        mirror.clear()   // the old queue's texture is leaving the mesh
        wanted = frame
        textureKey = key
        textureState = .waiting(updates: 0)
    }

    // Each RealityKit scene update (main thread).
    func sceneUpdated() {
        guard case .waiting(let n) = textureState, let frame = wanted else { return }
        guard n + 1 >= Self.updatesBeforeQueue else { textureState = .waiting(updates: n + 1); return }
        let source: MTLPixelFormat = frame.hdr ? .rgba16Float : .bgra8Unorm
        do {
            let seed = try TextureResource(image: Self.black, options: .init(semantic: frame.hdr ? .hdrColor : .color, mipmapsMode: .none))
            let queue = try TextureResource.DrawableQueue(VisionMirror.queueDescriptor(width: frame.width, height: frame.height, sourceFormat: source))
            seed.replace(withDrawables: queue)
            var material = UnlitMaterial(texture: seed)
            material.faceCulling = .none
            if var model = picture.model { model.materials = [material]; picture.model = model }
            textureState = .ready
            mirror.install(queue, width: frame.width, height: frame.height, sourceFormat: source) { [weak self] in
                DispatchQueue.main.async { MainActor.assumeIsolated { self?.replaceStuckQueue() } }
            }
        } catch {
            textureState = .none
            Engine.log("curved texture: \(error.localizedDescription)")
        }
    }

    // The mirror got no drawable for a second: make a new queue (and texture) and try again.
    private func replaceStuckQueue() {
        guard let frame = wanted else { return }
        Engine.log("curved: the texture queue gave no drawable for a second; making a new one")
        requestTexture(frame, key: textureKey)
    }

    // Logs where the root was placed (content-local metres) when it changes.
    func notePlacement(z: Float, width: Float, height: Float, depth: Float) {
        let line = String(format: "curved: placed at z %.3f m, size %.3f x %.3f m, depth %.3f m", z, width, height, depth)
        guard line != lastPlacement else { return }
        lastPlacement = line
        Engine.log(line)
    }

    func touch(_ value: EntityTargetValue<SpatialEventCollection>) {
        var seen = Set<SpatialEventCollection.Event.ID>()
        var taken = Set(slots.values)
        var out: [(id: UInt32, u: Float, v: Float)] = []
        for event in value.gestureValue where event.phase == .active {
            let local = value.convert(event.location3D, from: .local, to: picture) * 1000
            let hit = dm_curve_hit(local.x, local.y, local.z, widthMM, heightMM, radiusMM)
            guard hit.hit != 0 else { continue }
            let slot: UInt32
            if let existing = slots[event.id] { slot = existing }
            else if let free = (0..<16).map(UInt32.init).first(where: { !taken.contains($0) }) {
                slot = free
                slots[event.id] = free
                taken.insert(free)
            } else { continue }
            seen.insert(event.id)
            out.append((slot, hit.u, hit.v))
        }
        slots = slots.filter { seen.contains($0.key) }
        Engine.touches(out)
    }

    func liftTouches() {
        slots.removeAll()
        Engine.touches([])
    }

    private static let black: CGImage = {
        let ctx = CGContext(data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        ctx.setFillColor(red: 0, green: 0, blue: 0, alpha: 1)
        ctx.fill(CGRect(x: 0, y: 0, width: 1, height: 1))
        return ctx.makeImage()!
    }()
}
