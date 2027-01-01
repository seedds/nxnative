// Modal alerts the host runs over the game on macOS: the error applet's dialog, the user selector, the software keyboard's input box, the cheats panel's questions, the amiibo
// scan's errors and the GPU-lost notice. Kept in a small header so the host tests can run the real alerts over a floating window without a game.
#pragma once
#import <Cocoa/Cocoa.h>

// An app-modal NSAlert opens at the normal window level (0) wherever AppKit puts it, and Window > Keep on Top or DM_WINDOW_TOP puts the game window at
// NSFloatingWindowLevel, with the cheats panel above it: there the alert opened under the window it was about, while the modal session took every click and key, so the
// game looked frozen (GitHub issue #2292: the user selector). Above `over`, and never under a modal panel, as the error dialog already was (PR #2457).
static inline void modal_alert_raise(NSAlert *a, NSWindow *over) {
    if (!over) return;
    NSWindowLevel need = over.level + 1;
    if (need < NSModalPanelWindowLevel) need = NSModalPanelWindowLevel;
    if (a.window.level < need) a.window.level = need;
}

// runModal centres an alert that is not on screen yet in NSScreen.mainScreen and orders it in standalone (no parentWindow), which lets AppKit constrain a first order-in to
// defaultSpaceForConnection (typically the built-in display where the process launched) and put it on the active Space instead of `over`'s Space (including a fullscreen game's
// Space on an external display; issue #2292). When `over` is a visible, non-miniaturized NSWindow on a screen, attach the alert as its child window so WindowServer binds it to
// `over`'s ordering group and Space regardless of NSScreen.mainScreen, then restore FullScreenAuxiliary and the target origin on `over`'s display. Keep the standalone fallback
// for invisible/stand-in windows (host tests) when their display differs from NSScreen.mainScreen, and leave AppKit's choice alone without a window or with one off every screen.
static inline BOOL modal_alert_place(NSAlert *a, NSWindow *over) {
    NSScreen *screen = over.screen;
    if (!screen) return NO;
    BOOL attach = [over isKindOfClass:NSWindow.class] && over.visible && !over.miniaturized;
    NSRect vf = screen.visibleFrame;
    if (!attach && NSEqualRects(vf, NSScreen.mainScreen.visibleFrame)) return NO;
    CGFloat w = vf.size.width - a.window.frame.size.width, h = vf.size.height - a.window.frame.size.height;
    NSPoint at = NSMakePoint(vf.origin.x + floor(MAX(w, 0) / 2), vf.origin.y + floor(h > 0 ? h * 0.75 : h));
    a.window.collectionBehavior |= NSWindowCollectionBehaviorFullScreenAuxiliary;   // allowed on a fullscreen game's Space, as the cheats panel is
    [a.window setFrameOrigin:at];
    if (attach) {
        [over addChildWindow:a.window ordered:NSWindowAbove];
        a.window.collectionBehavior |= NSWindowCollectionBehaviorFullScreenAuxiliary;   // addChildWindow: replaces collectionBehavior with IgnoresCycle
    } else {
        [a.window orderFront:nil];
    }
    [a.window setFrameOrigin:at];   // again: a panel's first order-in constrains it to the display of the process's default Space, if it has one
    return attach;
}

static inline NSModalResponse modal_alert_run(NSAlert *a, NSWindow *over) {
    [a layout];
    BOOL attached = modal_alert_place(a, over);
    modal_alert_raise(a, over);   // after addChildWindow:, which resets the child's level to over.level
    NSModalResponse r = [a runModal];
    if (attached) [over removeChildWindow:a.window];   // fullscreen order-out does not auto-detach a child window
    return r;
}
