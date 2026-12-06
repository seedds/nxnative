// Play, Back and Quit from a game controller in the Mac settings window (dm/mac/Launcher.swift LauncherPad), run by test_launcher_storage.py:
// the state-machine decisions (fed button samples without a controller) and headless AppKit takesInput(in:) guards.
import AppKit

func checkLauncherPad() -> Int {
    NSApplication.shared.setActivationPolicy(.prohibited)
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    typealias Sample = (a: Bool, b: Bool, window: Bool, play: Bool, adv: Bool)
    func run(_ samples: [Sample]) -> [LauncherPad.Action?] {
        var pad = LauncherPad()
        return samples.map { pad.step(a: $0.a, b: $0.b, window: $0.window, playEnabled: $0.play, inAdvanced: $0.adv) }
    }
    let idle: Sample = (false, false, true, true, false)
    let a: Sample = (true, false, true, true, false)
    let b: Sample = (false, true, true, true, false)
    func modal(_ s: Sample) -> Sample { (s.a, s.b, false, s.play, s.adv) }
    func checking(_ s: Sample) -> Sample { (s.a, s.b, s.window, false, s.adv) }
    func adv(_ s: Sample) -> Sample { (s.a, s.b, s.window, s.play, true) }

    expect(run([idle, a, a, idle]) == [nil, nil, nil, .play], "A is Play on its release, not its press: the button is up when the host starts")
    expect(run([idle, b, idle]) == [nil, nil, .quit], "B is Quit on its release on the main page")
    expect(run([adv(idle), adv(b), adv(idle)]) == [nil, nil, .back], "B returns from Advanced settings instead of quitting")
    expect(run([adv(idle), adv(a), adv(idle)]) == [nil, nil, .play], "A starts Play from Advanced settings as well")
    expect(run([adv(idle), adv(b), adv(idle), idle, b, idle]) == [nil, nil, .back, nil, nil, .quit], "after B returns from Advanced settings, the next B press quits on the main page")
    expect(run([adv(idle), adv(b), b, idle]) == [nil, nil, nil, nil], "a B pressed in Advanced settings and held when returning to the main page does not quit on release")
    expect(run([a, a, idle, idle]) == [nil, nil, nil, nil], "an A already held when the window takes input is no Play")
    expect(run([a, idle, a, idle]) == [nil, nil, nil, .play], "after such an A is let go, the next press and release is Play")
    expect(run([idle, a, modal(a), modal(idle), idle]) == [nil, nil, nil, nil, nil], "an A pressed before a modal/popover opens and let go in it is no Play")
    expect(run([idle, b, modal(b), modal(idle), idle]) == [nil, nil, nil, nil, nil], "a B pressed before a modal/popover opens and let go in it is no Quit")
    expect(run([idle, modal(a), modal(idle), idle]) == [nil, nil, nil, nil], "an A pressed and let go while a modal/popover is up answers nothing")
    expect(run([idle, modal(a), a, idle]) == [nil, nil, nil, nil], "an A pressed in a modal/popover and held after it closes is no Play")
    expect(run([idle, modal(idle), idle, a, idle]) == [nil, nil, nil, nil, .play], "after a modal/popover closes, a new press is Play")
    expect(run([idle, modal(idle), a, idle]) == [nil, nil, nil, nil], "an A seen down at the first sample after a modal/popover closes is no Play (it may be the alert's)")
    expect(run([idle, checking(a), checking(idle), idle]) == [nil, nil, nil, nil], "A does nothing while Play is disabled (the cloud-save check)")
    expect(run([idle, checking(b), checking(idle)]) == [nil, nil, .quit], "B quits during the cloud-save check on the main page")
    expect(run([adv(idle), checking(adv(b)), checking(adv(idle))]) == [nil, nil, .back], "B returns from Advanced settings during the cloud-save check")
    expect(run([idle, a, checking(a), checking(idle)]) == [nil, nil, nil, nil], "an A whose Play became disabled before its release is dropped")
    expect(run([idle, (true, true, true, true, false), idle]) == [nil, nil, .play], "A and B let go together: Play")
    expect(run([idle, a, (true, true, true, true, false), b, idle]) == [nil, nil, nil, .play, .quit], "each button is a click of its own")

    // Headless AppKit takesInput(in:) predicate checks
    expect(!LauncherPad.takesInput(in: nil), "nil key window does not take controller input")
    let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 200, height: 100), styleMask: [.titled], backing: .buffered, defer: false)
    expect(!LauncherPad.takesInput(in: panel), "an NSPanel does not take controller input")

    let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 300), styleMask: [.titled, .closable], backing: .buffered, defer: false)
    let anchor = NSView(frame: NSRect(x: 20, y: 20, width: 100, height: 30))
    w.contentView = NSView(frame: NSRect(x: 0, y: 0, width: 400, height: 300))
    w.contentView?.addSubview(anchor)
    w.orderFront(nil)
    defer { w.orderOut(nil) }

    expect(LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "clean settings window takes controller input")
    expect(!LauncherPad.takesInput(in: w, modalWindow: panel, runLoopMode: .default), "modal window blocks controller input")
    expect(!LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .eventTracking), "menu event-tracking mode blocks controller input")

    // Active text editing (LanPeersRow TextField field editor is an NSTextView firstResponder)
    let tv = NSTextView(frame: NSRect(x: 0, y: 0, width: 120, height: 24))
    w.contentView?.addSubview(tv)
    expect(w.makeFirstResponder(tv) && !LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "active NSTextView editing blocks controller input")
    w.makeFirstResponder(nil)
    expect(LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "clearing NSTextView firstResponder restores controller input")

    // Open InfoPopover (NSPopover with .applicationDefined behavior attaches as a visible child window while w stays key)
    let popVC = NSViewController()
    popVC.view = NSView(frame: NSRect(x: 0, y: 0, width: 120, height: 60))
    let popover = NSPopover()
    popover.contentViewController = popVC
    popover.behavior = .applicationDefined
    popover.animates = false
    popover.show(relativeTo: anchor.bounds, of: anchor, preferredEdge: .minY)
    expect(popover.isShown && !LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "open NSPopover blocks controller input on parent window")
    if let popWin = popVC.view.window {
        expect(!LauncherPad.takesInput(in: popWin, modalWindow: nil, runLoopMode: .default), "popover window itself never takes controller input")
    }
    popover.close()
    expect(!popover.isShown && LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "closing NSPopover restores controller input")

    // Attached sheet
    let sheet = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 220, height: 100), styleMask: [.titled], backing: .buffered, defer: false)
    w.beginSheet(sheet) { _ in }
    expect(w.attachedSheet != nil && !LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "attached sheet blocks controller input")
    w.endSheet(sheet)
    expect(w.attachedSheet == nil && LauncherPad.takesInput(in: w, modalWindow: nil, runLoopMode: .default), "ending sheet restores controller input")

    return failed
}
