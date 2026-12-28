// The Mac settings window (dm/mac/Launcher.swift), run by test_launcher_storage.py: the height its main page reports for the window, measured on the real view
// without creating or showing a window, the secondary Advanced page layout, the frame the window takes for a height, row symbols, and cloud-folder path shortening;
// and, in a run of its own, the Cloud saves row while Play checks the cloud's save (checkCloudSavesDuringPlay).
import AppKit
import SwiftUI

@_silgen_name("ss_pack")   // dm/host/save_sync.h; the last argument is an ss_meta
private func ss_pack(_ save: UnsafePointer<CChar>, _ title: UnsafePointer<CChar>, _ out: UnsafePointer<CChar>, _ meta: UnsafeMutableRawPointer) -> Int32

func checkLauncherLayout(_ model: LauncherModel, defaults: UserDefaults) -> Int {
    NSApplication.shared.setActivationPolicy(.prohibited)
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    func measureMain(width: CGFloat) -> CGFloat {
        var wanted: CGFloat?, reports = 0
        let view = NSHostingView(rootView: LauncherView(m: model, done: { _ in }, fit: { wanted = $0; reports += 1 }).defaultAppStorage(defaults))
        view.sizingOptions = []
        // The content reports its height on a pass after it is laid out, later on a slow runner (issue #445): run the loop until the report meets the step's
        // expectation and has held for 0.2 s; after 5 s the check sees whatever was reported last
        func settle(_ want: (CGFloat) -> Bool) {
            let limit = Date().addingTimeInterval(5)
            var held = wanted, since = Date()
            while Date() < limit {
                view.layoutSubtreeIfNeeded()
                RunLoop.current.run(until: Date().addingTimeInterval(0.01))
                if wanted != held { held = wanted; since = Date() } else if let h = wanted, want(h), Date().timeIntervalSince(since) >= 0.2 { return }
            }
        }
        view.frame = NSRect(x: 0, y: 0, width: width, height: LauncherWindowLayout.minHeight)
        settle { _ in true }
        guard let height = wanted else { expect(false, "the main page reports its height"); return 0 }
        expect(height > 300 && height < 2000, "the main page reports a height a window can take (width=\(width), height=\(height))")
        // The height is the main page's own: resizing the hosting view (or capping to a shorter screen) changes nothing
        let before = reports
        view.frame.size.height = max(height + 52, LauncherWindowLayout.minHeight)
        settle { _ in true }
        view.frame.size.height = 400
        settle { _ in true }
        expect(wanted == height && reports == before, "the reported height does not follow the window's (\(reports - before) more reports, \(wanted ?? 0) after \(height))")
        return height
    }
    var basic: CGFloat = 0
    for width: CGFloat in [520, 560] {
        // each measurement in its own pool: a hosting view left autoreleased stays alive on later UserDefaults changes
        basic = autoreleasepool { measureMain(width: width) }
    }
    // Show this window at launch, the window's last line, says how to see the window again only while it is switched off: one more line, which the window makes room for
    defaults.set(false, forKey: "window.show")
    let hinted = autoreleasepool { measureMain(width: 560) }
    defaults.removeObject(forKey: "window.show")
    expect(hinted > basic + 4 && hinted < basic + 35, "switched off, Show this window at launch adds its one line to the reported height (\(hinted) after \(basic))")

    // The secondary Advanced navigation page lays out cleanly inside the fixed window without requesting a window resize
    let advancedReports = autoreleasepool { () -> Int in
        var reports = 0
        let prevNet = model.values["DM_NETWORK"]
        model.values["DM_NETWORK"] = "lan"
        defer { model.values["DM_NETWORK"] = prevNet }
        let view = NSHostingView(rootView: LauncherView(m: model, initialAdvanced: true, done: { _ in }, fit: { _ in reports += 1 }).defaultAppStorage(defaults))
        view.sizingOptions = []
        view.frame = NSRect(x: 0, y: 0, width: 560, height: LauncherWindowLayout.minHeight)
        for _ in 0..<10 {
            view.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.01))
        }
        return reports
    }
    expect(advancedReports == 0, "secondary Advanced page lays out inside the fixed window without triggering fit()")

    // Real NSWindow check: resizable + .fullScreenNone (floats in tiling WMs without AXFullScreenButton, keeps Zoom and minSize),
    // and Advanced bar is unclipped and receives clicks in the top titlebar safe area (issue #3665)
    autoreleasepool {
        let w = LauncherWindowLayout.makeWindow(title: "Test")
        w.alphaValue = 0
        let barHeight = w.frame.height - w.contentLayoutRect.height
        let host = SettingsHost(rootView: LauncherView(m: model, bar: barHeight, initialAdvanced: true, done: { _ in }, fit: { _ in }).defaultAppStorage(defaults))
        host.sizingOptions = [.minSize]
        w.contentView = host
        w.orderBack(nil)
        defer { w.orderOut(nil) }
        for _ in 0..<25 {
            host.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.01))
        }
        expect(w.styleMask.contains(.resizable) && w.collectionBehavior.contains(.fullScreenNone)
               && w.accessibilityFullScreenButton() == nil && (w.standardWindowButton(.zoomButton)?.isEnabled ?? false),
               "launcher window is resizable with .fullScreenNone (no AXFullScreenButton, zoom enabled)")
        expect(w.minSize.width >= LauncherWindowLayout.minWidth && w.minSize.height >= LauncherWindowLayout.least,
               "launcher window keeps its minimum size after SwiftUI layout (\(w.minSize))")
        let clippedTop = host.subviews.contains { $0.clipsToBounds && $0.frame.maxY < w.frame.height - 1 }
        expect(!clippedTop, "Advanced page is not clipped below the top titlebar safe area")
        if let themeFrame = w.contentView?.superview {
            let topY = w.frame.height - barHeight / 2
            let backHit = themeFrame.hitTest(NSPoint(x: 115, y: topY))
            let dragHit = themeFrame.hitTest(NSPoint(x: 340, y: topY))
            let playHit = themeFrame.hitTest(NSPoint(x: w.frame.width - 55, y: topY))
            expect(backHit === host && playHit === host,
                   "Advanced bar Back and Play buttons receive clicks in the titlebar area (back=\(backHit.map { NSStringFromClass(type(of: $0)) } ?? "nil"), play=\(playHit.map { NSStringFromClass(type(of: $0)) } ?? "nil"))")
            expect((dragHit?.mouseDownCanMoveWindow ?? false) && dragHit.map { !NSStringFromClass(type(of: $0)).contains("ScrollView") } == true,
                   "Advanced bar empty area drags the window (drag=\(dragHit.map { NSStringFromClass(type(of: $0)) } ?? "nil"))")
            // Resizing wider keeps the Play button anchored to the trailing edge and preserves minSize
            w.setFrame(NSRect(origin: w.frame.origin, size: NSSize(width: 760, height: 740)), display: false)
            for _ in 0..<15 {
                host.layoutSubtreeIfNeeded()
                RunLoop.current.run(until: Date().addingTimeInterval(0.01))
            }
            let widePlayHit = themeFrame.hitTest(NSPoint(x: w.frame.width - 55, y: w.frame.height - barHeight / 2))
            expect(widePlayHit === host && w.minSize.width >= LauncherWindowLayout.minWidth && w.minSize.height >= LauncherWindowLayout.least,
                   "widened launcher window keeps Advanced bar Play hit-testing and minSize (\(w.minSize))")
        } else {
            expect(false, "launcher NSWindow has an NSThemeFrame superview")
        }
    }

    // Every row's symbol (and auxiliary UI symbols) is a symbol of this system or one drawn here, in rows of one length
    let extraSymbols = ["gearshape", "slider.horizontal.3", "icloud", "waveform.badge.mic", "person.2", "arrow.down.circle", "arrow.up.circle", "memorychip"]
    let missing = (Array(Symbols.rows.values) + extraSymbols).filter { Symbols.drawn[$0] == nil && NSImage(systemSymbolName: $0, accessibilityDescription: nil) == nil }
    expect(missing.isEmpty, "every row's symbol is one this system has, or is drawn (missing: \(missing))")
    let squares = Symbols.drawn.values.compactMap { drawn -> [String]? in if case .squares(let rows) = drawn { return rows }; return nil }
    expect(!squares.isEmpty && squares.allSatisfy { rows in !rows.isEmpty && rows.allSatisfy { $0.count == rows[0].count && $0.allSatisfy { "#.".contains($0) } } } && Symbols.drawn.keys.allSatisfy { Symbols.rows.values.contains($0) },
           "a symbol drawn from squares is a rectangle of them, and every drawn symbol has a row")

    // The cloud folder's path is shortened by whole folders (CloudSavesRow.fitting), under iCloud Drive and outside it
    expect(CloudSavesRow.fitting(CloudSavesRow.drive + "/Games/Switch Saves/Zelda") == ["iCloud Drive › Games › Switch Saves › Zelda", "… › Games › Switch Saves › Zelda", "… › Switch Saves › Zelda", "… › Zelda"],
           "a cloud folder's path leaves out leading folders, whole ones")
    expect(CloudSavesRow.fitting("/Volumes/SSD/saves") == ["/Volumes/SSD/saves", "…/SSD/saves", "…/saves"] && CloudSavesRow.fitting("/saves") == ["/saves"] && CloudSavesRow.fitting(CloudSavesRow.drive) == ["iCloud Drive"],
           "so does a path outside iCloud Drive; a single folder is shown whole")

    // The window keeps a margin to the screen's top and bottom edges, by the screen's height (LauncherWindowLayout.margin): 56 pt on this one
    let visible = NSRect(x: -1920, y: 40, width: 1920, height: 900)
    func screen(_ height: CGFloat) -> NSRect { NSRect(x: 0, y: 0, width: 1800, height: height) }
    expect(LauncherWindowLayout.margin(visible) == 56 && LauncherWindowLayout.margin(screen(1046)) == 64 && LauncherWindowLayout.margin(screen(1410)) == 64
           && LauncherWindowLayout.margin(screen(730)) == 25 && LauncherWindowLayout.margin(screen(600)) == 20, "the margin grows with the screen, from 20 to 64 pt")
    let topEdge = NSRect(x: -1500, y: 484, width: 560, height: 400)   // top edge at visible.maxY - margin (884)
    let expanded = LauncherWindowLayout.fitted(topEdge, height: 700, visible: visible)
    let capped = LauncherWindowLayout.fitted(topEdge, height: 1600, visible: visible)
    let collapsed = LauncherWindowLayout.fitted(expanded, height: 400, visible: visible)
    expect(expanded.maxY == topEdge.maxY && expanded.height == 700, "growth preserves the top edge within the top margin")
    expect(capped == NSRect(x: -1500, y: 96, width: 560, height: 788), "tall content stops inside top and bottom screen margins")
    expect(collapsed == topEdge, "shrinking restores the height and top edge")
    let aboveMargin = NSRect(x: -1500, y: 540, width: 560, height: 400)   // top edge right at visible.maxY (940)
    expect(LauncherWindowLayout.fitted(aboveMargin, height: 1600, visible: visible) == NSRect(x: -1500, y: 96, width: 560, height: 788),
           "a window flush with the menu bar is clamped inside the top and bottom margins")
    let centred = NSRect(x: -1500, y: 300, width: 560, height: 400)   // top edge 240 pt below top of screen
    expect(LauncherWindowLayout.fitted(centred, height: 900, visible: visible) == NSRect(x: -1500, y: 96, width: 560, height: 604),
           "a window lower on the screen keeps its top edge and stops a margin above the screen's bottom")
    let low = NSRect(x: -1500, y: 40, width: 560, height: 100)   // dragged to the screen's bottom edge
    expect(LauncherWindowLayout.fitted(low, height: 900, visible: visible) == NSRect(x: -1500, y: -180, width: 560, height: 320),
           "a window at the screen's bottom edge is not closed to a strip")
    let small = screen(730), smallTop = NSRect(x: 100, y: 305, width: 560, height: 400)
    expect(LauncherWindowLayout.fitted(smallTop, height: 672, visible: small).height == 672 && LauncherWindowLayout.fitted(smallTop, height: 1490, visible: small).height == 680,
           "a small laptop's screen fits the main settings and caps tall content with margins")
    return failed
}

func checkLockedRangeLayout(_ model: LauncherModel, defaults: UserDefaults, label: String) -> Int {
    NSApplication.shared.setActivationPolicy(.prohibited)
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    let ok = autoreleasepool { () -> Bool in
        var measured: CGFloat?
        let view = NSHostingView(rootView: LauncherView(m: model, done: { _ in }, fit: { measured = $0 }).defaultAppStorage(defaults))
        view.sizingOptions = []
        view.frame = NSRect(x: 0, y: 0, width: 520, height: LauncherWindowLayout.minHeight)
        let limit = Date().addingTimeInterval(2)
        while measured == nil && Date() < limit {
            view.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.01))
        }
        return measured != nil
    }
    expect(ok, "LauncherView renders locked range override (\(label)) without trapping")
    return failed
}

/// The folder Play compares is the folder the game starts with: the Cloud saves row takes no click while the check runs, and does again once it is over.
/// The window, its rows, Play and the check (save_sync.c, save_sync_apple.m) are the app's own. The window is never put on the screen, its questions are answered with
/// Cancel instead of shown, and its preferences are a file in `scratch`. The check runs as long as this holds a coordinated write on the cloud's file, as iCloud does while it brings one.
func checkCloudSavesDuringPlay(_ settings: [Setting], scratch: URL) -> Int {
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    let d = UserDefaults(suiteName: scratch.appendingPathComponent("cloud-saves-test").path)!
    let standard: @convention(block) (AnyObject) -> UserDefaults = { _ in d }
    method_setImplementation(class_getClassMethod(UserDefaults.self, #selector(getter: UserDefaults.standard))!, imp_implementationWithBlock(standard))
    var asked: [String] = []
    let cancel: @convention(block) (NSAlert) -> Int = { alert in   // the last button of every question (SaveCheck.ask)
        asked.append(alert.messageText)
        return NSApplication.ModalResponse.alertFirstButtonReturn.rawValue + alert.buttons.count - 1
    }
    method_setImplementation(class_getInstanceMethod(NSAlert.self, #selector(NSAlert.runModal))!, imp_implementationWithBlock(cancel))
    for name in ["DM_USER", "DM_NICK", "DM_SAVE_SYNC", "DM_SAVE_SYNC_CHOICE"] { unsetenv(name) }
    setenv("DM_ENV_FILE_KEYS", "", 1); setenv("DM_ENV_LAUNCH_KEYS", "", 1)

    // This Mac's save, a cloud folder with the same save and one with another save, which only the player can choose between
    let title = Bundle.main.object(forInfoDictionaryKey: "DMTitleID") as! String
    let root = scratch.appendingPathComponent("cloud-saves")
    func write(_ text: String, to dir: String) -> String {
        let url = root.appendingPathComponent(dir)
        try! FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        try! Data(text.utf8).write(to: url.appendingPathComponent("slot"))
        return url.path
    }
    func cloudFile(_ folder: String) -> URL { root.appendingPathComponent("\(folder)/\(title)/save.dmsync") }
    func cloud(_ folder: String, holding save: String) {
        try! FileManager.default.createDirectory(at: cloudFile(folder).deletingLastPathComponent(), withIntermediateDirectories: true)
        let meta = UnsafeMutableRawPointer.allocate(byteCount: 4096, alignment: 16)
        defer { meta.deallocate() }
        expect(ss_pack(save, title, cloudFile(folder).path, meta) == 0, "a cloud save to compare with (\(folder))")
    }
    let save = write("this Mac's", to: "save")
    cloud("same", holding: save)
    cloud("other", holding: write("the iPhone's", to: "iphone"))
    setenv("DM_SAVE", save, 1)
    func choose(_ folder: String) { d.set(root.appendingPathComponent(folder).path, forKey: "cloudSaves.folder") }   // what the row's Choose Another Folder… does
    choose("same")

    NSApplication.shared.setActivationPolicy(.prohibited)
    var started: [String] = []   // the folder each start has, as launcher.c passes it on
    let w = LauncherWindowLayout.makeWindow(title: "Test")
    let host = SettingsHost(rootView: LauncherView(m: LauncherModel(settings), done: { _ in started.append((SaveCheck.effectiveFolder() as NSString).lastPathComponent) }, fit: { _ in }))
    w.contentView = host
    // On macOS 26 SwiftUI Menu renders an NSPopUpButton subview; on macOS 27 it renders natively and exposes its title/value and enabled state via accessibility nodes.
    func popUp(_ title: String, in view: NSView) -> NSPopUpButton? {
        if let button = view as? NSPopUpButton, button.title == title { return button }
        for sub in view.subviews { if let button = popUp(title, in: sub) { return button } }
        return nil
    }
    func axEnabled(_ title: String, in node: AnyObject) -> Bool? {
        guard let obj = node as? NSObject else { return nil }
        let match = [
            #selector(NSAccessibilityElement.accessibilityTitle),
            #selector(NSAccessibilityElement.accessibilityLabel),
            #selector(NSAccessibilityElement.accessibilityValue),
        ].contains { obj.responds(to: $0) && (obj.perform($0)?.takeUnretainedValue() as? String) == title }
        if match, obj.responds(to: #selector(NSAccessibilityElement.isAccessibilityEnabled)),
           let enabled = obj.value(forKey: "accessibilityEnabled") as? Bool {
            return enabled
        }
        if obj.responds(to: #selector(NSAccessibilityElement.accessibilityChildren)),
           let children = obj.perform(#selector(NSAccessibilityElement.accessibilityChildren))?.takeUnretainedValue() as? [AnyObject] {
            for child in children { if let enabled = axEnabled(title, in: child) { return enabled } }
        }
        return nil
    }
    func controlEnabled(_ title: String) -> Bool? {
        if let button = popUp(title, in: host) { return button.isEnabled }
        return axEnabled(title, in: host)
    }
    func user() -> Bool? { controlEnabled(AccountUsers.nickname(slot: 0)) }
    func cloudSaves() -> Bool? { controlEnabled("Change…") }
    func wait(_ done: () -> Bool) -> Bool {
        let limit = Date().addingTimeInterval(10)
        var since: Date?   // held for 0.2 s, so every row has had the change
        while Date() < limit {
            host.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.01))
            if !done() { since = nil } else if let s = since { if Date().timeIntervalSince(s) >= 0.2 { return true } } else { since = Date() }
        }
        return false
    }
    let returnKey = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: w.windowNumber, context: nil,
                                     characters: "\r", charactersIgnoringModifiers: "\r", isARepeat: false, keyCode: 36)!
    /// Presses Play and runs `during` while the check waits for the cloud's file; returns once the check is over (the User row, locked for as long as it runs, says so)
    func play(_ folder: String, during: () -> Void) {
        let held = DispatchSemaphore(value: 0), release = DispatchSemaphore(value: 0), file = cloudFile(folder)
        Thread.detachNewThread { NSFileCoordinator().coordinate(writingItemAt: file, options: [], error: nil) { _ in held.signal(); release.wait() } }
        expect(held.wait(timeout: .now() + 10) == .success, "the cloud's file is held (\(folder))")
        let before = (started.count, asked.count)
        expect(w.performKeyEquivalent(with: returnKey) && wait { user() == false } && before == (started.count, asked.count), "Play checks the cloud's save (\(folder)): User is locked, nothing started or asked yet")
        during()
        release.signal()
        expect(wait { user() == true }, "the check is over (\(folder))")
    }

    expect(wait { user() == true && cloudSaves() == true }, "User and Cloud saves can be changed before Play")
    play("same") {
        let open = cloudSaves()
        expect(open == false, "Cloud saves takes no click while its folder is being checked")
        if open == true { choose("other") }   // a player who picks another folder now
    }
    expect(started == ["same"] && asked.isEmpty, "the game starts with the folder that was checked (checked: same, started with: \(started), questions: \(asked))")
    expect(cloudSaves() == true, "Cloud saves can be changed again after a check with nothing to ask")

    choose("other")   // before Play: now the player is asked
    play("other") { expect(cloudSaves() == false, "Cloud saves takes no click while the other folder is being checked") }
    expect(asked == [SaveSyncReport.chooseTitle] && started.count == 1, "a folder with another save asks which one to play, and Cancel starts nothing (questions: \(asked))")
    expect(cloudSaves() == true, "Cloud saves can be changed again after Cancel")

    try! FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: cloudFile("other").path)
    play("other") {}
    expect(asked.last == SaveSyncReport.unreadableTitle && started.count == 1, "a cloud save that cannot be read says so (questions: \(asked))")
    expect(cloudSaves() == true, "Cloud saves can be changed again after a check that failed")
    expect(!w.isVisible, "the window was never on the screen")
    return failed
}
