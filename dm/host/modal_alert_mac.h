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

static inline NSModalResponse modal_alert_run(NSAlert *a, NSWindow *over) {
    modal_alert_raise(a, over);
    return [a runModal];
}
