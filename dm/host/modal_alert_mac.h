// Modal alerts the host runs over the game on macOS: the error applet's dialog, the user selector, the software keyboard's input box, the cheats panel's questions, the amiibo
// scan's errors and the GPU-lost notice. Kept in a small header so the host tests can run the real alerts over a floating window without a game.
#pragma once
#import <Cocoa/Cocoa.h>

// An app-modal NSAlert opens at the normal window level (0) wherever AppKit puts it, and Window > Keep on Top or DM_WINDOW_TOP puts the game window at
// NSFloatingWindowLevel, with the cheats panel above it: there the alert opened under the window it was about, while the modal session took every click and key, so the
// game looked frozen (GitHub issue #2292: the user selector). Above `over`, and never under a modal panel, as the error dialog already was (PR #2457).
static inline void modal_alert_raise(NSAlert *a, NSWindow *over) {
    [a layout];
    if (!over) return;
    NSWindowLevel need = over.level + 1;
    if (need < NSModalPanelWindowLevel) need = NSModalPanelWindowLevel;
    if (a.window.level < need) a.window.level = need;
}

// runModal centres an alert that is not on screen yet in NSScreen.mainScreen, the display with the keyboard focus, and leaves one that is on screen where it is. With the focus on
// another display than the game's (the player works there, or plays with a controller), the alert opened there, away from the game it had stopped (issue #2292). So put it on
// `over`'s display first, where AppKit would with the focus on that one: centred, a quarter of the free height above it. An alert larger than the display keeps its top left corner
// on it. AppKit's choice stands when it is `over`'s display already, and without a window or with one off every screen.
static inline void modal_alert_place(NSAlert *a, NSWindow *over) {
    NSScreen *screen = over.screen;
    if (!screen) return;
    NSRect vf = screen.visibleFrame;
    if (NSEqualRects(vf, NSScreen.mainScreen.visibleFrame)) return;
    CGFloat w = vf.size.width - a.window.frame.size.width, h = vf.size.height - a.window.frame.size.height;
    NSPoint at = NSMakePoint(vf.origin.x + floor(MAX(w, 0) / 2), vf.origin.y + floor(h > 0 ? h * 0.75 : h));
    a.window.collectionBehavior |= NSWindowCollectionBehaviorFullScreenAuxiliary;   // allowed on a fullscreen game's Space, as the cheats panel is
    [a.window setFrameOrigin:at];
    [a.window orderFront:nil];
    [a.window setFrameOrigin:at];   // again: a panel's first order-in constrains it to the display of the process's default Space, if it has one
}

static inline NSModalResponse modal_alert_run(NSAlert *a, NSWindow *over) {
    modal_alert_raise(a, over);
    modal_alert_place(a, over);
    return [a runModal];
}
