// Mouse look and mouse buttons on the Mac, through keyboard_mac.h's event monitor (ml_event, ML_EVENTS). With a mouse direction bound (input_map.h mouse:left …), a left click on
// the game captures the pointer: it is hidden and held in place, and its movement (a mouse's or the trackpad's) goes through keymap_mouse.h's km_mouse_step 120 times a
// second, to the keyboard's sticks (keyboard_mac.h kb_push; km_state mrx / mry, mlx / mly, which km_sticks takes where the keys push less) and buttons. Directions on the motion turns (TURNLEFT …) turn
// player 1's motion sensor as a controller turned in the hands: a turn about the world's vertical and a tilt up and down, its gravity following the tilt. At rest it is held
// as the game's mode expects: in handheld mode (DM_OPMODE=0) the console stands upright facing the player, so turning is about its y axis (a game reads aim from that axis:
// lying flat, OoT's turned barely at all); in console mode a controller lies flat, turning about z. It goes in as the Switch-frame stream the iPhone's own sensor uses
// (dm_motion_set_switch), which the host reads for player 1 while no controller sends motion; it goes stale 0.3 s after the pointer is let go. While captured every mouse
// button is a key of the map (click, rclick, …). Esc, the window losing focus and the Controller Mapping panel let the pointer go. Without capture a mouse button that is
// bound is the game's when it goes down on the picture; the others stay the touch screen's (DmGameView). Included by keyboard_mac.h (the map, the state, kb_push, kb_on_key;
// the panel's kp_click declared) after front_mac.m (the window).
#pragma once
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#include <math.h>
#include "keymap_mouse.h"
#include "dm_input.h"

#define ML_EVENTS (NSEventMaskMouseMoved | NSEventMaskLeftMouseDown | NSEventMaskLeftMouseUp | NSEventMaskRightMouseDown | NSEventMaskRightMouseUp | NSEventMaskOtherMouseDown | \
                   NSEventMaskOtherMouseUp | NSEventMaskLeftMouseDragged | NSEventMaskRightMouseDragged | NSEventMaskOtherMouseDragged)
static void kb_on_key(unsigned short c, int down, int mods);   // keyboard_mac.h
static int g_ml_on;                       // the pointer is captured
static double g_ml_dx, g_ml_dy;           // movement since the last tick, in points (y down)
static km_mouse g_ml;                     // the movement's filters (keymap_mouse.h)
static double g_ml_last, g_ml_rest;       // the last tick's time; motion aiming: the rest's tilt from flat (upright: π/2)
static NSTimer *g_ml_timer;
static unsigned g_ml_taken;               // buttons whose press went to the game without capture: their drags and release are the game's too
static int g_ml_esc;                      // the Esc that let the pointer go: its release is swallowed too

// A tick: the movement through the map (keymap_mouse.h), to player 1's sticks and buttons and, while a direction turns it, the motion sensor
static void ml_tick(void) {
    double now = CACurrentMediaTime(), dt = now - g_ml_last; g_ml_last = now;
    km_mouse_out o; km_mouse_step(&g_km, &g_ml, g_ml_dx, g_ml_dy, dt, &o); g_ml_dx = g_ml_dy = 0;
    int changed = o.press != g_ks.mbtn; g_ks.mbtn = o.press;
    if (km_mouse_moves(&g_km, KM_OUT_MOTION)) {   // the sensor reports while a direction turns it, still while the mouse rests
        // rad/s in the Switch frame (x right, y forward, z out of the face): the tilt about x, the turn about the world's vertical, which tilted is (0, sin, cos)
        double sp = sin(g_ml_rest + o.tilt), cp = cos(g_ml_rest + o.tilt);
        float acc[3] = {0, (float)-sp, (float)-cp}, rot[3] = {(float)o.tilt_rate, (float)(sp * o.turn_rate), (float)(cp * o.turn_rate)};
        dm_motion_set_switch(0, acc, rot);
    }
    if (o.sticks[0] != g_ks.mlx || o.sticks[1] != g_ks.mly || o.sticks[2] != g_ks.mrx || o.sticks[3] != g_ks.mry) {
        g_ks.mlx = o.sticks[0]; g_ks.mly = o.sticks[1]; g_ks.mrx = o.sticks[2]; g_ks.mry = o.sticks[3]; changed = 1;
    }
    if (changed) kb_push();
}

static void ml_release(void) {
    if (!g_ml_on) return;
    g_ml_on = 0; [g_ml_timer invalidate]; g_ml_timer = nil;
    CGAssociateMouseAndMouseCursorPosition(true); [NSCursor unhide];
    for (int b = 0; b < KM_MOUSE_N; b++) kb_on_key((unsigned short)(KM_MOUSE + b), 0, 0);   // a button held while captured goes up
    memset(&g_ml, 0, sizeof g_ml); g_ks.mrx = g_ks.mry = g_ks.mlx = g_ks.mly = 0; g_ks.mbtn = 0; kb_push();
    LOG("front end: mouse look: the pointer is free again");
}

static void ml_capture(void) {
    if (g_ml_on) return;
    static int once;
    if (!once) {
        once = 1; NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
        [nc addObserverForName:NSWindowDidResignKeyNotification object:g_win queue:nil usingBlock:^(NSNotification *n) { (void)n; ml_release(); }];
        [nc addObserverForName:NSApplicationDidResignActiveNotification object:nil queue:nil usingBlock:^(NSNotification *n) { (void)n; ml_release(); }];
    }
    g_ml_on = 1; g_ml_taken = 0;
    g_win.acceptsMouseMovedEvents = YES;
    [NSCursor hide]; CGAssociateMouseAndMouseCursorPosition(false);
    g_ml_dx = g_ml_dy = 0; memset(&g_ml, 0, sizeof g_ml); g_ml_last = CACurrentMediaTime();
    const char *op = getenv("DM_OPMODE"); g_ml_rest = op && !strcmp(op, "0") ? M_PI_2 : 0;   // handheld: upright
    g_ml_timer = [NSTimer timerWithTimeInterval:1.0 / 120 repeats:YES block:^(NSTimer *t) { (void)t; ml_tick(); }];
    [NSRunLoop.mainRunLoop addTimer:g_ml_timer forMode:NSRunLoopCommonModes];
    char dirs[256]; size_t u = 0; dirs[0] = 0;
    for (int d = 0; d < KM_MAXIS_N; d++) if (g_km.mouse[d] != KM_NONE && u < sizeof dirs) {
        char l[64]; int w = snprintf(dirs + u, sizeof dirs - u, "%s%s %s", u ? ", " : "", km_slot_label(KM_MAXIS + d, l, sizeof l), km_targets[g_km.mouse[d]].label); if (w > 0) u += (size_t)w;
    }
    LOG("front end: mouse look: the pointer is captured: %s (Esc lets it go)", dirs);
}

// The event monitor's (front_mac.m): 0 not ours (the monitor goes on), 1 swallow it, 2 let it through untouched
static int ml_event(NSEvent *e) {
    NSEventType t = e.type;
    if (t == NSEventTypeKeyDown || t == NSEventTypeKeyUp) {
        if (e.keyCode != 53) return 0;
        if (t == NSEventTypeKeyDown && g_ml_on) { ml_release(); g_ml_esc = 1; return 1; }
        if (t == NSEventTypeKeyUp && g_ml_esc) { g_ml_esc = 0; return 1; }
        return 0;
    }
    if (t == NSEventTypeFlagsChanged) return 0;
    int moved = t == NSEventTypeMouseMoved || t == NSEventTypeLeftMouseDragged || t == NSEventTypeRightMouseDragged || t == NSEventTypeOtherMouseDragged;
    int down = t == NSEventTypeLeftMouseDown || t == NSEventTypeRightMouseDown || t == NSEventTypeOtherMouseDown;
    int b = t == NSEventTypeMouseMoved ? -1 : (int)e.buttonNumber;
    if (g_ml_on) {
        if (moved) { g_ml_dx += e.deltaX; g_ml_dy += e.deltaY; }
        else if (b >= 0 && b < KM_MOUSE_N) kb_on_key((unsigned short)(KM_MOUSE + b), down, 0);
        return 1;
    }
    unsigned bit = b >= 0 && b < 32 ? 1u << b : 0;
    if (!down) {   // a move, a drag or a release: the game's when it had the press
        if (!(g_ml_taken & bit)) return 2;
        if (!moved) { g_ml_taken &= ~bit; if (b < KM_MOUSE_N) kb_on_key((unsigned short)(KM_MOUSE + b), 0, 0); }
        return 1;
    }
    // the Controller Mapping panel waits for a key: a press of any mouse button in the app's windows (the panel's own too) is that input, as a key is, Shift + a click a chord;
    // a window's frame (title bar, close button, edges) stays AppKit's
    int kc = kp_click(e);
    if (kc == -1) return 2;
    if (kc == 1) {
        if (b < KM_MOUSE_N) { g_ml_taken |= bit; kb_on_key((unsigned short)(KM_MOUSE + b), 1, kb_mods(e.modifierFlags)); } else NSBeep();
        return 1;
    }
    if (e.window != g_win || !g_in.kbd_on) return 2;
    NSView *v = g_win.contentView;
    if (!NSPointInRect([v convertPoint:e.locationInWindow fromView:nil], v.bounds)) return 2;   // the title bar and the window's edges stay AppKit's
    if (b == 0 && km_mouse_on(&g_km)) { ml_capture(); return 1; }
    int mods = kb_mods(e.modifierFlags);   // a bound button, or a bound chord of it (Shift + click): the game's; else the touch screen's
    if (b < KM_MOUSE_N && g_km.key[km_resolve(&g_km, KM_MOUSE + b, km_mods_held(&g_ks, mods))] != KM_NONE) { g_ml_taken |= bit; kb_on_key((unsigned short)(KM_MOUSE + b), 1, mods); return 1; }
    return 2;
}
