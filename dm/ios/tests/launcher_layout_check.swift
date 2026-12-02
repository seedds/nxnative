// The Mac settings window (dm/mac/Launcher.swift), run by test_launcher_storage.py: measure the real grouped Form without creating or showing a window.
import AppKit
import SwiftUI

func checkLauncherLayout(_ model: LauncherModel, defaults: UserDefaults) -> Int {
    NSApplication.shared.setActivationPolicy(.prohibited)
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    func measure(_ advanced: Bool, width: CGFloat) -> CGFloat {
        defaults.set(advanced, forKey: "window.advanced")
        var form: LauncherWindowLayout.FormHeight?
        let view = NSHostingView(rootView: LauncherView(m: model, done: { _ in }, fit: { form = $0 }).defaultAppStorage(defaults))
        view.sizingOptions = []
        // SwiftUI reports the Form's scroll geometry on a later pass, an estimate first and the measured rows a few ms after it, later still on a slow runner (issue #445): run the
        // loop until the report meets the step's expectation and has held for 0.2 s; after 5 s the check sees whatever was reported last
        func settle(_ want: (LauncherWindowLayout.FormHeight) -> Bool) {
            let limit = Date().addingTimeInterval(5)
            var held = form, since = Date()
            while Date() < limit {
                view.layoutSubtreeIfNeeded()
                RunLoop.current.run(until: Date().addingTimeInterval(0.01))
                if form != held { held = form; since = Date() } else if let f = form, want(f), Date().timeIntervalSince(since) >= 0.2 { return }
            }
        }
        view.frame = NSRect(x: 0, y: 0, width: width, height: 660)
        settle { _ in true }
        guard let initialForm = form else { expect(false, "native Form reports its scroll content size"); return 0 }
        let height = 660 + initialForm.extra
        view.frame.size.height = height
        settle { abs($0.extra) < 1 }
        expect(abs(form?.extra ?? .infinity) < 1, "native Form fits its measured height (advanced=\(advanced), width=\(width), height=\(height))")
        // Simulate an external resize (tiling window manager or manual drag): container height changes, content height does not, so fittedIfContentChanged leaves the window alone.
        var lastContent: CGFloat? = form?.content
        view.frame.size.height = height + 200
        settle { abs($0.extra + 200) < 2 }
        if let tiledForm = form {
            let tiledFrame = NSRect(x: 0, y: 0, width: width, height: height + 200)
            expect(LauncherWindowLayout.fittedIfContentChanged(tiledFrame, form: tiledForm, lastContent: &lastContent, visible: NSRect(x: 0, y: 0, width: 1920, height: 1200)) == nil,
                   "external height resize leaves native Form content height unchanged (advanced=\(advanced), width=\(width))")
        } else {
            expect(false, "native Form reports geometry after external resize")
        }
        view.frame.size.height = height
        settle { abs($0.extra) < 1 }
        defaults.set(!advanced, forKey: "window.advanced")
        settle { advanced ? $0.extra < 0 : $0.extra > 0 }
        expect(advanced ? (form?.extra ?? 0) < 0 : (form?.extra ?? 0) > 0, "the same Form reports expansion and collapse after its saved state changes")
        view.frame.size.height += form?.extra ?? 0
        settle { abs($0.extra) < 1 }
        expect(abs(form?.extra ?? .infinity) < 1, "the same Form fits after its saved state changes")
        return height
    }
    for width: CGFloat in [520, 560] {
        // each measurement in its own pool: a hosting view left autoreleased stays alive and lays out its Form again on every later change of window.advanced
        let closed = autoreleasepool { measure(false, width: width) }, open = autoreleasepool { measure(true, width: width) }
        expect(closed > 0 && open > closed, "Advanced expands the measured native content")
    }
    let visible = NSRect(x: -1920, y: 40, width: 1920, height: 900)
    let initial = NSRect(x: -1500, y: 540, width: 560, height: 400)
    let expanded = LauncherWindowLayout.fitted(initial, extraHeight: 300, visible: visible)
    let capped = LauncherWindowLayout.fitted(initial, extraHeight: 1200, visible: visible)
    let collapsed = LauncherWindowLayout.fitted(expanded, extraHeight: -300, visible: visible)
    expect(expanded.maxY == initial.maxY && expanded.height == 700, "expansion preserves the top edge")
    expect(capped == NSRect(x: -1500, y: 40, width: 560, height: 900), "tall content stops at the visible screen frame")
    expect(collapsed == initial, "collapse restores the content height and top edge")

    var fittedContent: CGFloat?
    let firstFit = LauncherWindowLayout.fittedIfContentChanged(initial, form: .init(content: 300, extra: 100), lastContent: &fittedContent, visible: visible)
    expect(firstFit == NSRect(x: -1500, y: 440, width: 560, height: 500), "first scroll geometry fits the window")
    let tiledTaller = NSRect(x: -1500, y: 40, width: 560, height: 900)
    expect(LauncherWindowLayout.fittedIfContentChanged(tiledTaller, form: .init(content: 300, extra: -400), lastContent: &fittedContent, visible: visible) == nil,
           "external taller resize is left alone when content height is unchanged")
    let tiledShorter = NSRect(x: -1500, y: 640, width: 560, height: 300)
    expect(LauncherWindowLayout.fittedIfContentChanged(tiledShorter, form: .init(content: 300, extra: 200), lastContent: &fittedContent, visible: visible) == nil,
           "external shorter resize is left alone when content height is unchanged")
    let afterExpand = LauncherWindowLayout.fittedIfContentChanged(tiledTaller, form: .init(content: 600, extra: -100), lastContent: &fittedContent, visible: visible)
    expect(afterExpand == NSRect(x: -1500, y: 140, width: 560, height: 800), "content height change refits after an external resize")
    expect(LauncherWindowLayout.fittedIfContentChanged(tiledTaller, form: .init(content: 600, extra: -100), lastContent: &fittedContent, visible: visible) == nil,
           "re-tiling back to the same content height does not refit again")
    let afterCap = LauncherWindowLayout.fittedIfContentChanged(initial, form: .init(content: 1500, extra: 1200), lastContent: &fittedContent, visible: visible)
    expect(afterCap == NSRect(x: -1500, y: 40, width: 560, height: 900), "tall content caps at visible screen frame")
    expect(LauncherWindowLayout.fittedIfContentChanged(afterCap!, form: .init(content: 1500, extra: 700), lastContent: &fittedContent, visible: visible) == nil,
           "capped content does not refit again at the same content height")
    let afterCollapse = LauncherWindowLayout.fittedIfContentChanged(afterCap!, form: .init(content: 300, extra: -500), lastContent: &fittedContent, visible: visible)
    expect(afterCollapse == initial, "collapsing capped content shrinks back")
    return failed
}

func checkLockedRangeLayout(_ model: LauncherModel, defaults: UserDefaults, label: String) -> Int {
    NSApplication.shared.setActivationPolicy(.prohibited)
    var failed = 0
    func expect(_ c: Bool, _ what: String) { print((c ? "PASS " : "FAIL ") + what); if !c { failed += 1 } }
    let ok = autoreleasepool { () -> Bool in
        defaults.set(false, forKey: "window.advanced")
        var extra: CGFloat?
        let view = NSHostingView(rootView: LauncherView(m: model, done: { _ in }, fit: { extra = $0.extra }).defaultAppStorage(defaults))
        view.sizingOptions = []
        view.frame = NSRect(x: 0, y: 0, width: 520, height: 660)
        let limit = Date().addingTimeInterval(2)
        while extra == nil && Date() < limit {
            view.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.01))
        }
        return extra != nil
    }
    expect(ok, "SettingRow/LauncherView renders locked range override (\(label)) without trapping")
    return failed
}
