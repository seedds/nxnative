// The controller test of the Mac settings window's Controller mapping sheet (Launcher.swift KeyMapSheet's Test…): a drawing of a Switch 2 Pro Controller's layout (our own
// vector drawing: shoulders, two sticks, the D-pad, A B X Y, + and −) that shows what the game would get from the device shown (MapDevice), through its mapping: a
// button lit while its Switch input is pressed, each stick's dot where the stick is pushed, the shake and the motion turns as chips below. The keyboard and mouse: the keys held (a chord as the game resolves it, input_map.h km_resolve), the mouse's buttons clicked on the window and its movement over the drawing (its speed as a
// stick's deflection, at the output's sensitivity, as mouselook_mac.h measures it). A controller: the connected controllers of that kind
// (GameController, read as the host's default mapping reads it: PadInputs), through the controller map they play by (pad_map.h pm_apply). Mouse movement goes through the game's own mouse look (input_map.h
// km_mouse_step, ticked at the game's 120 Hz), so what the drawing shows is what the game gets. The motion controls are analog: the turn and the tilt they hold, as two dials, from the mouse bound to them or from a controller's own motion sensor (pad_bridge.m: turned into an
// orientation as the host does; the one that moved last shows).
// Keys pressed while the test is open reach nothing else (Return is not Done).
import AppKit
import SwiftUI

/// What the game would get, as the drawing shows it: buttons (DM_BTN_* bits, the shake as bit 63), the sticks (lx, ly, rx, ry in ±32767, y up), and while the mouse turns the
/// motion sensor its tilt (radians from rest, up positive) and its turn (radians in all, right negative)
struct SwitchInput: Equatable {
    var buttons: UInt64 = 0
    var sticks: [Int32] = [0, 0, 0, 0]
    var motion = false
    var tilt = 0.0, yaw = 0.0
    func pressed(_ bit: Int) -> Bool { buttons >> UInt64(bit) & 1 != 0 }
}

/// The sheet: the drawing, the shake and the motion dials, what to do, and Done
struct ControllerTestSheet: View {
    let map: KeyMap
    let device: MapDevice
    @Environment(\.dismiss) private var dismiss
    @StateObject private var input = ControllerTestInput()

    var body: some View {
        VStack(spacing: 14) {
            Text(device.name).font(.headline)
            VStack(spacing: 14) {   // on a card of the settings window's box colour and corners (Box in LauncherRow.swift)
                ControllerDrawing(state: input.state)
                    .frame(width: 440, height: 440 / ControllerDrawing.aspect)
                    .contentShape(Rectangle())
                    .onContinuousHover { phase in if case .active(let p) = phase { input.hover(p) } else { input.hover(nil) } }
                HStack(spacing: 24) {   // what the drawing has no part for: the shake, and the motion sensor's turn and tilt
                    VStack(spacing: 6) {
                        Circle().fill(input.state.pressed(63) ? Color.accentColor : Color(nsColor: .quaternaryLabelColor)).frame(width: 22, height: 22)
                        Text("Shake").font(.caption).foregroundStyle(.secondary)
                    }
                    MotionDial(angle: input.state.yaw, range: nil, on: input.state.motion, name: "Turn")
                    MotionDial(angle: input.state.tilt, range: 1.2, on: input.state.motion, name: "Tilt")
                }
            }
            .padding(16).frame(maxWidth: .infinity)
            .background(Surface.box, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            Text(device.key == nil ? "Press keys or click, and move the mouse over the controller or rest a finger on the trackpad for the inputs bound to its movement. What lights up is what the game gets."
                 : "Press buttons and push the sticks on the \(device.name). What lights up is what the game gets from it.")
                .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
            HStack { Spacer(); Button("Done") { dismiss() }.keyboardShortcut(.defaultAction) }
        }
        .padding(20)
        .frame(width: 580)
        .background(Surface.ground)
        .onAppear { input.start(map: map, device: device) }
        .onDisappear { input.stop() }
    }
}

/// A motion dial: the controller seen from above (Turn: free, a full turn round the dial) or from the side (Tilt: up to ±range radians from rest), its needle at the angle
struct MotionDial: View {
    let angle: Double, range: Double?, on: Bool, name: String
    var body: some View {
        VStack(spacing: 6) {
            Canvas { c, size in
                let mid = CGPoint(x: size.width / 2, y: size.height / 2), rad = min(size.width, size.height) / 2 - 2
                c.stroke(Path(ellipseIn: CGRect(x: mid.x - rad, y: mid.y - rad, width: rad * 2, height: rad * 2)), with: .color(Color(nsColor: .tertiaryLabelColor)), lineWidth: 1.5)
                if let r = range {   // the tilt's limits
                    for a in [-r, r] { var p = Path(); p.move(to: mid); p.addLine(to: CGPoint(x: mid.x + cos(a) * rad, y: mid.y - sin(a) * rad)); c.stroke(p, with: .color(Color(nsColor: .quaternaryLabelColor)), lineWidth: 1) }
                }
                // Turn: up is ahead, a turn right clockwise (yaw negative); Tilt: right is level, up is tilted up
                let a = range == nil ? Double.pi / 2 + angle : angle
                let tip = CGPoint(x: mid.x + cos(a) * (rad - 4), y: mid.y - sin(a) * (rad - 4))
                var needle = Path(); needle.move(to: mid); needle.addLine(to: tip)
                c.stroke(needle, with: .color(on ? Color.accentColor : Color(nsColor: .tertiaryLabelColor)), style: StrokeStyle(lineWidth: 3, lineCap: .round))
            }
            .frame(width: 44, height: 44)
            Text(on ? String(format: "%@ %+.0f°", name, angle * 180 / .pi) : name).font(.caption).monospacedDigit().foregroundStyle(.secondary)
        }
    }
}

/// The input behind the drawing: the keys and mouse buttons held and the mouse's movement (the keyboard's view), or the controllers (a controller's), read 120 times a second,
/// as the game reads the mouse. The pieces a check can drive without a keyboard, a mouse or a controller: key, move, padState and step
final class ControllerTestInput: ObservableObject {
    @Published var state = SwitchInput()
    private(set) var map = KeyMap(), device = MapDevice.keyboard
    private var keys = KeyMap.keyState()                    // the keys and mouse buttons held, as the game holds them (input_map.h km_state)
    private var dx = 0.0, dy = 0.0, last: CGPoint?          // the pointer's movement over the drawing since the last tick (y down), and where it was
    private var mouse = KeyMap.mouseState(), lastTick = 0.0
    // A trackpad's finger, followed as the game follows it (keymap_mouse.h km_tp): the finger stick as the map's TRACKPAD says, the edge spin unless DM_TRACKPAD_EDGE is 0
    static let edgeSpin = ProcessInfo.processInfo.environment["DM_TRACKPAD_EDGE"].map { (Int($0) ?? 1) != 0 } ?? true
    private var tp = KeyMap.touchState(stick: true, edge: edgeSpin), finger: (any NSCopying & NSObjectProtocol)?
    private var mouse2 = KeyMap.mouseState(), shifted = false     // the motion turns while the mode shift holds (MOTIONHOLD)
    var now: () -> Double = CACurrentMediaTime                // a check's clock
    var padState: ((UInt64, [Int32]))? = nil                // a check's stand-in for the controllers
    var padMotion: PadMotion?, padMotionStub = false        // and for their motion (with padMotionStub set)
    private var timer: Timer?, monitor: Any?

    func configure(map: KeyMap, device: MapDevice) {
        self.map = map; self.device = device; mouse = KeyMap.mouseState(); keys = KeyMap.keyState()
        tp = KeyMap.touchState(stick: !map.trackpadSwipe, edge: Self.edgeSpin); finger = nil; mouse2 = KeyMap.mouseState(); shifted = false
    }
    func start(map: KeyMap, device: MapDevice) {
        configure(map: map, device: device)
        if let v = NSApp.keyWindow?.contentView { Self.allowTouches(v) }   // a trackpad's fingers, as the game reads them (mouselook_mac.h)
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .otherMouseDown, .otherMouseUp, .gesture]) { [weak self] e in
            guard let self else { return e }
            switch e.type {
            case .gesture:
                if self.device.key == nil { self.touches(e.touches(matching: .any, in: nil)) }
                return e
            case .flagsChanged:   // Shift, Control or Option: a key of the map when bound, and a chord's modifier (keyboard_mac.h kb_start)
                if let bit = KeyMap.modifierBits[Int(e.keyCode)] { self.key(Int(e.keyCode), down: e.modifierFlags.rawValue & bit != 0) }
                return e
            case .keyDown, .keyUp:
                if e.modifierFlags.contains(.command) { return e }   // ⌘ shortcuts stay the menus'
                self.key(Int(e.keyCode), down: e.type == .keyDown, mods: KeyMap.mods(e.modifierFlags))
                return nil   // nothing else gets the key: Return is no Done, Esc no close
            default:
                guard self.device.key == nil, let k = KeyMap.mouseKey(Int(e.buttonNumber)) else { return e }
                self.key(k, down: e.type == .leftMouseDown || e.type == .rightMouseDown || e.type == .otherMouseDown, mods: KeyMap.mods(e.modifierFlags))
                return e
            }
        }
        PadInputs.motionStart()
        lastTick = CACurrentMediaTime()
        timer = Timer.scheduledTimer(withTimeInterval: 1.0 / 120, repeats: true) { [weak self] _ in
            guard let self else { return }
            let now = CACurrentMediaTime(); self.step(dt: now - self.lastTick); self.lastTick = now
        }
    }
    func stop() {
        if let m = monitor { NSEvent.removeMonitor(m) }
        timer?.invalidate(); timer = nil; monitor = nil
        PadInputs.motionStop()
    }

    func key(_ code: Int, down: Bool, mods: Int = 0) {   // as the game's kb_on_key: a chord resolved as the key goes down; macOS may restart a trackpad finger's touch around it
        map.key(&keys, code, down: down, mods: mods); KeyMap.touchKey(&tp, now: now())
    }
    private static func allowTouches(_ v: NSView) { v.allowedTouchTypes = .indirect; v.wantsRestingTouches = true; v.subviews.forEach(allowTouches) }
    /// A trackpad's touches (an event's): the first finger down is followed, as in the game (mouselook_mac.h ml_touches)
    func touches(_ ts: Set<NSTouch>) {
        let f = ts.first { t in finger.map { t.identity.isEqual($0) } ?? !t.phase.isDisjoint(with: [.began, .moved, .stationary]) }
        if finger != nil, f == nil || !f!.phase.isDisjoint(with: [.ended, .cancelled]) { finger = nil; touchEnded(); return }
        guard let f, f.phase.isDisjoint(with: [.ended, .cancelled]) else { return }
        let fresh = finger == nil; finger = f.identity
        touch(fresh: fresh, x: f.normalizedPosition.x * f.deviceSize.width, y: f.normalizedPosition.y * f.deviceSize.height, nx: f.normalizedPosition.x, ny: f.normalizedPosition.y)
    }
    /// The pieces touches drives, which a check drives too: a touch of the finger (fresh: a new touch), and its end
    func touch(fresh: Bool, x: Double, y: Double, nx: Double, ny: Double) { KeyMap.touch(&tp, fresh: fresh, x: x, y: y, nx: nx, ny: ny, now: now()) }
    func touchEnded() { if KeyMap.touchEnd(&tp, now: now()) && !map.trackpadSwipe { KeyMap.mouseStill(&mouse) } }
    func move(dx: Double, dy: Double) { self.dx += dx; self.dy += dy }
    /// The pointer over the drawing (nil: it left): its movement since the last report
    func hover(_ p: CGPoint?) {
        if let p, let l = last { move(dx: p.x - l.x, dy: p.y - l.y) }
        last = p
    }

    /// A tick: what the game would get now
    func step(dt: Double) {
        var s = SwitchInput()
        if device.key == nil {   // the keyboard and the mouse
            (s.buttons, s.sticks) = KeyMap.held(keys)   // the buttons, SL / SR, the shake and the sticks the keys hold (input_map.h km_buttons, km_sticks)
            if KeyMap.touchTick(&tp, dx: &dx, dy: &dy, dt: dt, now: now()) && !map.trackpadSwipe { KeyMap.mouseStill(&mouse) }   // a finger at an edge: its movement goes on
            var m = map.mouseTick(&mouse, &mouse2, shifted: &shifted, held: s.buttons, dx: dx, dy: dy, dt: dt); dx = 0; dy = 0   // the game's mouse look, with its mode shift
            if !shifted { map.touchSticks(tp, &m.sticks) }   // a trackpad finger holds the sticks the mouse drives (keymap_mouse.h km_tp_sticks)
            s.buttons |= m.press
            for i in 0..<4 where abs(m.sticks[i]) > abs(s.sticks[i]) { s.sticks[i] = m.sticks[i] }   // the further over wins, as input_map.h km_sticks
            if let mo = m.motion { s.motion = true; s.tilt = mo.tilt; s.yaw = mo.yaw }
        } else if let key = device.key {   // the controllers shown, through the map they play by
            let (b, a) = padState ?? PadInputs.state(of: key)
            (s.buttons, s.sticks) = map.remap(pad: map.padFind(key), b, a)
            if let pm = padMotionStub ? padMotion : PadInputs.motion() { s.motion = true; s.tilt = pm.tilt; s.yaw = pm.yaw }   // a controller's motion on the dials
        }
        if s != state { state = s }
    }
}

/// The drawing: the Switch 2 Pro Controller's front, traced from Nintendo's product photo onto a 1100 × 1100 grid (the photo's pixels at 1100 wide; drawn: x 0…1100, y 100…970;
/// the body's outline measured from the photo's silhouette row by row, ControllerDrawing.outline), in our own
/// shapes and without the logo, the sticks ringed in the Joy-Con 2's blue and red: a black body with long grips; the shoulders drawn as light grey bars above it (ZL over L, ZR over R), as the controller's top shows them; the
/// left stick and A B X Y high, the D-pad (one cross) and the right stick low; − and + wide apart, Capture and Home closer in under them, C at the bottom between the D-pad and the
/// right stick (shown dim: the game gets none of these three); SL and SR, which a Pro Controller does not have, as two small bars in the gap under the arch. Each part lights while the game gets its input; a stick's cap sits where the stick is pushed, and its ring
/// glows while it is pressed in
struct ControllerDrawing: View {
    let state: SwitchInput
    static let aspect: CGFloat = 1100.0 / 870   // the drawn area's width over its height
    /// A point of the grid in a view of that size (the controller centred, scaled to fit)
    static func at(_ x: CGFloat, _ y: CGFloat, _ size: CGSize) -> CGPoint {
        let k = min(size.width / 1100, size.height / 870), ox = (size.width - 1100 * k) / 2, oy = (size.height - 870 * k) / 2
        return CGPoint(x: ox + x * k, y: oy + (y - 100) * k)
    }
    /// The body's right half, measured from the photo's silhouette (its dark pixels' extent every 40 rows; the top edge's curve, the grip's tip and the arch filled in), clockwise
    /// from the top's middle to the arch's, both on the axis: the left half is its mirror about x 548.5
    static let outline: [CGPoint] = [(548, 212), (700, 213), (820, 216), (895, 224), (945, 240), (980, 265), (1007, 300), (1019, 340), (1029, 380), (1037, 420), (1046, 460),
                                     (1053, 500), (1060, 540), (1067, 580), (1074, 620), (1080, 660), (1087, 700), (1092, 740), (1096, 780), (1095, 820), (1089, 860), (1073, 900),
                                     (1045, 932), (1005, 950), (975, 944), (945, 925), (919, 900), (893, 860), (871, 820), (852, 780), (831, 740), (800, 718), (700, 712), (548, 711)].map { CGPoint(x: $0.0, y: $0.1) }
    private let shell = Color(white: 0.13), well = Color(white: 0.2), part = Color(white: 0.17), edge = Color(white: 0.3), ink = Color(white: 0.85), lit = Color.accentColor
    private let shoulder = Color(white: 0.78), shoulderInk = Color(white: 0.3)
    private let blue = Color(red: 0.25, green: 0.66, blue: 1), red = Color(red: 1, green: 0.36, blue: 0.36)

    var body: some View {
        Canvas { c, size in
            let k = min(size.width / 1100, size.height / 870)
            func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint { ControllerDrawing.at(x, y, size) }
            func r(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect { let o = pt(x, y); return CGRect(x: o.x, y: o.y, width: w * k, height: h * k) }
            func circle(_ x: CGFloat, _ y: CGFloat, _ rad: CGFloat) -> Path { Path(ellipseIn: r(x - rad, y - rad, rad * 2, rad * 2)) }
            func label(_ s: String, _ x: CGFloat, _ y: CGFloat, _ color: Color, _ size: CGFloat) {
                c.draw(Text(s).font(.system(size: size * k, weight: .medium, design: .rounded)).foregroundColor(color), at: pt(x, y))
            }
            func button(_ p: Path, _ on: Bool, fill: Color? = nil) { c.fill(p, with: .color(on ? lit : fill ?? part)); c.stroke(p, with: .color(on ? lit : edge), lineWidth: 1.2) }

            // shoulders: light grey bars over the top corners, ZL / ZR above L / R, the same gap under each
            for flip in [false, true] {
                for (top, bit, name) in [(112.0, flip ? 9 : 8, flip ? "ZR" : "ZL"), (162.0, flip ? 7 : 6, flip ? "R" : "L")] {
                    let x0: CGFloat = flip ? 1100 - 130 - 260 : 130
                    button(Path(roundedRect: r(x0, top, 260, 40), cornerRadius: 18 * k), state.pressed(bit), fill: shoulder)
                    label(name, x0 + 130, top + 20, state.pressed(bit) ? .white : shoulderInk, 26)
                }
            }
            // the body: the measured outline, its right half then its mirror, through a smooth curve (Catmull-Rom) round every point
            let half = ControllerDrawing.outline, mirror = half.reversed().map { CGPoint(x: 1097 - $0.x, y: $0.y) }
            let ring = Array(half) + Array(mirror.dropFirst().dropLast())   // the halves meet on the axis: its two points (the top's and the arch's middle) once each
            var body = Path()
            body.move(to: pt(ring[0].x, ring[0].y))
            for i in 0..<ring.count {
                let p0 = ring[(i + ring.count - 1) % ring.count], p1 = ring[i], p2 = ring[(i + 1) % ring.count], p3 = ring[(i + 2) % ring.count]
                body.addCurve(to: pt(p2.x, p2.y), control1: pt(p1.x + (p2.x - p0.x) / 6, p1.y + (p2.y - p0.y) / 6), control2: pt(p2.x - (p3.x - p1.x) / 6, p2.y - (p3.y - p1.y) / 6))
            }
            body.closeSubpath()
            c.fill(body, with: .linearGradient(Gradient(colors: [Color(white: 0.2), shell]), startPoint: pt(550, 212), endPoint: pt(550, 950)))
            c.stroke(body, with: .color(edge), lineWidth: 1.5)
            // the sticks: a coloured ring, the well, the cap where the stick is pushed; a glow round the ring while the stick is pressed in
            for (x, y, i, press, ring) in [(255.0, 395.0, 0, 4, blue), (685.0, 545.0, 2, 5, red)] {   // the rings in the Joy-Con 2's colours: left blue, right red
                if state.pressed(press) { c.stroke(circle(x, y, 94), with: .color(lit), lineWidth: 8 * k) }
                c.fill(circle(x, y, 84), with: .color(ring)); c.fill(circle(x, y, 76), with: .color(well))
                c.fill(circle(x, y, 70), with: .color(Color(white: 0.08)))
                let dx = CGFloat(state.sticks[i]) / 32767 * 28, dy = -CGFloat(state.sticks[i + 1]) / 32767 * 28
                let moved = dx != 0 || dy != 0
                button(circle(x + dx, y + dy, 46), moved || state.pressed(press))
                c.stroke(circle(x + dx, y + dy, 34), with: .color(moved || state.pressed(press) ? .white.opacity(0.35) : edge), lineWidth: 1.5)
            }
            // the D-pad: one cross; each arm lights for its direction (12 left, 13 up, 14 right, 15 down)
            let cross = Path { p in p.addRoundedRect(in: r(300, 515, 180, 60), cornerSize: CGSize(width: 10 * k, height: 10 * k)); p.addRoundedRect(in: r(360, 455, 60, 180), cornerSize: CGSize(width: 10 * k, height: 10 * k)) }
            c.fill(cross, with: .color(part)); c.stroke(cross, with: .color(edge), lineWidth: 1.2)
            for (x, y, w, h, bit, arrow, ax, ay) in [(360.0, 455.0, 60.0, 60.0, 13, "▲", 390.0, 482.0), (360.0, 575.0, 60.0, 60.0, 15, "▼", 390.0, 608.0),
                                                     (300.0, 515.0, 60.0, 60.0, 12, "◀", 327.0, 545.0), (420.0, 515.0, 60.0, 60.0, 14, "▶", 453.0, 545.0)] {
                if state.pressed(bit) { c.fill(Path(roundedRect: r(x, y, w, h), cornerRadius: 10 * k), with: .color(lit)) }
                label(arrow, ax, ay, state.pressed(bit) ? .white : Color(white: 0.55), 16)
            }
            // A B X Y: right, bottom, top, left, round the centre (832, 397)
            for (dx, dy, bit, name) in [(87.0, 0.0, 0, "A"), (0.0, 87.0, 1, "B"), (0.0, -87.0, 2, "X"), (-87.0, 0.0, 3, "Y")] {
                button(circle(832 + dx, 397 + dy, 42), state.pressed(bit)); label(name, 832 + dx, 397 + dy, state.pressed(bit) ? .white : ink, 34)
            }
            // − and + wide apart; Capture and Home closer in under them, C at the bottom middle: dim, the game gets none of these three
            for (x, bit, name) in [(415.0, 11, "−"), (680.0, 10, "+")] { button(circle(x, 310, 24), state.pressed(bit)); label(name, x, 308, state.pressed(bit) ? .white : ink, 34) }
            c.fill(Path(roundedRect: r(458, 375, 44, 44), cornerRadius: 8 * k), with: .color(part)); c.stroke(circle(480, 397, 12), with: .color(Color(white: 0.45)), lineWidth: 1.5)
            c.fill(Path(roundedRect: r(589, 374, 46, 46), cornerRadius: 14 * k), with: .color(part)); label("⌂", 612, 396, Color(white: 0.5), 24)
            c.fill(Path(roundedRect: r(525, 612, 40, 40), cornerRadius: 8 * k), with: .color(part)); label("C", 545, 632, Color(white: 0.5), 22)
            // SL and SR: not on this controller, but a target of the map (a single Joy-Con's rail buttons, bits 26 and 27): bars like the shoulders', in the gap under the arch
            for (x0, bit, name) in [(424.0, 26, "SL"), (556.0, 27, "SR")] {
                button(Path(roundedRect: r(x0, 790, 120, 40), cornerRadius: 18 * k), state.pressed(bit), fill: shoulder)
                label(name, x0 + 60, 810, state.pressed(bit) ? .white : shoulderInk, 24)
            }
        }
    }
}
