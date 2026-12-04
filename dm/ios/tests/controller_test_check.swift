// The Mac settings window's controller test (dm/mac/ControllerTest.swift), driven without a keyboard, a mouse or a controller: inputs go in through ControllerTestInput as
// the event monitor and the timer would put them (keys, the pointer's movement, a controller's state), each tick at the game's 120 Hz, and what the game would get comes out
// (input_map.h through keymap_bridge.c: the map, the game's mouse look); then the drawing is rendered and the parts that should be lit are read back as pixels.
// Built by test_controller_test.py with the settings window's sources; prints "controller test: N checks, M failed"
import AppKit
import SwiftUI

@main struct ControllerTestCheck {
    static var checks = 0, fails = 0
    static func check(_ ok: Bool, _ what: String) { checks += 1; if !ok { fails += 1; print("FAIL: \(what)") } }

    /// The drawing of state, rendered 490 × 388 at scale 1: whether the pixel at the grid's (x, y) (ControllerDrawing.at) is the accent colour (lit), not the greys of a part at rest
    @MainActor static func lit(_ state: SwitchInput, _ points: [(CGFloat, CGFloat)]) -> [Bool] {
        let size = CGSize(width: 490, height: 388)
        let r = ImageRenderer(content: ControllerDrawing(state: state).frame(width: size.width, height: size.height).background(Color.white)); r.scale = 1
        guard let img = r.cgImage else { check(false, "the drawing renders"); return points.map { _ in false } }
        let rep = NSBitmapImageRep(cgImage: img)
        return points.map { g in
            let p = ControllerDrawing.at(g.0, g.1, size)
            guard let c = rep.colorAt(x: Int(p.x), y: Int(p.y))?.usingColorSpace(.sRGB) else { return false }
            return c.blueComponent > c.redComponent + 0.25 && c.blueComponent > 0.5   // the accent blue; the parts are black, grey or white
        }
    }

    @MainActor static func main() {
        let dt = 1.0 / 120, input = ControllerTestInput()
        func run(_ n: Int, dx: Double = 0, dy: Double = 0) { for _ in 0..<n { input.move(dx: dx * dt, dy: dy * dt); input.step(dt: dt) } }   // n ticks at dx, dy points/s

        // the mouse on the right stick (sensitivity 2: 300 points/s full over): a steady 150 points/s right holds it about 59% right, as the game's mouse look puts it
        var map = KeyMap(); map.useMouse(0)
        input.configure(map: map, player: 0)
        run(60, dx: 150)
        let want: Int32 = 19333
        check(abs(input.state.sticks[2] - want) < 200 && input.state.sticks[3] == 0 && input.state.sticks[0] == 0, "150 points/s right: the right stick about 59% right (\(input.state.sticks))")
        var lo = Int32.max, hi = Int32.min
        for _ in 0..<30 { run(1, dx: 150); lo = min(lo, input.state.sticks[2]); hi = max(hi, input.state.sticks[2]) }
        check(hi - lo < 50, "a steady speed: a steady stick (\(lo)…\(hi))")
        run(15); check(input.state.sticks[2] == 0, "the pointer stops: the stick back to the middle")
        run(60, dx: 0, dy: -2000); check(input.state.sticks[3] == 32767 && input.state.sticks[2] == 0, "fast up: fully up, nothing sideways")
        run(15)
        // the pointer's position over the drawing, as onContinuousHover reports it: the same as moving by the differences
        input.hover(CGPoint(x: 100, y: 100)); for i in 1...60 { input.hover(CGPoint(x: 100 + Double(i) * 150 * dt, y: 100)); input.step(dt: dt) }
        check(abs(input.state.sticks[2] - want) < 200, "hover positions: the same stick (\(input.state.sticks[2]))")
        input.hover(nil); run(15)
        map.invert(0, true); input.configure(map: map, player: 0)
        run(60, dy: -150); check(abs(input.state.sticks[3] + want) < 200, "Invert Y axis: up is the stick down (\(input.state.sticks[3]))")

        // keys: J is A, Shift + ↑ the right stick up (not the D-pad), a key held with the mouse the further over
        map = KeyMap(); input.configure(map: map, player: 0)
        input.key(38, down: true); input.step(dt: dt); check(input.state.buttons == 1, "J: A")
        input.key(38, down: false); input.key(126, down: true, mods: 1); input.step(dt: dt)
        check(input.state.sticks[3] == 32767 && !input.state.pressed(13), "Shift + ↑: the right stick up, no D-pad")
        input.key(126, down: false, mods: 0); input.key(126, down: true); input.step(dt: dt); check(input.state.pressed(13) && input.state.sticks[3] == 0, "↑: D-pad up")
        input.key(126, down: false); input.step(dt: dt); check(input.state == SwitchInput(), "all up: nothing")
        input.key(33, down: true); input.step(dt: dt); check(input.state.buttons == 1 << 26, "[: SL (bit 26)")
        input.key(30, down: true); input.key(33, down: false); input.step(dt: dt); check(input.state.buttons == 1 << 27, "]: SR (bit 27)")
        input.key(30, down: false); input.step(dt: dt)

        // the motion controls: the mouse turns the controller, tilts it, held at 1.2 rad
        map.useMouse(2); input.configure(map: map, player: 0)
        run(120, dx: 200); check(input.state.motion && input.state.yaw < -0.4 && input.state.yaw > -0.5 && input.state.sticks == [0, 0, 0, 0], "right: turned right about 0.5 rad (\(input.state.yaw))")
        run(240, dy: -400); check(input.state.tilt > 1.19, "up: tilted up to 1.2 rad (\(input.state.tilt))")

        // a controller: player 2's A and B swapped; any controller in the settings window, through player 2's mapping
        map = KeyMap("P2.A=pad:b P2.B=pad:a"); input.configure(map: map, player: 1)
        input.padState = (1, [0, 0, 32767, 0]); input.step(dt: dt)
        check(input.state.buttons == 2 && input.state.sticks == [0, 0, 32767, 0], "player 2's controller: A sends B, the right stick right")
        input.configure(map: map, player: 0); input.step(dt: dt)
        check(input.state.buttons == 1, "player 1's controller: A is A")
        // player 1: the keyboard and the controllers together, buttons ORed, each stick axis the further over (hle_hid.c)
        input.key(40, down: true); input.padState = (1, [0, 16000, 0, 0]); input.step(dt: dt)
        check(input.state.buttons == 3 && input.state.sticks == [0, 16000, 0, 0], "player 1: K (B) and the controller's A, its left stick (\(input.state.buttons), \(input.state.sticks))")
        input.key(13, down: true); input.step(dt: dt)
        check(input.state.sticks[1] == 32767, "player 1: W fully up beats the controller's half (\(input.state.sticks))")
        input.configure(map: map, player: 1); input.step(dt: dt)
        check(input.state.buttons == 2 && input.state.sticks == [0, 16000, 0, 0], "player 2: the keyboard's keys are not theirs, only the controller (\(input.state.buttons))")
        input.key(40, down: false); input.key(13, down: false); input.padState = nil

        // a controller's motion on the dials: shown while it is live; on player 1 the newer of it and the mouse bound to the motion controls
        map = KeyMap(); input.configure(map: map, player: 1); input.padMotionStub = true
        input.padMotion = nil; input.step(dt: dt); check(!input.state.motion, "no controller motion: the dials off")
        input.padMotion = PadMotion(tilt: 0.3, yaw: -0.2, idle: 0); input.step(dt: dt)
        check(input.state.motion && input.state.tilt == 0.3 && input.state.yaw == -0.2, "a controller tilted up and turned right: the dials show it")
        map.useMouse(2); input.configure(map: map, player: 0)
        input.padMotion = PadMotion(tilt: 0.3, yaw: -0.2, idle: 5); run(30, dx: 200)
        check(input.state.motion && input.state.yaw < -0.05 && input.state.tilt == 0, "the mouse moved since the controller turned: the mouse's turn (\(input.state.yaw))")
        input.padMotion = PadMotion(tilt: 0.3, yaw: -0.2, idle: 0); run(1)
        check(input.state.tilt == 0.3, "the controller turned since: its tilt (\(input.state.tilt))")
        input.padMotionStub = false; input.padMotion = nil

        // the drawing (ControllerDrawing's grid): lit where the state says, not elsewhere. Right stick (685, 545) pushed right: its cap 28 right; A (919, 397), B (832, 484);
        // the D-pad's up arm (390, 485); the left stick (255, 395); ZR's bar (710…970, 112…152); samples off the lettering
        var s = SwitchInput(); s.buttons = 1; s.sticks = [0, 0, 32767, 0]
        let l = lit(s, [(750, 545), (630, 545), (945, 397), (832, 510), (408, 470), (255, 395)])
        check(l == [true, false, true, false, false, false], "drawn: the right stick's cap right, A lit, B, the D-pad and the left stick not (\(l))")
        s = SwitchInput(); s.buttons = 1 << 13 | 1 << 9; s.sticks = [-32767, 32767, 0, 0]
        let l2 = lit(s, [(408, 470), (760, 132), (255 - 20 - 20, 395 - 20 - 20), (255 + 45, 395 + 45), (750, 545)])
        check(l2 == [true, true, true, false, false], "drawn: D-pad up, ZR, the left stick's cap up and left (\(l2))")
        let l3 = lit(SwitchInput(), [(255, 395), (685, 545), (945, 397), (408, 470), (760, 132), (440, 810), (572, 810)])
        check(l3 == [false, false, false, false, false, false, false], "drawn at rest: nothing lit (\(l3))")
        s = SwitchInput(); s.buttons = 1 << 26   // SL's bar (424…544, 790…830) under the arch, SR's (556…676) beside it; samples off the lettering
        let l4 = lit(s, [(440, 810), (572, 810)])
        check(l4 == [true, false], "drawn: SL lit, SR not (\(l4))")

        print("controller test: \(checks) checks, \(fails) failed")
        exit(fails == 0 ? 0 : 1)
    }
}
