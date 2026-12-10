// visionOS player: one system glass window (the picture opaque inside it), a curved mesh for the optional wrap, and dimming as a mixed immersive space.
// Play locks the drawable first (front_vision.m), then posts dm.vision.play. Settings pauses the game and opens its own window in front of this one. This window is not resized or covered for that.
// A flat size choice is still applied by the next Play. Curvature copies the presented frame on the present thread (vision_present_mirror).
import Metal
import Observation
import RealityKit
import SwiftUI
import UIKit

private let playSpaceID = "play"
private let settingsWindowID = "settings"

// The present thread blits into a DrawableQueue. Size and format are cached here so that thread never reads a MainActor texture.
final class VisionMirror: @unchecked Sendable {
    static let shared = VisionMirror()
    private let lock = NSLock()
    private var queue: TextureResource.DrawableQueue?
    private var width = 0
    private var height = 0
    private var format: MTLPixelFormat = .invalid
    private var commands: MTLCommandQueue?

    func install(_ queue: TextureResource.DrawableQueue, width: Int, height: Int, format: MTLPixelFormat) {
        queue.allowsNextDrawableTimeout = true
        lock.lock()
        self.queue = queue
        self.width = width
        self.height = height
        self.format = format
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
        let queue = self.queue
        let width = self.width
        let height = self.height
        let format = self.format
        if commands == nil || commands?.device !== source.device {
            commands = source.device.makeCommandQueue()
        }
        let commands = self.commands
        lock.unlock()
        guard let queue, let commands else { return }
        guard Int(source.width) == width, Int(source.height) == height, source.pixelFormat == format else { return }
        let drawable: TextureResource.Drawable
        do { drawable = try queue.nextDrawable() } catch { return }
        guard let buffer = commands.makeCommandBuffer(), let blit = buffer.makeBlitCommandEncoder() else { return }
        let size = MTLSize(width: width, height: height, depth: 1)
        let origin = MTLOrigin(x: 0, y: 0, z: 0)
        blit.copy(from: source, sourceSlice: 0, sourceLevel: 0, sourceOrigin: origin, sourceSize: size,
                  to: drawable.texture, destinationSlice: 0, destinationLevel: 0, destinationOrigin: origin)
        blit.endEncoding()
        buffer.present(drawable)
        buffer.addCompletedHandler { _ in withExtendedLifetime(source) {} }
        buffer.commit()
    }
}

@_cdecl("vision_present_mirror")
func vision_present_mirror(_ raw: UnsafeMutableRawPointer?) {
    guard let raw else { return }
    let source = Unmanaged<MTLTexture>.fromOpaque(raw).takeUnretainedValue()
    VisionMirror.shared.copy(source)
}

@MainActor
@Observable
final class VisionStage {
    var dim: Bool
    var curve: Bool
    var radiusT: Float
    var tiltDeg: Float
    var size: Int
    var playing = false
    var settings = false
    var controller = false
    var aspect: Float = 16.0 / 9.0
    var touchTarget: Entity? { picture }
    var hdr = false
    private(set) var spaceTicket = 0
    var spaceOpen = false

    private var placeX: Float = 0
    private var placeY: Float = 0
    private var placeZ: Float = -1.5
    private var placeYaw: Float = 0
    private var placeSet = false
    // Set when Curve is turned on, until the glass window's pose has been copied. A saved pose is not used for that: it was taken from the head anchor, which stays at the origin, so the screen opened on the floor.
    private var awaitingWindow = false
    private var latestWindow: AffineTransform3D?
    private(set) var anchorTicket = 0
    private var ranged = false
    private(set) var windowWasShrunk = false
    private var savedFlatWidth: CGFloat = 0
    private var sizeAtSettings: Int?
    private var meshKey = ""
    private var textureKey = ""
    private var screen: Entity?
    private var picture: ModelEntity?
    private var shadow: ModelEntity?
    private var head: AnchorEntity?
    private var shadowTexture: TextureResource?
    private var pictureTexture: TextureResource?
    private var slots: [SpatialEventCollection.Event.ID: UInt32] = [:]
    private var meshW: Float = 1600
    private var meshH: Float = 900
    private var meshR: Float = 0

    init() {
        let d = UserDefaults.standard
        dim = d.object(forKey: "vision.dim") == nil ? dm_vision_dim_default() != 0 : d.bool(forKey: "vision.dim")
        // Curve is off at launch. A saved "on" opened straight into the curved screen and hid the window controls.
        curve = dm_vision_curve_default() != 0
        d.set(false, forKey: "vision.curve")
        radiusT = d.object(forKey: "vision.radius") == nil ? dm_vision_radius_default() : d.float(forKey: "vision.radius")
        tiltDeg = d.object(forKey: "vision.tilt") == nil ? 0 : d.float(forKey: "vision.tilt")
        size = d.object(forKey: "vision.size") == nil ? 1 : d.integer(forKey: "vision.size")
        radiusT = min(max(radiusT, 0), 1)
        tiltDeg = min(max(tiltDeg, -15), 15)
        if size != 0 && size != 2 { size = 1 }
    }

    func persist() {
        let d = UserDefaults.standard
        d.set(dim, forKey: "vision.dim")
        d.set(curve, forKey: "vision.curve")
        d.set(radiusT, forKey: "vision.radius")
        d.set(tiltDeg, forKey: "vision.tilt")
        d.set(size, forKey: "vision.size")
    }

    func enableCurve() {
        if radiusT <= 0 { radiusT = dm_vision_radius_default() }
        placeSet = false
        awaitingWindow = true
        anchorTicket += 1
    }

    var curvePlaced: Bool { placeSet && !awaitingWindow }

    func noteWindow(_ sample: AffineTransform3D?) {
        // The shrunk bar is not the window the person had. Keep the sample from before that resize.
        guard !windowWasShrunk else { return }
        latestWindow = sample
        if awaitingWindow && sample != nil { anchorTicket += 1 }
    }

    func scheduleSpace() { spaceTicket += 1 }

    func notePicture(w: Double, h: Double) {
        guard w > 1, h > 1 else { return }
        aspect = Float(w / h)
        if playing && !curve && !settings { resizeFlat(keepingWidth: true) }
    }

    func showSettings() {
        guard playing, !settings else { return }
        sizeAtSettings = size
        settings = true
        vision_settings_pause(1)
    }

    func showPlay() {
        guard settings else { return }
        let sizeChanged = sizeAtSettings != size
        settings = false
        sizeAtSettings = nil
        vision_settings_pause(0)
        if sizeChanged && !curve { resizeFlat(keepingWidth: false) }
    }

    // The settings window was closed without Play. Resume, and leave the game window's size alone.
    func closeSettingsWindow() {
        guard settings else { return }
        settings = false
        sizeAtSettings = nil
        vision_settings_pause(0)
    }

    func noteHDR(_ on: Bool) { hdr = on }

    // First appearance keeps whatever size the system restored. Presets and Play are what force a size.
    func installFlatRange() {
        guard !ranged else { return }
        ranged = true
        guard !(playing && curve) else { return }
        request(size: nil, minimum: flatMin, maximum: flatMax)
    }

    func shrinkForCurve() {
        guard !windowWasShrunk, let scene = windowScene() else { return }
        let bounds = scene.effectiveGeometry.coordinateSpace.bounds
        if bounds.width > 100 { savedFlatWidth = bounds.width }
        windowWasShrunk = true
        var w: Float = 0, h: Float = 0
        dm_vision_bar_mm(&w, &h)
        request(size: CGSize(width: CGFloat(w), height: CGFloat(h)), minimum: CGSize(width: 600, height: 140), maximum: CGSize(width: 900, height: 200))
    }

    func restoreFlatWindow() {
        windowWasShrunk = false
        if savedFlatWidth > 100 {
            let height = savedFlatWidth / CGFloat(pictureAspect)
            request(size: CGSize(width: savedFlatWidth, height: height), minimum: flatMin, maximum: flatMax)
            return
        }
        resizeFlat(keepingWidth: false)
    }

    func recenter() {
        guard let screen, let head, head.isAnchored else { return }
        let headPos = head.position(relativeTo: nil)
        let axes = simd_float3x3(head.orientation(relativeTo: nil))
        var look = SIMD3<Float>(-axes.columns.2.x, 0, -axes.columns.2.z)
        let length = simd_length(look)
        if length < 1e-3 { look = SIMD3(0, 0, -1) } else { look /= length }
        let pos = SIMD3<Float>(headPos.x, headPos.y, headPos.z) + look * 1.5
        awaitingWindow = false
        screen.look(at: SIMD3(headPos.x, pos.y, headPos.z), from: pos, relativeTo: nil, forward: .positiveZ)
        let z = simd_act(screen.orientation, SIMD3<Float>(0, 0, 1))
        placeX = pos.x
        placeY = pos.y
        placeZ = pos.z
        placeYaw = atan2(z.x, z.z)
        placeSet = true
        applyPose()
        savePlace()
    }

    func syncCurve(_ content: inout RealityViewContent) {
        guard playing && curve else {
            detach(&content)
            VisionMirror.shared.clear()
            liftTouches()
            return
        }
        ensureEntities(&content)
        let key = "\(size)-\(radiusT)-\(aspect)"
        if key != meshKey {
            meshKey = key
            rebuildMesh()
        }
        let pixels = frameKey()
        if !pixels.isEmpty && pixels != textureKey { rebuildTexture(pixels) }
        if awaitingWindow, let window = latestWindow { adoptWindow(window, in: content) }
        guard placeSet else { return }
        applyPose()
        if let screen, !content.entities.contains(where: { $0 === screen }) { content.add(screen) }
    }

    // The mesh origin is the screen centre, and its +z points at the person, matching the glass window's pose in this space.
    private func adoptWindow(_ window: AffineTransform3D, in content: RealityViewContent) {
        let scene = content.convert(window, from: .immersiveSpace, to: .scene)
        let pos = scene.translation
        if abs(pos.x) < 1e-4 && abs(pos.y) < 1e-4 && abs(pos.z) < 1e-4 {
            vision_log("curve window pose was the origin")
            return
        }
        placeX = pos.x
        placeY = pos.y
        placeZ = pos.z
        let forward = simd_act(scene.rotation, SIMD3<Float>(0, 0, 1))
        placeYaw = atan2(forward.x, forward.z)
        placeSet = true
        awaitingWindow = false
        applyPose()
        savePlace()
        shrinkForCurve()
        vision_log(String(format: "curve at window %.2f %.2f %.2f", placeX, placeY, placeZ))
    }

    func placeChrome(_ attachments: RealityViewAttachments, in content: RealityViewContent) {
        let live = playing && curve
        guard live, let screen, content.entities.contains(where: { $0 === screen }) else { return }
        let half = meshW / 2000
        if let tray = attachments.entity(for: "tray") {
            if tray.parent !== screen { screen.addChild(tray) }
            tray.position = SIMD3(-(half + 0.08), 0, 0.03)
            tray.isEnabled = true
        }
    }

    func curveTouches(_ value: EntityTargetValue<SpatialEventCollection>, ended: Bool) {
        if ended { liftTouches(); return }
        guard let picture else { liftTouches(); return }
        var seen = Set<SpatialEventCollection.Event.ID>()
        var taken = Set(slots.values)
        var ids: [UInt32] = []
        var xs: [Float] = []
        var ys: [Float] = []
        for event in value.gestureValue {
            guard event.phase == .active else { continue }
            switch event.kind {
            case .touch, .directPinch, .indirectPinch: break
            default: continue
            }
            let entity = event.targetedEntity ?? value.entity
            guard entity.name == picture.name else { continue }
            let world = value.convert(event.location3D, from: .global, to: .scene)
            let local = entity.convert(position: world, from: nil) * 1000
            let hit = dm_curve_hit(local.x, local.y, local.z, meshW, meshH, meshR)
            guard hit.hit != 0 else { continue }
            let slot: UInt32
            if let existing = slots[event.id] {
                slot = existing
            } else if let free = (0..<16).first(where: { !taken.contains(UInt32($0)) }) {
                slot = UInt32(free)
                slots[event.id] = slot
                taken.insert(slot)
            } else {
                continue
            }
            seen.insert(event.id)
            ids.append(slot)
            xs.append(hit.u)
            ys.append(hit.v)
        }
        slots = slots.filter { seen.contains($0.key) }
        if ids.isEmpty {
            vision_touch_replace(nil, nil, nil, 0)
            return
        }
        ids.withUnsafeBufferPointer { ip in
            xs.withUnsafeBufferPointer { xp in
                ys.withUnsafeBufferPointer { yp in
                    vision_touch_replace(ip.baseAddress, xp.baseAddress, yp.baseAddress, Int32(ids.count))
                }
            }
        }
    }

    private func liftTouches() {
        slots.removeAll()
        vision_touch_replace(nil, nil, nil, 0)
    }

    private var pictureAspect: Float { aspect > 0.2 ? aspect : 16.0 / 9.0 }

    private var flatMin: CGSize {
        let h = 400 / CGFloat(pictureAspect)
        return CGSize(width: 400, height: h)
    }

    private var flatMax: CGSize {
        let h = 4000 / CGFloat(pictureAspect)
        return CGSize(width: 4000, height: h)
    }

    private func resizeFlat(keepingWidth: Bool) {
        let width: CGFloat
        if keepingWidth, let bounds = windowScene()?.effectiveGeometry.coordinateSpace.bounds, bounds.width > 100 {
            width = bounds.width
        } else {
            width = CGFloat(dm_vision_preset_width_mm(Int32(size)))
        }
        let height = width / CGFloat(pictureAspect)
        request(size: CGSize(width: width, height: height), minimum: flatMin, maximum: flatMax)
    }

    private func request(size: CGSize?, minimum: CGSize, maximum: CGSize) {
        guard let scene = windowScene() else { return }
        let prefs = UIWindowScene.GeometryPreferences.Vision(size: size, minimumSize: minimum, maximumSize: maximum, resizingRestrictions: .uniform)
        scene.requestGeometryUpdate(prefs) { error in
            vision_log("window geometry: \(error.localizedDescription)")
        }
    }

    private func windowScene() -> UIWindowScene? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        return scenes.first { $0.session.role == .windowApplication } ?? scenes.first
    }

    private func detach(_ content: inout RealityViewContent) {
        if let screen, content.entities.contains(where: { $0 === screen }) { content.remove(screen) }
        if let head, content.entities.contains(where: { $0 === head }) { content.remove(head) }
    }

    private func ensureEntities(_ content: inout RealityViewContent) {
        if head == nil { head = AnchorEntity(.head) }
        if let head, !content.entities.contains(where: { $0 === head }) { content.add(head) }
        if screen == nil {
            let root = Entity()
            root.name = "screen"
            let card = ModelEntity()
            card.name = "picture"
            let shade = ModelEntity()
            shade.name = "shadow"
            shade.position.z = -0.03
            shade.scale = SIMD3(repeating: 1.04)
            root.addChild(card)
            root.addChild(shade)
            screen = root
            picture = card
            shadow = shade
        }
    }

    private func rebuildMesh() {
        guard let picture, let shadow else { return }
        meshW = dm_vision_preset_width_mm(Int32(size))
        meshH = meshW / pictureAspect
        meshR = dm_curve_radius_mm(radiusT)
        let cols = 64
        let rows = 2
        var positions: [SIMD3<Float>] = []
        var uvs: [SIMD2<Float>] = []
        positions.reserveCapacity((cols + 1) * (rows + 1))
        for row in 0...rows {
            for col in 0...cols {
                let u = Float(col) / Float(cols)
                let v = Float(row) / Float(rows)
                let p = dm_curve_map(u, v, meshW, meshH, meshR)
                positions.append(SIMD3(p.x, p.y, p.z) / 1000)
                uvs.append(SIMD2(u, 1 - v))
            }
        }
        var indices: [UInt32] = []
        let stride = cols + 1
        for row in 0..<rows {
            for col in 0..<cols {
                let tl = UInt32(row * stride + col)
                let tr = tl + 1
                let bl = tl + UInt32(stride)
                let br = bl + 1
                indices.append(contentsOf: [tl, tr, br, tl, br, bl])
            }
        }
        var desc = MeshDescriptor()
        desc.positions = MeshBuffer(positions)
        desc.textureCoordinates = MeshBuffer(uvs)
        desc.primitives = .triangles(indices)
        do {
            let mesh = try MeshResource.generate(from: [desc])
            setMesh(picture, mesh)
            setMesh(shadow, mesh)
            var hull = positions
            hull.append(contentsOf: positions.map { $0 + SIMD3(0, 0, -0.008) })
            let shape = ShapeResource.generateConvex(from: hull)
            picture.components.set(CollisionComponent(shapes: [shape], isStatic: true))
            picture.components.set(InputTargetComponent(allowedInputTypes: .all))
            if shadowTexture == nil { shadowTexture = makeTexture(color: true) }
            if let shadowTexture {
                var material = UnlitMaterial(texture: shadowTexture)
                material.faceCulling = .none
                material.__usesTransparency = true
                setMaterials(shadow, [material])
            }
        } catch {
            vision_log("curve mesh: \(error.localizedDescription)")
        }
    }

    private func frameKey() -> String {
        var w: Int32 = 0, h: Int32 = 0, hdrBit: Int32 = 0
        guard vision_frame_desc(&w, &h, &hdrBit) != 0 else { return "" }
        return "\(w)x\(h)-\(hdrBit)"
    }

    private func setMesh(_ entity: ModelEntity, _ mesh: MeshResource) {
        if var model = entity.model {
            model.mesh = mesh
            entity.model = model
        } else {
            entity.model = ModelComponent(mesh: mesh, materials: [])
        }
    }

    private func setMaterials(_ entity: ModelEntity, _ materials: [UnlitMaterial]) {
        guard var model = entity.model else { return }
        model.materials = materials
        entity.model = model
    }

    private func rebuildTexture(_ key: String) {
        guard let picture else { return }
        var w: Int32 = 0, h: Int32 = 0, hdrBit: Int32 = 0
        guard vision_frame_desc(&w, &h, &hdrBit) != 0, w > 1, h > 1 else { return }
        let format: MTLPixelFormat = hdrBit != 0 ? .rgba16Float : .bgra8Unorm
        guard let image = solidImage(r: 0, g: 0, b: 0, a: 1) else { return }
        let semantic: TextureResource.Semantic = hdrBit != 0 ? .hdrColor : .color
        do {
            let texture = try TextureResource(image: image, options: .init(semantic: semantic, mipmapsMode: .none))
            let desc = TextureResource.DrawableQueue.Descriptor(pixelFormat: format, width: Int(w), height: Int(h), usage: [.shaderRead], mipmapsMode: .none)
            let queue = try TextureResource.DrawableQueue(desc)
            texture.replace(withDrawables: queue)
            var material = UnlitMaterial(texture: texture)
            material.faceCulling = .none
            if picture.model == nil, let mesh = shadow?.model?.mesh {
                picture.model = ModelComponent(mesh: mesh, materials: [material])
            } else {
                setMaterials(picture, [material])
            }
            pictureTexture = texture
            textureKey = key
            VisionMirror.shared.install(queue, width: Int(w), height: Int(h), format: format)
        } catch {
            vision_log("curve texture: \(error.localizedDescription)")
        }
    }

    private func makeTexture(color: Bool) -> TextureResource? {
        guard let image = solidImage(r: 0, g: 0, b: 0, a: color ? 0.55 : 1) else { return nil }
        return try? TextureResource(image: image, options: .init(semantic: .color, mipmapsMode: .none))
    }

    private func applyPose() {
        guard let screen, placeSet else { return }
        screen.position = SIMD3(placeX, placeY, placeZ)
        let yaw = simd_quatf(angle: placeYaw, axis: SIMD3(0, 1, 0))
        let tilt = simd_quatf(angle: tiltDeg * .pi / 180, axis: SIMD3(1, 0, 0))
        screen.orientation = yaw * tilt
    }

    private func savePlace() {
        let d = UserDefaults.standard
        d.set(true, forKey: "vision.place.set")
        d.set(placeX, forKey: "vision.place.x")
        d.set(placeY, forKey: "vision.place.y")
        d.set(placeZ, forKey: "vision.place.z")
        d.set(placeYaw, forKey: "vision.place.yaw")
    }
}

// Centre of the glass window in the immersive space, rotation only. Nil until that space is open. The origin is not a window: the head anchor reports it too, and using it put the screen on the floor.
private func windowPose(from proxy: GeometryProxy3D) -> AffineTransform3D? {
    guard let raw = proxy.transform(in: .immersiveSpace), let rotation = raw.rotation else { return nil }
    let center = proxy.frame(in: .immersiveSpace).center
    let translation = Vector3D(x: center.x, y: center.y, z: center.z)
    if abs(translation.x) < 1e-4 && abs(translation.y) < 1e-4 && abs(translation.z) < 1e-4 { return nil }
    return AffineTransform3D(rotation: rotation, translation: translation)
}

private func solidImage(r: CGFloat, g: CGFloat, b: CGFloat, a: CGFloat) -> CGImage? {
    let space = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: space,
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.setFillColor(red: r, green: g, blue: b, alpha: a)
    ctx.fill(CGRect(x: 0, y: 0, width: 1, height: 1))
    return ctx.makeImage()
}

private struct HostView: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UIViewController { vision_root_controller() }
    func updateUIViewController(_ controller: UIViewController, context: Context) {}
}

private struct PlayHost: View {
    @Bindable var stage: VisionStage
    @Environment(\.openImmersiveSpace) private var openSpace
    @Environment(\.dismissImmersiveSpace) private var dismissSpace
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        HostView()
            .ignoresSafeArea()
            .onGeometryChange3D(for: AffineTransform3D?.self, of: windowPose(from:)) { _, sample in
                stage.noteWindow(sample)
            }
            .ornament(visibility: stage.playing && !stage.curve ? .visible : .hidden,
                      attachmentAnchor: .scene(.leading), contentAlignment: .trailingBack) {
                ModeTray(stage: stage)
            }
            .onAppear {
                stage.controller = vision_controller_connected() != 0
                stage.installFlatRange()
            }
            .onDisappear {
                // The window went away with Settings still open. Lift the pause. Do not resize here.
                guard stage.settings else { return }
                stage.settings = false
                vision_settings_pause(0)
            }
            .onChange(of: scenePhase) { _, phase in
                // Opening the dim space makes that scene the foreground one. The window goes inactive but stays on screen; treating that as a suspend froze input and left the bar unfocused.
                if phase != .active && UIApplication.shared.connectedScenes.contains(where: { $0.activationState == .foregroundActive }) { return }
                switch phase {
                case .inactive: vision_focus(0)
                case .background: vision_focus(1)
                case .active:
                    vision_focus(2)
                    vision_focus(3)
                @unknown default: break
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("dm.vision.play"))) { _ in
                stage.playing = true
                stage.scheduleSpace()
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("dm.vision.pads"))) { _ in
                stage.controller = vision_controller_connected() != 0
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("dm.vision.picture"))) { note in
                let w = (note.userInfo?["w"] as? NSNumber)?.doubleValue ?? 0
                let h = (note.userInfo?["h"] as? NSNumber)?.doubleValue ?? 0
                stage.notePicture(w: w, h: h)
            }
            .onReceive(NotificationCenter.default.publisher(for: Notification.Name("dm.vision.hdr"))) { note in
                stage.noteHDR(((note.userInfo?["mode"] as? NSNumber)?.intValue ?? 0) != 0)
            }
            .task(id: stage.spaceTicket) { await syncSpace() }
    }

    private func syncSpace() async {
        let ticket = stage.spaceTicket
        func dropped() -> Bool { ticket != stage.spaceTicket || Task.isCancelled }
        let want = stage.playing && (stage.dim || stage.curve)
        if !want {
            if stage.spaceOpen {
                await dismissSpace()
                if dropped() { return }
                stage.spaceOpen = false
            }
            vision_mirror_set(0)
            VisionMirror.shared.clear()
            vision_picture_hidden(0)
            if stage.windowWasShrunk { stage.restoreFlatWindow() }
            stage.noteWindow(nil)
            return
        }
        // Already open: dim only changes the surroundings effect on the open space. Reopening it would swap the environment out and back.
        if !stage.spaceOpen {
            if await openSpace(id: playSpaceID) == .opened {
                if dropped() { return }
                stage.spaceOpen = true
            } else {
                vision_log("immersive space did not open")
                stage.spaceOpen = false
            }
        }
        if dropped() { return }
        if stage.curve {
            vision_picture_hidden(1)
            vision_mirror_set(1)
            // Shrink only after the mesh has copied this window. Resizing first moves the window, and the sample would be the bar.
            if stage.curvePlaced { stage.shrinkForCurve() }
        } else {
            vision_mirror_set(0)
            VisionMirror.shared.clear()
            vision_picture_hidden(0)
            if stage.windowWasShrunk { stage.restoreFlatWindow() }
        }
    }
}

private struct CurveStage: View {
    @Bindable var stage: VisionStage

    var body: some View {
        RealityView { _, _ in
        } update: { content, attachments in
            let _ = (stage.curve, stage.playing, stage.settings, stage.radiusT, stage.tiltDeg, stage.size, stage.aspect, stage.hdr, stage.spaceTicket, stage.anchorTicket)
            stage.syncCurve(&content)
            stage.placeChrome(attachments, in: content)
        } attachments: {
            Attachment(id: "tray") { ModeTray(stage: stage) }
        }
        .modifier(CurveTouch(stage: stage))
        // Flat dimming draws nothing here. A hit-testable view would cover the room and take the click aimed at the window.
        .allowsHitTesting(stage.curve)
        .preferredSurroundingsEffect(stage.dim ? .dark : nil)
        .onDisappear { vision_touch_replace(nil, nil, nil, 0) }
    }
}

private struct CurveTouch: ViewModifier {
    @Bindable var stage: VisionStage

    @ViewBuilder func body(content: Content) -> some View {
        if let target = stage.touchTarget {
            content.gesture(
                SpatialEventGesture(coordinateSpace: .global)
                    .targetedToEntity(target)
                    .onChanged { stage.curveTouches($0, ended: false) }
                    .onEnded { stage.curveTouches($0, ended: true) }
            )
        } else {
            content
        }
    }
}

private struct ModeTray: View {
    @Bindable var stage: VisionStage
    @Environment(\.openWindow) private var openWindow
    @Environment(\.dismissWindow) private var dismissWindow
    @State private var gazed = false

    var body: some View {
        VStack(spacing: 8) {
            if gazed {
                mode("Play", image: "play.fill", selected: !stage.settings) {
                    stage.showPlay()
                    dismissWindow(id: settingsWindowID)
                }
                mode("Settings", image: "slider.horizontal.3", selected: stage.settings) {
                    let open = stage.settings
                    stage.showSettings()
                    if !open { openWindow(id: settingsWindowID) }
                }
            } else {
                Image(systemName: stage.settings ? "slider.horizontal.3" : "play.fill")
                    .font(.title2)
                    .frame(width: 44, height: 72)
            }
        }
        .padding(gazed ? 12 : 8)
        .glassBackgroundEffect()
        .onHover { gazed = $0 }
        .animation(.easeOut(duration: 0.15), value: gazed)
    }

    @ViewBuilder private func mode(_ title: String, image: String, selected: Bool, action: @escaping () -> Void) -> some View {
        if selected {
            Button(action: action) { Label(title, systemImage: image).frame(width: 140, alignment: .leading) }
                .buttonStyle(.borderedProminent)
        } else {
            Button(action: action) { Label(title, systemImage: image).frame(width: 140, alignment: .leading) }
                .buttonStyle(.bordered)
        }
    }
}

private struct SettingsPanel: View {
    @Bindable var stage: VisionStage

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 14) {
                    if let icon = gameIcon {
                        Image(uiImage: icon).resizable().frame(width: 64, height: 64).clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                    Text(gameName).font(.title2.weight(.semibold))
                }
                setting("Dim", "Darkens the room you are already in. The Digital Crown sets how far.") {
                    Toggle("Dim", isOn: $stage.dim)
                        .onChange(of: stage.dim) { _, _ in
                            stage.persist()
                            if stage.playing { stage.scheduleSpace() }
                        }
                }
                setting("Curve", "Wraps the picture on its own screen. Flat keeps the full frame rate.") {
                    Toggle("Curve", isOn: $stage.curve)
                        .onChange(of: stage.curve) { _, on in
                            if on { stage.enableCurve() }
                            stage.persist()
                            if stage.playing { stage.scheduleSpace() }
                        }
                }
                setting("Radius", "The left end is a flat card. The right end wraps at about 800 mm.") {
                    Slider(value: $stage.radiusT, in: 0...1)
                        .disabled(!stage.curve)
                        .onChange(of: stage.radiusT) { _, _ in stage.persist() }
                }
                setting("Tilt", "Leans the curved screen back and forward, up to 15 degrees.") {
                    Slider(value: $stage.tiltDeg, in: -15...15)
                        .disabled(!stage.curve)
                        .onChange(of: stage.tiltDeg) { _, _ in stage.persist() }
                }
                setting("Size", "Desk is 0.80 m wide, TV is 1.60 m, Cinema is about 3.2 m. On the flat window this applies when you press Play.") {
                    Picker("Size", selection: $stage.size) {
                        Text("Desk").tag(0)
                        Text("TV").tag(1)
                        Text("Cinema").tag(2)
                    }
                    .pickerStyle(.segmented)
                    .onChange(of: stage.size) { _, _ in stage.persist() }
                }
                if stage.curve {
                    setting("Recenter", "Puts the curved screen in front of you. Nothing else moves it.") {
                        Button("Recenter") { stage.recenter() }
                    }
                }
            }
            .padding(28)
        }
        .frame(width: 520, height: 680)
        .onDisappear { stage.closeSettingsWindow() }
    }

    private func setting<Control: View>(_ title: String, _ detail: String, @ViewBuilder control: () -> Control) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.headline)
            Text(detail).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            control()
        }
    }

    private var gameName: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String)
            ?? (Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String)
            ?? "Game"
    }

    private var gameIcon: UIImage? {
        let info = Bundle.main.infoDictionary
        if let icons = info?["CFBundleIcons"] as? [String: Any],
           let primary = icons["CFBundlePrimaryIcon"] as? [String: Any],
           let files = primary["CFBundleIconFiles"] as? [String],
           let name = files.last,
           let image = UIImage(named: name) { return image }
        return UIImage(named: "AppIcon")
    }
}

@main
struct DmVisionApp: App {
    @State private var stage = VisionStage()
    @State private var immersion: any ImmersionStyle = .mixed

    init() { _ = front_player_prepare() }

    var body: some SwiftUI.Scene {
        WindowGroup {
            PlayHost(stage: stage)
        }
        .defaultSize(width: 1600, height: 900)

        // Its own window, in front of the game window. It does not open with the app, and closing it does not resize the game.
        WindowGroup(id: settingsWindowID) {
            SettingsPanel(stage: stage)
        }
        .defaultSize(width: 520, height: 680)
        .windowResizability(.contentSize)
        .defaultLaunchBehavior(.suppressed)
        .restorationBehavior(.disabled)
        .defaultWindowPlacement { _, _ in
            WindowPlacement(.utilityPanel, size: CGSize(width: 520, height: 680))
        }

        // Mixed, and coexist, so Play keeps the environment the other windows are in. Progressive would replace it with this space, and the space draws nothing, so the room was black. Dim darkens that same environment; the crown sets how far.
        ImmersiveSpace(id: playSpaceID) {
            CurveStage(stage: stage)
        }
        .immersionStyle(selection: $immersion, in: .mixed)
        .immersiveEnvironmentBehavior(.coexist)
    }
}
