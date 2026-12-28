// Main-thread only. GameController stays connected, including motion and
// haptics. Never install global event taps or consume another window's input.
static asc_pad_watch asc_pad;
static asc_source asc_owner;
static int asc_released;
static _Atomic int asc_captured; // exit() may run on the guest thread
static void asc_restore_cursor_on_exit(void) {
    if (atomic_load(&asc_captured)) CGAssociateMouseAndMouseCursorPosition(true);
}
static int asc_sample_x, asc_sample_y;
static double asc_dx, asc_dy, asc_motion_time, asc_scroll, asc_wheel_until, asc_last_scroll;
static NSTimer *asc_timer;

static void asc_release(void) {
    [asc_timer invalidate]; asc_timer = nil;
    asc_dx = asc_dy = asc_scroll = asc_motion_time = asc_wheel_until = asc_last_scroll = 0;
    asc_sample_x = asc_sample_y = asc_rx = asc_ry = 0; asc_held = 0;
    if (asc_captured) {
        CGAssociateMouseAndMouseCursorPosition(true);
        asc_captured = 0;
        [NSCursor setHiddenUntilMouseMoves:NO];
        [NSCursor unhide];
    }
    push();
}
static void asc_yield_pointer(void) {
    asc_released = 1;
    asc_release();
    [NSCursor setHiddenUntilMouseMoves:NO];
}
static int asc_allowed(void) {
    return asc_enabled && g_in.kbd_on && g_win.isKeyWindow && NSApp.isActive &&
        !g_text_box && !g_win.attachedSheet && !NSApp.modalWindow &&
        !cp_blocks_input(g_cp.phase) && !hq_blocks_input(g_hq.phase);
}
static void asc_desktop(void) {
    if (asc_owner == ASC_DESKTOP) return;
    asc_owner = ASC_DESKTOP;
    // The player-one HID merger would otherwise retain held gamepad values.
    dm_pad_set_player(0, 0, 0, 0, 0, 0);
}
static int asc_controller(uint64_t buttons, int lx, int ly, int rx, int ry) {
    if (!asc_enabled || !asc_allowed()) return 1;
    int intent = asc_pad_intent(&asc_pad, buttons, lx, ly, rx, ry);
    asc_source prior = asc_owner;
    if (!asc_route_pad(&asc_owner, intent)) return 0;
    if (intent && (prior != ASC_GAMEPAD || asc_captured)) {
        key_state_clear(&g_key_state);
        asc_release();
        LOG("input: controller active");
    }
    return 1;
}
static void asc_tick(void) {
    if (!asc_allowed()) { asc_release(); return; }
    double now = CACurrentMediaTime();
    int x = asc_rx, y = asc_ry;
    unsigned held = asc_held;
    if (asc_dx || asc_dy) {
        asc_sample_x = asc_camera_axis(asc_dx, asc_map.sensitivity, asc_map.flip_x);
        asc_sample_y = asc_camera_axis(-asc_dy, asc_map.sensitivity, asc_map.flip_y);
    }
    double weight = asc_motion_weight(now - asc_motion_time);
    asc_rx = (int)(asc_sample_x * weight);
    asc_ry = (int)(asc_sample_y * weight);
    asc_dx = asc_dy = 0;
    if (now >= asc_wheel_until) asc_held &= 7u;
    if (held != asc_held || x != asc_rx || y != asc_ry) push();
    if (!asc_rx && !asc_ry && !(asc_held & 24u)) {
        [asc_timer invalidate]; asc_timer = nil;
    }
}
static void asc_schedule(void) {
    if (!asc_timer) asc_timer = [NSTimer scheduledTimerWithTimeInterval:1./120 repeats:YES
        block:^(NSTimer *timer) { (void)timer; asc_tick(); }];
}
static void asc_capture(void) {
    if (asc_captured || !asc_allowed() || asc_released) return;
    NSView *view = g_win.contentView;
    if (!NSPointInRect([view convertPoint:g_win.mouseLocationOutsideOfEventStream fromView:nil], view.bounds)) return;
    if (CGAssociateMouseAndMouseCursorPosition(false) != kCGErrorSuccess) return;
    asc_captured = 1; asc_desktop();
    [NSCursor setHiddenUntilMouseMoves:NO]; [NSCursor hide];
    LOG("input: desktop camera captured");
}
static void asc_install_pointer(NSWindow *win) {
    if (!asc_enabled) return;
    atexit(asc_restore_cursor_on_exit);
    win.acceptsMouseMovedEvents = YES;
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    for (NSNotificationName name in @[NSApplicationWillResignActiveNotification, NSApplicationWillTerminateNotification,
                                      NSMenuDidBeginTrackingNotification, NSWindowWillCloseNotification,
                                      NSWindowWillExitFullScreenNotification, NSWindowWillEnterFullScreenNotification,
                                      NSWindowWillBeginSheetNotification]) {
        [nc addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *n) {
            if (n.object != win && [n.object isKindOfClass:NSWindow.class]) return;
            key_state_clear(&g_key_state); asc_release();
        }];
    }
    NSEventMask mask = NSEventMaskMouseMoved | NSEventMaskLeftMouseDragged | NSEventMaskRightMouseDragged |
        NSEventMaskOtherMouseDragged | NSEventMaskLeftMouseDown | NSEventMaskLeftMouseUp |
        NSEventMaskRightMouseDown | NSEventMaskRightMouseUp | NSEventMaskOtherMouseDown |
        NSEventMaskOtherMouseUp | NSEventMaskScrollWheel;
    [NSEvent addLocalMonitorForEventsMatchingMask:mask handler:^NSEvent *(NSEvent *e) {
        if (e.window != win || !asc_allowed()) return e;
        BOOL up = e.type == NSEventTypeLeftMouseUp || e.type == NSEventTypeRightMouseUp || e.type == NSEventTypeOtherMouseUp;
        BOOL down = e.type == NSEventTypeLeftMouseDown || e.type == NSEventTypeRightMouseDown || e.type == NSEventTypeOtherMouseDown;
        NSView *view = win.contentView;
        if (!up && !asc_captured && !NSPointInRect([view convertPoint:e.locationInWindow fromView:nil], view.bounds)) return e;
        if (!up && (e.modifierFlags & (NSEventModifierFlagCommand | NSEventModifierFlagOption))) return e;
        if (down || up) {
            NSInteger button = e.buttonNumber;
            if (button < 0 || button > 2) return e;
            unsigned bit = 1u << button;
            if (up) {
                if (!(asc_held & bit)) return e;
                asc_held &= ~bit;
            } else {
                if (!asc_captured) {
                    // A click used to reclaim the pointer after Option must
                    // never double as an attack.
                    BOOL recapture = asc_released;
                    asc_released = 0; asc_capture();
                    if (recapture) return nil;
                }
                if (asc_map.mouse[button] >= 0) asc_desktop();
                asc_held |= bit;
            }
            push(); return nil;
        }
        if (asc_released) return e;
        if (e.type == NSEventTypeScrollWheel) {
            if (e.momentumPhase != NSEventPhaseNone || !e.scrollingDeltaY) return nil;
            double now = CACurrentMediaTime();
            if (now - asc_last_scroll > .25 || asc_scroll * e.scrollingDeltaY < 0) asc_scroll = 0;
            asc_last_scroll = now;
            asc_scroll += e.scrollingDeltaY;
            if (now < asc_wheel_until + .05 || fabs(asc_scroll) < (e.hasPreciseScrollingDeltas ? 12 : 1)) return nil;
            if (asc_map.mouse[asc_scroll > 0 ? 3 : 4] >= 0) asc_desktop();
            asc_held = (asc_held & 7u) | (asc_scroll > 0 ? 8u : 16u);
            asc_wheel_until = now + .065; asc_scroll = 0;
            push(); asc_schedule(); return nil;
        }
        if (!asc_captured && asc_owner == ASC_GAMEPAD && e.type == NSEventTypeMouseMoved &&
            hypot(e.deltaX,e.deltaY) >= 3) asc_capture();
        if (!asc_captured) return e;
        if (!e.deltaX && !e.deltaY) return nil;
        asc_dx += e.deltaX; asc_dy += e.deltaY;
        asc_motion_time = CACurrentMediaTime(); asc_schedule();
        return nil;
    }];
}
