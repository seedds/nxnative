// Mac presentation and window policies (front_mac.m): layer opacity (GitHub issue #1821), fullscreen refresh matching, DM_WINDOW_TOP/DM_FULLSCREEN interaction, and DM_SCREEN selection.
// On M4 Pro / M5 Pro Macs, macOS Direct-to-Display scanout of an opaque fullscreen CAMetalLayer on a mirrored HDMI
// display flickers a purple/pink horizontal band across the top of the picture. Setting CAMetalLayer.opaque = NO opts
// the layer out of Direct-to-Display into WindowServer compositing while keeping native fullscreen.
// Auto mode scopes the workaround to native fullscreen on a mirrored display; DM_MAC_COMPOSITED=1 forces non-opaque
// (for non-mirrored setups that hit the same compositor bug or A/B measurement) and =0 forces opaque.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// Scaled HiDPI modes can back a fullscreen view with more pixels than the display has.
// Fit the view uniformly, including when the menu bar or a notch takes part of the screen.
// Unscaled 1x modes keep their backing size so a display whose EDID marks a smaller native mode is not downgraded.
static inline double front_mac_drawable_scale(int fullscreen, int hidpi, double w, double h, double native_w, double native_h) {
    if (!fullscreen || !hidpi || w <= 0 || h <= 0 || native_w <= 0 || native_h <= 0) return 1;
    double sx = native_w / w, sy = native_h / h;
    double scale = sx < sy ? sx : sy;
    return scale < 1 ? scale : 1;
}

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
// at a multiple of the game's rate wherever it has one; unset (or any other value) the same, except that a multiple-of-120 Hz variable-refresh screen (mtl_link_vrr_120_hz)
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

// Floating top-window modes (DM_WINDOW_TOP, front_mac.m):
// - Any nonzero number (1): keeps the Mac game window above other apps' windows (NSFloatingWindowLevel) on its own Space,
//   keeping FullScreenPrimary so startup DM_FULLSCREEN, the green button, and ⌃⌘F still work (toggled live via Window › Keep on Top).
// - "spaces" (scripts/regress.py): also joins every Space (CanJoinAllSpaces | FullScreenAuxiliary) so macOS keeps a
//   background-launched or off-Space window's display link running at full rate. AppKit forbids combining CanJoinAllSpaces
//   with FullScreenPrimary, so this mode suppresses startup DM_FULLSCREEN and cannot enter fullscreen.
enum { FRONT_MAC_TOP_OFF = 0, FRONT_MAC_TOP_FLOAT = 1, FRONT_MAC_TOP_SPACES = 2 };

static inline int front_mac_window_top(const char *env) {
    if (!env || !*env) return FRONT_MAC_TOP_OFF;
    if (!strcmp(env, "spaces")) return FRONT_MAC_TOP_SPACES;
    return atoi(env) != 0 ? FRONT_MAC_TOP_FLOAT : FRONT_MAC_TOP_OFF;
}

static inline int front_mac_want_fullscreen(const char *fs_env, int window_top) {
    return window_top != FRONT_MAC_TOP_SPACES && fs_env && strcmp(fs_env, "0") != 0;
}

// Only an exact 2 opts out of macOS edge reveal. Other legacy nonzero values still start ordinary fullscreen.
static inline int front_mac_immersive(const char *fs_env) {
    return fs_env && !strcmp(fs_env, "2");
}

#if defined(__OBJC__) && TARGET_OS_OSX
#import <AppKit/NSApplication.h>
static inline NSApplicationPresentationOptions front_mac_fullscreen_options(NSApplicationPresentationOptions proposed, int immersive) {
    if (!immersive) return proposed;
    // HideMenuBar requires HideDock. Clear the incompatible auto-hide flags and keep AppKit's other options.
    proposed &= ~(NSApplicationPresentationAutoHideMenuBar | NSApplicationPresentationAutoHideDock | NSApplicationPresentationAutoHideToolbar);
    return proposed | NSApplicationPresentationHideMenuBar | NSApplicationPresentationHideDock;
}
#endif

// Dedicated Metal 4 present queue policy (nvn_mtl.m DM_PRESENT_QUEUE, GitHub issue #2362):
// - macOS default ("auto"): isolate waitForDrawable: onto g_pq4 only for NVN opaque (Direct-to-Display)
//   fullscreen on an external display, avoiding g_pring[3] memory/copy cost in windowed mode, composited
//   fullscreen, built-in Mac displays, and Vulkan/GL (external producers already render off g_q4).
// - iOS default ("0"): off until lower-bandwidth / 8 GB devices are validated.
// - Explicit "0", "1", "ab" (or "auto") override on any platform; external producers (serial >= EXT_SERIAL)
//   always stay on g_q4 because their rendering is already on their own Metal queue.
enum {
    FRONT_MAC_PQ_UNSET = -2,
    FRONT_MAC_PQ_AUTO = -1,
    FRONT_MAC_PQ_OFF = 0,
    FRONT_MAC_PQ_ON = 1,
    FRONT_MAC_PQ_AB = 2,
};

static inline int front_mac_present_queue_mode(const char *env, int is_osx) {
    if (!env || !*env) return is_osx ? FRONT_MAC_PQ_AUTO : FRONT_MAC_PQ_OFF;
    if (!strcmp(env, "auto")) return FRONT_MAC_PQ_AUTO;
    if (!strncmp(env, "ab", 2)) return FRONT_MAC_PQ_AB;
    if (!strcmp(env, "0")) return FRONT_MAC_PQ_OFF;
    if (!strcmp(env, "1") || atoi(env) != 0) return FRONT_MAC_PQ_ON;
    return is_osx ? FRONT_MAC_PQ_AUTO : FRONT_MAC_PQ_OFF;
}

static inline int front_mac_present_queue_want(int mode, int is_osx, int fullscreen, int builtin, int opaque, int ext_producer, int ab_on) {
    if (ext_producer) return 0;
    if (mode == FRONT_MAC_PQ_OFF) return 0;
    if (mode == FRONT_MAC_PQ_ON) return 1;
    if (mode == FRONT_MAC_PQ_AUTO) return is_osx && fullscreen && !builtin && opaque;
    return ab_on != 0;
}

// Startup screen selection (DM_SCREEN, front_mac.m):
// - All-ASCII digits: CGDirectDisplayID (NSScreenNumber, compatible with external front ends such as NX2Apple); no fallback to name matching.
// - "#<digits>": 0-based index into NSScreen.screens; no fallback to name matching.
// - Anything else (non-empty): first screen whose localizedName contains the string (ASCII case-insensitive substring match).
// Returns the matched index in screens[0..count-1], or -1 when unset, malformed, or unmatched.
typedef struct {
    uint32_t display_id;
    const char *name;
} front_mac_screen_info;

// Returns 1 on a valid ASCII uint32_t, -1 on all-ASCII-digits overflow, 0 otherwise.
static inline int front_mac_parse_u32_ascii(const char *s, uint32_t *out) {
    if (!s || !*s) return 0;
    uint64_t v = 0;
    int overflow = 0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p < '0' || *p > '9') return 0;
        if (!overflow) {
            v = v * 10 + (uint64_t)(*p - '0');
            if (v > UINT32_MAX) overflow = 1;
        }
    }
    if (overflow) return -1;
    *out = (uint32_t)v;
    return 1;
}

static inline int front_mac_ascii_contains_ci(const char *hay, const char *needle) {
    if (!hay || !needle || !*needle) return 0;
    size_t nlen = strlen(needle);
    for (const unsigned char *h = (const unsigned char *)hay; *h; h++) {
        size_t j = 0;
        while (j < nlen && h[j]) {
            unsigned char a = h[j], b = (unsigned char)needle[j];
            if (a >= 'A' && a <= 'Z') a = (unsigned char)(a + ('a' - 'A'));
            if (b >= 'A' && b <= 'Z') b = (unsigned char)(b + ('a' - 'A'));
            if (a != b) break;
            j++;
        }
        if (j == nlen) return 1;
    }
    return 0;
}

static inline int front_mac_pick_screen(const char *env, const front_mac_screen_info *screens, int count) {
    if (!env || !*env || !screens || count <= 0) return -1;
    uint32_t val = 0;
    int num = front_mac_parse_u32_ascii(env, &val);
    if (num != 0) {
        if (num < 0 || val == 0) return -1;   // overflow or kCGNullDirectDisplay
        for (int i = 0; i < count; i++)
            if (screens[i].display_id == val) return i;
        return -1;
    }
    if (env[0] == '#') {
        int idx_num = front_mac_parse_u32_ascii(env + 1, &val);
        if (idx_num != 0) return idx_num > 0 && val < (uint32_t)count ? (int)val : -1;
    }
    for (int i = 0; i < count; i++)
        if (front_mac_ascii_contains_ci(screens[i].name, env)) return i;
    return -1;
}
