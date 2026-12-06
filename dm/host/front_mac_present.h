// Mac presentation and window policies (front_mac.m): the layer's opacity (GitHub issue #1821), the screen's mode in fullscreen, DM_WINDOW_TOP/DM_FULLSCREEN interaction,
// the Display mode, the picture shape "auto" resolves to, the picture's rectangle in the view and the window's size for its shape (below).
// On M4 Pro / M5 Pro Macs, macOS Direct-to-Display scanout of an opaque fullscreen CAMetalLayer on a mirrored HDMI
// display flickers a purple/pink horizontal band across the top of the picture. Setting CAMetalLayer.opaque = NO opts
// the layer out of Direct-to-Display into WindowServer compositing while keeping native fullscreen.
// Auto mode scopes the workaround to native fullscreen on a mirrored display; DM_MAC_COMPOSITED=1 forces non-opaque
// (for non-mirrored setups that hit the same compositor bug or A/B measurement) and =0 forces opaque.
#pragma once
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    FRONT_MAC_COMP_AUTO = 0,
    FRONT_MAC_COMP_OFF = -1,
    FRONT_MAC_COMP_ON = 1,
};

static inline int front_mac_composited_mode(const char *env) {
    if (!env || !*env || !strcmp(env, "auto")) return FRONT_MAC_COMP_AUTO;
    if (!strcmp(env, "0")) return FRONT_MAC_COMP_OFF;
    if (!strcmp(env, "1") || atoi(env) != 0) return FRONT_MAC_COMP_ON;
    return FRONT_MAC_COMP_AUTO;
}

static inline int front_mac_layer_opaque(int mode, int fullscreen, int mirrored) {
    if (mode == FRONT_MAC_COMP_ON) return 0;
    if (mode == FRONT_MAC_COMP_OFF) return 1;
    return !(fullscreen && mirrored);
}

static inline const char *front_mac_layer_opaque_why(int mode, int fullscreen, int mirrored) {
    if (mode == FRONT_MAC_COMP_ON) return "DM_MAC_COMPOSITED=1";
    if (mode == FRONT_MAC_COMP_OFF) return "DM_MAC_COMPOSITED=0";
    if (!fullscreen) return "window";
    return mirrored ? "fullscreen on a mirrored display" : "fullscreen on an unmirrored display";
}

// The screen's mode in fullscreen (front_mac.m screen_match_once, DM_SCREEN_MATCH): 0 keeps every screen's mode; 1 switches a variable-refresh screen to a fixed-rate mode
// at a multiple of the game's rate wherever it has one; unset (or any other value) the same, except that a variable-refresh screen the 120 Hz display link paces in fullscreen
// keeps its mode when switching would drop it below 120 Hz (e.g. 120 Hz ProMotion -> fixed 60 Hz; a 240 Hz VRR screen with a fixed 120 Hz mode still switches to fixed 120 Hz).
// Keeping the variable mode avoids both the fixed-60 Hz link's extra refresh of latency and mid-gameplay mode switches across 60/30 fps changes (docs/reference/frame-rate.md)
enum {
    FRONT_MAC_MATCH_OFF = 0,
    FRONT_MAC_MATCH_FIXED = 1,
    FRONT_MAC_MATCH_AUTO = 2,
};

static inline int front_mac_screen_match_mode(const char *env) {
    if (env && !strcmp(env, "0")) return FRONT_MAC_MATCH_OFF;
    if (env && !strcmp(env, "1")) return FRONT_MAC_MATCH_FIXED;
    return FRONT_MAC_MATCH_AUTO;
}

// Whether fullscreen keeps the screen's current variable-refresh mode instead of switching to a fixed-rate candidate pick_hz:
// vrr: current mode is variable-refresh; want: link rate requested by link_sync (30, 60, or 120); pick_hz: highest fixed-rate candidate in Hz (0 = none);
// link: the display link automatically runs its 120 Hz VRR path at this screen's rate (nvn_mtl.m mtl_link_vrr_120_hz)
static inline int front_mac_keep_vrr(int mode, int vrr, int want, int pick_hz, int link) {
    return mode == FRONT_MAC_MATCH_AUTO && vrr && want > 0 && want <= 60 && pick_hz < 120 && link;
}

// Floating top-window mode (DM_WINDOW_TOP=1, front_mac.m): keeps a background-launched Mac game window above other apps'
// windows and on every Space (CanJoinAllSpaces | FullScreenAuxiliary) so macOS keeps its display link running at full rate.
// AppKit forbids combining CanJoinAllSpaces with FullScreenPrimary, so DM_WINDOW_TOP suppresses startup DM_FULLSCREEN.
static inline int front_mac_window_top(const char *env) {
    return env && atoi(env) != 0;
}

static inline int front_mac_want_fullscreen(const char *fs_env, int window_top) {
    return !window_top && fs_env && strcmp(fs_env, "0") != 0;
}

// The Display mode (DM_FULLSCREEN, front_mac.m): unset, empty or 0 a window; 2 the whole screen, a borderless window at the screen's frame, which takes the strip beside a
// MacBook's camera housing too; any other value the native fullscreen Space, which macOS keeps below the housing (1 and the older "any value but 0" alike)
enum {
    FRONT_MAC_FS_WINDOW = 0,
    FRONT_MAC_FS_SPACE = 1,
    FRONT_MAC_FS_WHOLE = 2,
};

static inline int front_mac_fullscreen_mode(const char *env) {
    if (!env || !*env || !strcmp(env, "0")) return FRONT_MAC_FS_WINDOW;
    if (!strcmp(env, "2")) return FRONT_MAC_FS_WHOLE;
    return FRONT_MAC_FS_SPACE;
}

// The Display mode the window starts in (front_mac.m front_run, front_env_resolve): fs_env's (front_mac_fullscreen_mode), or a window when window_top is set, as
// DM_WINDOW_TOP suppresses startup fullscreen of either kind (front_mac_want_fullscreen)
static inline int front_mac_start_mode(const char *fs_env, int window_top) {
    return window_top ? FRONT_MAC_FS_WINDOW : front_mac_fullscreen_mode(fs_env);
}

// Picture shape "auto" (Match screen) on the Mac (front_mac.m front_env_resolve): the width / height of the area the Display mode covers on a screen of fw x fh points whose
// camera housing takes inset_top of its top (NSScreen.safeAreaInsets; 0 without one). The whole screen covers the frame, the Space the frame below the housing, a window
// keeps 16:9 (it has no fixed shape). Written to out as DM_SCREEN_ASPECT takes it: "%.3f" when loader.c accepts the written value (strtof, 1.3f to under 1.77f), else
// "0" (16:9). The written value is checked, not the ratio: rounding takes 1.7695 up to "1.770", which loader.c refuses, and 1.2995 up to "1.300", which it takes.
// Returns the ratio, 0 for a window
static inline double front_mac_auto_shape(double fw, double fh, double inset_top, int mode, char *out, size_t n) {
    double h = mode == FRONT_MAC_FS_SPACE ? fh - inset_top : fh, r = mode != FRONT_MAC_FS_WINDOW && fw > 0 && h > 0 ? fw / h : 0;
    snprintf(out, n, "%.3f", r);
    float a = strtof(out, NULL);
    if (!(a >= 1.3f && a < 1.77f)) snprintf(out, n, "0");
    return r;
}

// The rectangle of a vw x vh view the picture of width / height aspect is shown in (r: x, y, width, height, origin at the view's bottom left), as nvn_mtl.m present_viewport
// draws it: centred with bars, or the whole view when the ratios differ by under 1 %. A 1920x1248 picture on a 16-inch MacBook Pro's 1728x1117 screen differs by 0.55 %
static inline void front_mac_picture_rect(double vw, double vh, double aspect, double r[4]) {
    double w = vw, h = vh, a = vh > 0 ? vw / vh : 0;
    if (aspect > 0 && a > 0 && fabs(a / aspect - 1) >= 0.01) {
        if (a > aspect) w = vh * aspect;   // bars at the sides
        else h = vw / aspect;              // bars above and below
    }
    r[0] = (vw - w) / 2; r[1] = (vh - h) / 2; r[2] = w; r[3] = h;
}

// The window's content size in points (front_mac.m front_run) for the picture of pw x ph pixels the host renders (loader.c dm_fps_state_apply; 0 x 0 or a size that is not
// positive: 16:9): w0 wide with the picture's height rounded to the nearest point, so the window shows it without bars. A picture of another shape than 16:9 that does not fit
// the content area of the screen's visible frame (vw x vh points; 0 or less: no limit) is shrunk to it: the limiting side takes the frame's size rounded down, the other its
// share of it rounded down, so the content is under a point off the picture's shape on that side (under 1 % for a side of 100 points or more, where the present fills the
// view). 16:9 is w0 x w0 * 9 / 16 on any screen, left to AppKit's placement. Each side is at least 1 point
static inline void front_mac_window_size(double w0, double pw, double ph, double vw, double vh, double out[2]) {
    double w = fmax(1, w0), h = w * 9 / 16;
    if (pw > 0 && ph > 0 && pw * 9 != ph * 16) {
        h = fmax(1, round(w * ph / pw));
        if (vw > 0 && vh > 0 && (w > vw || h > vh)) {
            if (vw / w < vh / h) { w = fmax(1, floor(vw)); h = floor(w * ph / pw); }
            else { h = fmax(1, floor(vh)); w = floor(h * pw / ph); }
        }
    }
    out[0] = fmax(1, w); out[1] = fmax(1, h);
}
