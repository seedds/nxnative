// Ascension desktop controls. The launcher sends an index into im_names for
// each Mac virtual key, then primary, secondary, middle, wheel up/down.
#pragma once
#include "input_map.h"
#include <math.h>
#include <stdlib.h>
enum { ASC_PRIMARY=128, ASC_SECONDARY, ASC_MIDDLE, ASC_NEXT, ASC_PREV, ASC_COUNT };
typedef struct {
    key_map keys;
    int mouse[5], sensitivity, flip_x, flip_y;
} asc_layout;

static inline int asc_layout_read(asc_layout *out, const char *s) {
    if (!s || !*s) return 0;
    asc_layout m = {0};
    for (int i = -3; i < ASC_COUNT; i++) {
        char *end;
        long v = strtol(s, &end, 10);
        if (end == s || *end != (i == ASC_COUNT-1 ? 0 : ',')) return 0;
        if (i == -3) {
            if (v < 10 || v > 400) return 0;
            m.sensitivity = (int)v;
        } else if (i < 0) {
            if (v != 0 && v != 1) return 0;
            if (i == -2) m.flip_x = (int)v; else m.flip_y = (int)v;
        } else {
            if (v < -1 || v >= IM_N) return 0;
            if (i < IM_KEYS) m.keys.fn[i] = (int8_t)v;
            else m.mouse[i-IM_KEYS] = (int)v;
        }
        if (*end) s = end+1;
    }
    *out = m;
    return 1;
}

typedef struct { uint64_t buttons; unsigned sticks; } asc_pad_watch;
// Only new presses or movement crossing the outer threshold take the pointer
// back. The inner threshold re-arms the stick after it returns to rest.
static inline int asc_pad_intent(asc_pad_watch *pad, uint64_t b, int lx, int ly, int rx, int ry) {
    int press = (b & ~pad->buttons) != 0;
    pad->buttons = b;
    // A held left stick shouldn't hide a new push on the right stick. Use a
    // circular threshold so diagonal movement is as reliable as axial movement.
    int axes[] = {lx,ly,rx,ry};
    for (int i=0; i<2; i++) {
        unsigned bit = 1u << i;
        double x = axes[2*i], y = axes[2*i+1];
        double radius2 = x*x + y*y;
        if (radius2 < (double)DM_STICK_MAX*DM_STICK_MAX/36.) pad->sticks &= ~bit;
        if (!(pad->sticks & bit) && radius2 > (double)DM_STICK_MAX*DM_STICK_MAX/9.) {
            pad->sticks |= bit;
            press = 1;
        }
    }
    return press;
}
typedef enum { ASC_UNCLAIMED, ASC_DESKTOP, ASC_GAMEPAD } asc_source;
// While desktop owns Player 1, ignore reports for already-held controller
// input. A fresh press or stick deflection immediately restores the gamepad.
static inline int asc_route_pad(asc_source *source, int intent) {
    if (intent) *source = ASC_GAMEPAD;
    return *source != ASC_DESKTOP;
}
static inline int asc_shift_camera(const key_map *keys, int shift) {
    return shift && key_map_fn(keys, 56) < 0 && key_map_fn(keys, 60) < 0;
}
static inline int asc_camera_axis(double delta, int gain, int invert) {
    if (!isfinite(delta) || !delta) return 0;
    double scale = fmin(1., .16 + fabs(delta) * gain / 1600.);
    return ((delta < 0) != !!invert ? -1 : 1) * (int)(scale * DM_STICK_MAX);
}
// A stationary pointer reports movement again only when it moves. Stop
// quickly but keep a brief swipe visible to the 30 Hz game input reader.
static inline double asc_motion_weight(double age) {
    if (!(age >= 0) || age >= .050) return 0;
    return age <= .030 ? 1. : (.050 - age) / .020;
}
static inline uint32_t asc_mouse_mask(const asc_layout *m, unsigned held) {
    uint32_t mask = 0;
    for (int i=0; i<5; i++)
        if ((held & (1u << i)) && m->mouse[i] >= 0) mask |= 1u << m->mouse[i];
    return mask;
}
