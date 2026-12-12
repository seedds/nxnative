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
        input.configure(map: map, device: .keyboard)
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
        map.invert(0, true); input.configure(map: map, device: .keyboard)
        run(60, dy: -150); check(abs(input.state.sticks[3] + want) < 200, "Invert Y axis: up is the stick down (\(input.state.sticks[3]))")

        // a trackpad's finger, as the game follows it (keymap_mouse.h km_tp): a stick where it holds, a key's restart of its touch not letting go, a lift letting go,
        // an edge spinning the motion turns on (the window's own clock, so the restart's timing is the measured one)
        var clock = 100.0; input.now = { clock }
        func tick(_ n: Int = 1) { for _ in 0..<n { clock += dt; input.step(dt: dt) } }
        map = KeyMap(); map.useMouse(0); input.configure(map: map, device: .keyboard)
        do {
            input.touch(fresh: true, x: 100, y: 100, nx: 0.3, ny: 0.5); input.touch(fresh: false, x: 115, y: 100, nx: 0.35, ny: 0.5); tick()
            check(abs(input.state.sticks[2] - 16384) < 2, "a finger half the radius right of where it landed: the right stick half right (\(input.state.sticks[2]))")
            tick(30); check(abs(input.state.sticks[2] - 16384) < 2, "the finger resting there: the push held, as a thumb holds a stick")
            input.key(38, down: true); clock += 0.01; input.touchEnded(); tick(10)
            check(abs(input.state.sticks[2] - 16384) < 2 && input.state.buttons == 1, "J goes down and macOS ends the touch: A, and the stick keeps its push")
            input.touch(fresh: true, x: 115.5, y: 100, nx: 0.35, ny: 0.5); tick()
            check(abs(input.state.sticks[2] - 16384) < 1000, "the touch begins again where it was: the same finger, its push going on (\(input.state.sticks[2]))")
            input.key(38, down: false); clock += 1; input.touchEnded(); tick()
            check(input.state.sticks[2] == 0, "the finger lifted: the stick back to the middle")
        }
        if ControllerTestInput.edgeSpin {
            map.useMouse(2); input.configure(map: map, device: .keyboard)
            input.touch(fresh: true, x: 100, y: 100, nx: 0.5, ny: 0.5)
            for _ in 0..<20 { input.move(dx: 0, dy: -400 * dt); tick() }
            let t0 = input.state.tilt; input.touch(fresh: false, x: 100, y: 200, nx: 0.5, ny: 0.97); tick(30)
            check(input.state.tilt > t0 + 0.05, "the finger resting at the trackpad's top after moving up: the controller goes on tilting up (\(t0) → \(input.state.tilt))")
            input.touch(fresh: false, x: 100, y: 180, nx: 0.5, ny: 0.85); tick(15); let t1 = input.state.tilt; tick(30)   // the turn's smoothing settles first
            check(abs(input.state.tilt - t1) < 0.01, "it moves back in: the tilt stops (\(t1) → \(input.state.tilt))")
            clock += 1; input.touchEnded(); tick()
        }
        // the mode shift (MOTIONHOLD=ZR): while ZR's key is held the mouse turns the motion controls and the right stick rests; TRACKPAD=swipe: no finger stick
        map = KeyMap("ZR=j MOTIONHOLD=ZR"); map.useMouse(0); input.configure(map: map, device: .keyboard)
        for _ in 0..<30 { input.move(dx: 150 * dt, dy: 0); tick() }
        check(input.state.sticks[2] > 0 && !input.state.motion, "ZR up: the mouse moves the right stick")
        input.key(38, down: true); for _ in 0..<30 { input.move(dx: 150 * dt, dy: 0); tick() }
        check(input.state.pressed(9) && input.state.sticks[2] == 0 && input.state.motion && input.state.yaw < -0.05, "J (ZR) held: ZR, the right stick at rest, the motion controls turned right (\(input.state.yaw))")
        input.key(38, down: false); tick()
        check(!input.state.motion || input.state.sticks[2] == 0, "J let go: the stick again")
        map = KeyMap("TRACKPAD=swipe"); map.useMouse(0); input.configure(map: map, device: .keyboard)
        input.touch(fresh: true, x: 100, y: 100, nx: 0.3, ny: 0.5); input.touch(fresh: false, x: 130, y: 100, nx: 0.4, ny: 0.5); tick(5)
        check(input.state.sticks[2] == 0, "TRACKPAD=swipe: a finger resting off its landing place holds no stick")
        clock += 1; input.touchEnded(); tick()
        input.now = CACurrentMediaTime

        // keys: J is A, Shift + ↑ the right stick up (not the D-pad), a key held with the mouse the further over
        map = KeyMap(); input.configure(map: map, device: .keyboard)
        input.key(38, down: true); input.step(dt: dt); check(input.state.buttons == 1, "J: A")
        input.key(38, down: false); input.key(126, down: true, mods: 1); input.step(dt: dt)
        check(input.state.sticks[3] == 32767 && !input.state.pressed(13), "Shift + ↑: the right stick up, no D-pad")
        input.key(126, down: false, mods: 0); input.key(126, down: true); input.step(dt: dt); check(input.state.pressed(13) && input.state.sticks[3] == 0, "↑: D-pad up")
        input.key(126, down: false); input.step(dt: dt); check(input.state == SwitchInput(), "all up: nothing")
        input.key(33, down: true); input.step(dt: dt); check(input.state.buttons == 1 << 26, "[: SL (bit 26)")
        input.key(30, down: true); input.key(33, down: false); input.step(dt: dt); check(input.state.buttons == 1 << 27, "]: SR (bit 27)")
        input.key(30, down: false); input.step(dt: dt)
        map = KeyMap("Y=shift+j"); input.configure(map: map, device: .keyboard)   // a key keeps what it pressed, as in the game: Shift after J is no Shift + J
        input.key(38, down: true); input.key(56, down: true); input.step(dt: dt); check(input.state.buttons == 1, "J held, then Shift: still A (Shift + J is Y)")
        input.key(56, down: false); input.key(38, down: false); input.key(38, down: true, mods: 1); input.step(dt: dt); check(input.state.buttons == 1 << 3, "Shift + J: Y")
        input.key(38, down: false); input.step(dt: dt)

        // the motion controls: the mouse turns the controller, tilts it, held at 1.2 rad
        map.useMouse(2); input.configure(map: map, device: .keyboard)
        run(120, dx: 200); check(input.state.motion && input.state.yaw < -0.4 && input.state.yaw > -0.5 && input.state.sticks == [0, 0, 0, 0], "right: turned right about 0.5 rad (\(input.state.yaw))")
        run(240, dy: -400); check(input.state.tilt > 1.19, "up: tilted up to 1.2 rad (\(input.state.tilt))")

        // a controller: the Pro Controller's own map, A and B swapped; another controller the default; the keyboard's view has no controller
        let pro = MapDevice.controller("Pro Controller")
        check(pro.key == "pro-controller" && MapDevice.name(key: "xbox-wireless-controller") == "Xbox Wireless Controller", "a controller's key, and a key's name")
        map = KeyMap("pro-controller.A=pad:b pro-controller.B=pad:a"); input.configure(map: map, device: pro)
        input.padState = (1, [0, 0, 32767, 0]); input.step(dt: dt)
        check(input.state.buttons == 2 && input.state.sticks == [0, 0, 32767, 0], "the Pro Controller: A sends B, the right stick right")
        input.configure(map: map, device: MapDevice.controller("Xbox Wireless Controller")); input.step(dt: dt)
        check(input.state.buttons == 1, "a controller without a map of its own: the default, A is A")
        input.configure(map: map, device: .keyboard); input.step(dt: dt)
        check(input.state.buttons == 0 && input.state.sticks == [0, 0, 0, 0], "the keyboard's view: no controller (\(input.state.buttons))")
        input.padState = nil
        // a controller map made in the window: the default, then its own; the form before controller maps (A=j,pad:a) reads, its controller inputs left out
        map = KeyMap("A=j,pad:x"); check(map.string == KeyMap("A=j").string && map.padOwn("pro-controller") == nil && map.padAdd("pro-controller") == 1 && map.padKeys == ["pro-controller"], "a map of its own made")
        check(map.inputs(.controller, 1, 0) == [KeyMap.padSlot(0)], "as the default: A is the pad's A")
        map.padRemove("pro-controller"); check(map.padKeys.isEmpty && map.string == KeyMap("A=j").string, "and dropped")

        // a controller's motion on the dials: shown while it is live
        map = KeyMap(); input.configure(map: map, device: pro); input.padMotionStub = true
        input.padMotion = nil; input.step(dt: dt); check(!input.state.motion, "no controller motion: the dials off")
        input.padMotion = PadMotion(tilt: 0.3, yaw: -0.2, idle: 0); input.step(dt: dt)
        check(input.state.motion && input.state.tilt == 0.3 && input.state.yaw == -0.2, "a controller tilted up and turned right: the dials show it")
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

        // Buttons by letter: the window's choice reaches the pad reader before a read (the window sets the environment only at Play), so a pad is read as in the game
        let lettersWas = PadInputs.letters
        unsetenv("DM_PAD_LETTERS")
        PadInputs.letters = { true }; _ = PadInputs.state()
        check(String(cString: getenv("DM_PAD_LETTERS")) == "1", "Buttons by letter on in the window: the pads are read by letter")
        PadInputs.letters = { false }; _ = PadInputs.held()
        check(String(cString: getenv("DM_PAD_LETTERS")) == "0", "Buttons by letter turned off again: read by position")
        PadInputs.letters = lettersWas; unsetenv("DM_PAD_LETTERS")

        print("controller test: \(checks) checks, \(fails) failed")
        exit(fails == 0 ? 0 : 1)
    }
}
