// The Mac mouse as a stick (front_mac.m; pure C so t_mouse_stick.c tests it without AppKit). Off by default: the mouse is the touch screen.
//
// DM_MOUSE_STICK=right|left|off: while the picture holds the pointer (a click in it captures the pointer, Escape gives it back), mouse movement tilts that stick,
// as a controller's camera stick in most 3D games. The capturing click is not passed on.
// DM_MOUSE_SPEED=<0.1..10> scales the tilt (1 by default: full tilt at 1,800 points a second); DM_MOUSE_INVERT_Y=1 makes moving the mouse up tilt the stick down.
// DM_MOUSE_BUTTONS=<left|right|middle>=<button>,...: what the mouse buttons press while the pointer is captured (default left=ZR,right=ZL,middle=RS); the names are
// DM_KEYMAP's 16 buttons (input_map.h), or "none". Malformed entries are logged with [RED] by the caller and left out; valid ones apply.
#pragma once
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include "input_map.h"

enum { MS_OFF, MS_RIGHT, MS_LEFT };
#define MS_HZ 120            // ticks a second: the movement summed over a tick becomes the tilt
#define MS_FULL_POINTS 15.0  // points moved in one tick for full tilt at speed 1
#define MS_DEADZONE 300      // a tilt below this (of DM_STICK_MAX) is rest, so a mouse that stopped settles to 0

typedef struct { int stick, invert_y; float speed; uint64_t btn[3]; } mouse_stick;   // btn: left, right, middle (DM_BTN_*)
typedef struct { int32_t x, y; } ms_tilt;

static inline void mouse_stick_default(mouse_stick *m) {
    m->stick = MS_OFF; m->invert_y = 0; m->speed = 1.f;
    m->btn[0] = DM_BTN_ZR; m->btn[1] = DM_BTN_ZL; m->btn[2] = DM_BTN_RS;
}
// DM_MOUSE_STICK's value: 1 understood (NULL or empty is off), 0 not
static inline int mouse_stick_mode(mouse_stick *m, const char *s) {
    if (!s || !*s || !strcasecmp(s, "off") || !strcmp(s, "0")) { m->stick = MS_OFF; return 1; }
    if (!strcasecmp(s, "right")) { m->stick = MS_RIGHT; return 1; }
    if (!strcasecmp(s, "left")) { m->stick = MS_LEFT; return 1; }
    return 0;
}
static inline int mouse_stick_speed(mouse_stick *m, const char *s) {
    if (!s || !*s) return 1;
    char *end; float v = strtof(s, &end);
    if (*end || !(v >= 0.1f && v <= 10.f)) return 0;
    m->speed = v; return 1;
}
// DM_MOUSE_BUTTONS: returns the number of malformed entries (each left out)
static inline int mouse_stick_buttons(mouse_stick *m, const char *spec) {
    int bad = 0;
    for (const char *s = spec; s && *s;) {
        const char *e = strchr(s, ','); size_t n = e ? (size_t)(e - s) : strlen(s);
        const char *eq = NULL;
        for (size_t k = 0; k < n && !eq; k++) if (s[k] == '=') eq = s + k;
        int i = -1; uint64_t b = 0; int ok = 0;
        if (eq) {
            size_t kn = (size_t)(eq - s), vn = n - kn - 1; const char *v = eq + 1;
            i = kn == 4 && !strncasecmp(s, "left", 4) ? 0 : kn == 5 && !strncasecmp(s, "right", 5) ? 1 : kn == 6 && !strncasecmp(s, "middle", 6) ? 2 : -1;
            if (vn == 4 && !strncasecmp(v, "none", 4)) ok = 1;
            else { int f = im_name(v, vn); if (f >= 0 && f < IM_BUTTONS) { b = 1ull << f; ok = 1; } }
        }
        if (i >= 0 && ok) m->btn[i] = b; else if (n) bad++;
        s += n + (e != NULL);
    }
    return bad;
}
// One tick: the movement (dx, dy in points, y down as AppKit's deltaY) since the last, and the last tilt, give the new tilt. Half the last tilt is kept, so a steady movement
// gives a steady stick and a stop lets it settle in a few ticks
static inline ms_tilt mouse_stick_tick(const mouse_stick *m, double dx, double dy, ms_tilt last) {
    double k = DM_STICK_MAX / MS_FULL_POINTS * m->speed, y = m->invert_y ? dy : -dy;
    double nx = fmax(-DM_STICK_MAX, fmin(DM_STICK_MAX, dx * k)), ny = fmax(-DM_STICK_MAX, fmin(DM_STICK_MAX, y * k));
    ms_tilt t = {(int32_t)(nx * 0.5 + last.x * 0.5), (int32_t)(ny * 0.5 + last.y * 0.5)};
    if (abs(t.x) < MS_DEADZONE) t.x = 0;
    if (abs(t.y) < MS_DEADZONE) t.y = 0;
    return t;
}
// The stronger of two deflections of one axis (the keyboard's and the mouse's)
static inline int32_t ms_more(int32_t a, int32_t b) { return abs(b) > abs(a) ? b : a; }
