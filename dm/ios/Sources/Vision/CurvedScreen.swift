// The curved picture, drawn inside the Play window: a RealityKit mesh (curve_geom.c) textured with the frames the game presents (VisionMirror).
// It is part of the window's content, so it moves, resizes and closes with the window. Nothing is anchored to the room or the head.
// The mesh centre sits on the window plane and the edges come forward, at most CurvedScreen.depthBudget in front of it.
import RealityKit
import SwiftUI

struct CurvedScreen: View {
    let model: PlayerModel
    // How far the edges stand in front of the window plane, in points, for the tray's clearance (PlayWindow).
    @Binding var edgeDepth: CGFloat
    @Environment(\.physicalMetrics) private var metrics
    @State private var screen = CurvedScreenEntity()

    // How far in front of the window plane the edges may come, in points. Window content may stand forward of the glass; this keeps the
    // strongest wrap of a wide window within reach of a seated person's arm and clear of the window's own controls.
    static let depthBudget: CGFloat = 360

    var body: some View {
        GeometryReader3D { proxy in
            // Read here, in the body, so a change to any of them runs the update below.
            let size = CurvedScreenEntity.Size(
                windowWidth: Float(metrics.convert(proxy.size.width, to: .meters)),
                windowHeight: Float(metrics.convert(proxy.size.height, to: .meters)),
                depth: Float(metrics.convert(Self.depthBudget, to: .meters)))
            let frame = proxy.frame(in: .local)
            let aspect = Float(model.pictureAspect), amount = Float(model.curveAmount), generation = model.frameGeneration
            RealityView { content in
                content.add(screen.root)
            } update: { content in
                // The mesh centre goes on the window plane: the back of this view's depth, centred in its width and height.
                let bounds = content.convert(frame, from: .local, to: .scene)
                screen.root.position = SIMD3(bounds.center.x, bounds.center.y, bounds.min.z)
                screen.update(size: size, aspect: aspect, amount: amount, frameGeneration: generation)
            }
            .gesture(
                SpatialEventGesture()
                    .targetedToEntity(screen.picture)
                    .onChanged { screen.touch($0) }
                    .onEnded { _ in screen.liftTouches() }
            )
            .accessibilityElement()
            .accessibilityIdentifier("play.curved")
            .accessibilityValue(String(format: "%.3f", screen.appliedAmount))
        }
        .frame(depth: Self.depthBudget, alignment: .back)
        .onChange(of: screen.edgeDepthMetres, initial: true) { _, metres in
            edgeDepth = metrics.convert(CGFloat(metres), from: .meters)
        }
        .onDisappear {
            screen.liftTouches()
            edgeDepth = 0
        }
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

    init() {
        root.name = "curved"
        picture.name = "picture"
        root.addChild(picture)
        picture.components.set(InputTargetComponent(allowedInputTypes: .all))
    }

    func update(size: Size, aspect: Float, amount: Float, frameGeneration: Int) {
        guard size.windowWidth > 0.01, size.windowHeight > 0.01 else { return }
        let a = aspect > 0.2 ? aspect : 16 / 9
        // The picture fits the window like the flat view does; the arc keeps that width.
        let width = min(size.windowWidth, size.windowHeight * a) * 1000
        let height = width / a
        let fitted = min(max(amount, 0), dm_curve_amount_within(width, size.depth * 1000))
        let radius = dm_curve_radius_for(width, fitted)
        let key = "\(width)-\(height)-\(radius)"
        if key != meshKey {
            meshKey = key
            widthMM = width
            heightMM = height
            radiusMM = radius
            appliedAmount = fitted
            edgeDepthMetres = dm_curve_depth_mm(width, radius) / 1000
            rebuildMesh()
        }
        if let frame = Engine.frame() {
            let tkey = "\(frame.width)x\(frame.height)-\(frame.hdr)-\(frameGeneration)"
            if tkey != textureKey { rebuildTexture(frame, key: tkey) }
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
            // A slab a few millimetres deep behind the surface, so a pinch on any part of the picture lands on the entity.
            var hull = positions
            hull.append(contentsOf: positions.map { $0 - SIMD3<Float>(0, 0, 0.004) })
            picture.components.set(CollisionComponent(shapes: [ShapeResource.generateConvex(from: hull)], isStatic: true))
        } catch {
            Engine.log("curved mesh: \(error.localizedDescription)")
        }
    }

    private func rebuildTexture(_ frame: (width: Int, height: Int, hdr: Bool), key: String) {
        let source: MTLPixelFormat = frame.hdr ? .rgba16Float : .bgra8Unorm
        do {
            let seed = try TextureResource(image: Self.black, options: .init(semantic: frame.hdr ? .hdrColor : .color, mipmapsMode: .none))
            let queue = try TextureResource.DrawableQueue(.init(pixelFormat: VisionMirror.queueFormat(for: source), width: frame.width, height: frame.height,
                                                                usage: [.shaderRead, .pixelFormatView], mipmapsMode: .none))
            seed.replace(withDrawables: queue)
            var material = UnlitMaterial(texture: seed)
            material.faceCulling = .none
            if var model = picture.model { model.materials = [material]; picture.model = model }
            VisionMirror.shared.install(queue, width: frame.width, height: frame.height, sourceFormat: source)
            textureKey = key
        } catch {
            Engine.log("curved texture: \(error.localizedDescription)")
        }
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
