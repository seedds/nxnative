// Mouse movement through the controller mapping (input_map.h's mouse directions), one tick at a time: mouselook_mac.h ticks it at 120 Hz in the game, and the settings window's
// controller test the same way. dx, dy are the pointer's movement since the last tick in points (y down), dt the tick's length. A game reads a stick as a rate (a camera
// turning), not a position, so a mouse's speed is the stick's deflection (a trackpad finger instead holds a stick by where it is: km_touch_sticks, at the end): each direction's speed on its target at the output's sensitivity (KM_ML_FULL points a second
// full over at 1), lifted past a typical dead zone (KM_ML_DEAD) so slow movement still turns; a button target is pressed while the movement that way is fast (KM_ML_PRESS).
// The speed is the movement over the last KM_ML_WINDOW seconds: a mouse or a trackpad reports 30 to 125 times a second, so a tick's own movement jumps between none and
// several reports' worth, and a stick following it would shake (measured: ±25% at 60 Hz, back to the middle between reports at 30); over the window it holds steady from
// 40 Hz up (±20% at 30), and reaches 90% of a new speed in about 58 ms with the light smoothing after it. The motion turns are rates (KM_ML_GYRO radians a point at 1) smoothed with gain 1, so the angle turned in all stays the movement's; the
// tilt is held within ±KM_ML_TILT of its rest, the turn is free (its angle kept for a display). Speeds are the movement over the tick's own length, so a late tick (the main
// thread busy) carries the movement of its whole gap at its true speed; the tilt's integration takes at most KM_ML_DT_MAX of it. Pure: tests/t_keymap.c checks it.
#pragma once
#include <math.h>
#include "input_map.h"

// The base rates, at sensitivity 1, the default: tuned on a MacBook trackpad in Ocarina of Time (the camera on the right stick, the bow and the hookshot by motion aiming),
// where 0.5 felt slow and 2.5 too fast for the stick, and 1 about right for both
#define KM_ML_FULL 300.0   // points a second of movement that hold a stick fully over
#define KM_ML_DEAD 0.18    // the least deflection while the pointer moves: past the dead zone most games give their sticks
#define KM_ML_PRESS 300.0  // points a second that press a button bound to the movement's direction
#define KM_ML_GYRO 0.0025  // radians the motion sensor turns per point
#define KM_ML_TILT 1.2     // radians the motion sensor tilts at most from its rest
#define KM_ML_DT_MAX 0.1   // the longest tick the tilt integrates
#define KM_ML_WINDOW 0.05  // seconds of movement a speed is taken over
#define KM_ML_TICKS 16     // the ticks the window keeps (at 120 Hz it needs 6)

// The filters: the last ticks' movement and lengths (a ring, newest at at), the sticks (left, right; x, y), each direction's speed, the turn rates, the tilt and turn
typedef struct { double dx[KM_ML_TICKS], dy[KM_ML_TICKS], dt[KM_ML_TICKS]; int at; double s[2][2], h[KM_MAXIS_N], wp, wy, pitch, yaw; } km_mouse;
// sticks: lx, ly, rx, ry (±PM_MAX, y up; 0 where the mouse drives none); press: the buttons held (DM_BTN_* bits, the shake PM_SHAKE); motion: a direction turns the sensor,
// which then reports tilt (from rest, radians, up positive), tilt_rate and turn_rate (rad/s, a turn right negative) and yaw (radians turned in all)
typedef struct { int32_t sticks[4]; uint64_t press; int motion; double tilt, tilt_rate, turn_rate, yaw; } km_mouse_out;

static inline void km_mouse_step(const keymap *m, km_mouse *st, double dx, double dy, double dt, km_mouse_out *o) {
    memset(o, 0, sizeof *o);
    if (!(dt > 0)) dt = 1.0 / 120;
    st->at = (st->at + 1) % KM_ML_TICKS; st->dx[st->at] = dx; st->dy[st->at] = dy; st->dt[st->at] = dt;
    double wx = 0, wy = 0, wt = 0;   // the movement over the window: the newest ticks until it is covered (a late tick covers it alone)
    for (int i = 0; i < KM_ML_TICKS && wt < KM_ML_WINDOW - 1e-9; i++) { int k = (st->at - i + KM_ML_TICKS) % KM_ML_TICKS; if (!(st->dt[k] > 0)) break; wx += st->dx[k]; wy += st->dy[k]; wt += st->dt[k]; }
    double r = wx / wt, u = -wy / wt;   // points per second, right and up
    double h[KM_MAXIS_N] = {fmax(-r, 0), fmax(u, 0), fmax(r, 0), fmax(-u, 0)};   // each direction's speed: left, up, right, down
    static const double ux[4] = {-1, 0, 1, 0}, uy[4] = {0, 1, 0, -1};   // a target direction's unit vector, left, up, right, down
    double stick[2][2] = {{0}}, turn = 0, tilt = 0;
    for (int d = 0; d < KM_MAXIS_N; d++) {
        int t = m->mouse[d]; if (t == KM_NONE) continue;
        st->h[d] += (h[d] - st->h[d]) * 0.5;
        if (km_is_stick(t)) {   // 0 the left stick, 1 the right
            int sk = t >= KM_RLEFT, dir = (t - KM_LLEFT) % 4; double k = h[d] * m->mouse_speed[km_target_out(t)] / KM_ML_FULL;
            stick[sk][0] += ux[dir] * k; stick[sk][1] += uy[dir] * k;
        } else if (km_is_motion(t)) {
            double k = h[d] * m->mouse_speed[KM_OUT_MOTION] * KM_ML_GYRO; o->motion = 1;
            if (t == KM_TLEFT) turn += k; else if (t == KM_TRIGHT) turn -= k; else if (t == KM_TUP) tilt += k; else tilt -= k;
        } else if (st->h[d] > KM_ML_PRESS) o->press |= km_press_bits(t);
    }
    if (o->motion) {
        double was = st->pitch, idt = fmin(dt, KM_ML_DT_MAX);
        st->wp += (tilt - st->wp) * 0.3; st->wy += (turn - st->wy) * 0.3;
        if (fabs(st->wp) < 1e-4) st->wp = 0;
        if (fabs(st->wy) < 1e-4) st->wy = 0;
        st->pitch = fmax(fmin(st->pitch + st->wp * idt, KM_ML_TILT), -KM_ML_TILT); st->yaw += st->wy * idt;
        o->tilt = st->pitch; o->tilt_rate = (st->pitch - was) / idt; o->turn_rate = st->wy; o->yaw = st->yaw;
    }
    for (int sk = 0; sk < 2; sk++) {
        double *v = st->s[sk]; v[0] += (stick[sk][0] - v[0]) * 0.5; v[1] += (stick[sk][1] - v[1]) * 0.5;
        double mag = hypot(v[0], v[1]);
        if (mag > 0.02) {
            double k = (KM_ML_DEAD + (1 - KM_ML_DEAD) * fmin(mag, 1)) / mag * PM_MAX;
            o->sticks[sk * 2] = (int32_t)lrint(fmax(fmin(v[0] * k, PM_MAX), -PM_MAX)); o->sticks[sk * 2 + 1] = (int32_t)lrint(fmax(fmin(v[1] * k, PM_MAX), -PM_MAX));
        } else v[0] = v[1] = 0;
    }
}

// The trackpad as a stick: a finger's offset from where it landed is the push of the sticks the mouse's directions drive, full at the radius (KM_TP_RADIUS points of the
// trackpad's surface at sensitivity 1, smaller as the sensitivity grows) and beyond it. The centre stays where the finger landed (the iPhone's touch stick drags it along past the
// radius; on a trackpad that made the stick slip toward the pad's edge); a finger put down again is a new centre. A finger resting off the centre holds the push, as a thumb does, and the game's own dead zone and curve apply as they do to a stick: nothing is
// lifted or guessed. Stick targets only: the motion turns and buttons stay with the pointer's movement (km_mouse_step). ox, oy: the offset in points (1/72 inch), y up
#define KM_TP_RADIUS 30.0   // points of the trackpad's surface (about 11 mm) that push a stick fully over, at sensitivity 1: tried in Ocarina of Time for walking, the camera and aiming
static inline double km_touch_radius(const keymap *m) {   // the radius of the first stick the mouse drives; 0: it drives none
    for (int d = 0; d < KM_MAXIS_N; d++) { int t = m->mouse[d]; if (t != KM_NONE && km_is_stick(t)) { double s = m->mouse_speed[km_target_out(t)]; return KM_TP_RADIUS / (s > 0.05 ? s : 0.05); } }
    return 0;
}
// sticks: lx, ly, rx, ry (±PM_MAX, y up); driven[0], driven[1]: whether the left, the right stick is the finger's (the others keep km_mouse_step's)
static inline void km_touch_sticks(const keymap *m, double ox, double oy, int32_t sticks[4], int driven[2]) {
    static const double ux[4] = {-1, 0, 1, 0}, uy[4] = {0, 1, 0, -1};   // a direction's unit vector (a mouse direction's and a target's alike): left, up, right, down
    double v[2][2] = {{0}};
    memset(sticks, 0, 4 * sizeof *sticks); driven[0] = driven[1] = 0;
    for (int d = 0; d < KM_MAXIS_N; d++) {
        int t = m->mouse[d]; if (t == KM_NONE || !km_is_stick(t)) continue;
        double s = m->mouse_speed[km_target_out(t)], r = KM_TP_RADIUS / (s > 0.05 ? s : 0.05);
        double h = fmax(ox * ux[d] + oy * uy[d], 0) / r;   // the finger's push this direction
        int sk = t >= KM_RLEFT, dir = (t - KM_LLEFT) % 4; driven[sk] = 1;
        v[sk][0] += ux[dir] * h; v[sk][1] += uy[dir] * h;
    }
    for (int sk = 0; sk < 2; sk++) {
        double mag = hypot(v[sk][0], v[sk][1]), k = mag > 1 ? PM_MAX / mag : PM_MAX;
        sticks[sk * 2] = (int32_t)lrint(v[sk][0] * k); sticks[sk * 2 + 1] = (int32_t)lrint(v[sk][1] * k);
    }
}
// A trackpad touch that ends is not always a lifted finger: as a key or a mouse button goes down or up, macOS's palm rejection ends the touch (0 to 17 ms after the key) and
// begins a new one for the same finger at the same place (within 2 points), 13 to 115 ms later (measured in Ocarina of Time: every press of A or B re-centred the stick).
// So a touch ending within KM_TP_KEY of a key holds the stick for KM_TP_GRACE, and a touch beginning within KM_TP_SAME points of it in that time is the same finger: its
// centre and push go on. Any other end is the finger lifted: the stick goes back at once. key: seconds from the last key to the end (negative: none before it)
#define KM_TP_KEY 0.04     // seconds after a key that an ended touch is taken for macOS's restart
#define KM_TP_GRACE 0.3    // seconds such a touch holds the stick, waiting for it to begin again
#define KM_TP_SAME 25.0    // points from the ended touch a new one may begin and still be that finger
static inline double km_touch_grace(double key) { return key >= 0 && key <= KM_TP_KEY ? KM_TP_GRACE : 0; }
// held: the stick holds a finger, or did until since seconds ago (its touch ended key seconds after the last key)
static inline int km_touch_same(int held, double since, double key, double dist) { return held && since >= 0 && since <= km_touch_grace(key) && dist <= KM_TP_SAME; }
// The pointer's movement forgotten (the finger lifted from a trackpad stick): no flick of the movement that went with it
static inline void km_mouse_still(km_mouse *st) { memset(st->dx, 0, sizeof st->dx); memset(st->dy, 0, sizeof st->dy); memset(st->dt, 0, sizeof st->dt); memset(st->s, 0, sizeof st->s); memset(st->h, 0, sizeof st->h); }

// Edge spin, as Steam Input's for its trackpads: a trackpad is a small surface, and movement that reaches its edge would stop there (aiming the bow upward with it drawn
// by a held trackpad click, the finger cannot lift for a fresh run). While a finger rests at an edge it reached moving outward, the movement it had goes on that way
// (mouselook_mac.h adds it to the pointer's each tick), at KM_ES_MIN at least, until the finger moves back in or lifts. A mouse has no edge. nx, ny: the finger on the
// trackpad, 0 to 1 (y up)
#define KM_ES_EDGE 0.07    // the edge zone: this fraction of the trackpad's width and height from each side
#define KM_ES_MIN 120.0    // pointer points a second a spin goes at least (a finger that crept to the edge)
#define KM_ES_MAX 1500.0   // and at most
enum { KM_ES_LEFT = 1, KM_ES_RIGHT = 2, KM_ES_TOP = 4, KM_ES_BOTTOM = 8 };
static inline int km_es_edges(double nx, double ny) {
    return (nx < KM_ES_EDGE ? KM_ES_LEFT : 0) | (nx > 1 - KM_ES_EDGE ? KM_ES_RIGHT : 0) | (ny > 1 - KM_ES_EDGE ? KM_ES_TOP : 0) | (ny < KM_ES_EDGE ? KM_ES_BOTTOM : 0);
}
// One axis of the spin (points a second, the pointer's sign): out, the way that axis' edge the finger is at points (0: at neither); v, the pointer's velocity as it came.
// Kept while the finger stays at the edge it spins toward, begun as it reaches one moving outward, stopped as it leaves
static inline double km_es_axis(int out, double v, double spin) {
    if (!out) return 0;
    if (spin * out > 0) return spin;
    return v * out > 0 ? out * fmin(fmax(fabs(v), KM_ES_MIN), KM_ES_MAX) : 0;
}
// The spin (sx, sy: pointer points a second, y down as the pointer's) as the finger is at edges, the pointer having come at vx, vy
static inline void km_es_spin(int edges, double vx, double vy, double *sx, double *sy) {
    *sx = km_es_axis(edges & KM_ES_LEFT ? -1 : edges & KM_ES_RIGHT ? 1 : 0, vx, *sx);
    *sy = km_es_axis(edges & KM_ES_TOP ? -1 : edges & KM_ES_BOTTOM ? 1 : 0, vy, *sy);   // the trackpad's top is the pointer's up, y down
}

// A trackpad's finger as the game (mouselook_mac.h) and the settings window's controller test (ControllerTest.swift) follow it, one finger: each tells km_tp_touch its
// touches (fresh: a touch other than the one followed), km_tp_end the followed one's end, km_tp_key each key or mouse button down or up, and km_tp_tick each tick, which
// adds the edge spin to the pointer's movement; km_tp_sticks then gives the sticks the finger holds. stick, edge: the finger stick (km_touch_sticks) and the edge spin, each on
typedef struct {
    int held, on;                 // a finger is followed (held), its touch current (on) or ended at lost, lost_key seconds after the last key (km_touch_same: it may begin again)
    double cx, cy, x, y;          // its centre and position, points of the trackpad's surface (y up)
    double lost, lost_key, key_at;
    double vx, vy, sx, sy;        // the pointer's velocity smoothed over about 50 ms (what a spin takes on), and the spin (points a second, the pointer's y down)
    int stick, edge;
} km_tp;
static inline void km_tp_init(km_tp *t, int stick, int edge) { memset(t, 0, sizeof *t); t->stick = stick; t->edge = edge; t->key_at = -1; }
static inline void km_tp_key(km_tp *t, double now) { t->key_at = now; }
// A touch at x, y points (nx, ny: 0 to 1 of the trackpad, y up). Returns 1 when it is a new finger (centred where it lands), 0 the one followed going on
static inline int km_tp_touch(km_tp *t, int fresh, double x, double y, double nx, double ny, double now) {
    int fresh_finger = 0;
    if (fresh) {
        fresh_finger = !km_touch_same(t->held && !t->on, now - t->lost, t->lost_key, hypot(x - t->x, y - t->y));
        if (fresh_finger) { t->cx = x; t->cy = y; t->sx = t->sy = 0; }
        t->held = t->on = 1;
    }
    t->x = x; t->y = y;
    if (t->edge) km_es_spin(km_es_edges(nx, ny), t->vx, t->vy, &t->sx, &t->sy);
    return fresh_finger;
}
static inline void km_tp_lift(km_tp *t) { t->held = t->on = 0; t->sx = t->sy = 0; }
// The followed finger's touch ended. Returns 1 when that is the finger lifted (the stick goes back now), 0 when it may begin again (km_touch_grace)
static inline int km_tp_end(km_tp *t, double now) {
    t->on = 0; t->lost = now; t->lost_key = t->key_at >= 0 ? now - t->key_at : -1;
    if (km_touch_grace(t->lost_key) > 0) return 0;
    km_tp_lift(t); return 1;
}
// A tick of dt seconds in which the pointer moved dx, dy (points, y down): the spin's movement added to them. Returns 1 when the finger turned out lifted (it did not begin again)
static inline int km_tp_tick(km_tp *t, double *dx, double *dy, double dt, double now) {
    int lifted = 0;
    if (t->held && !t->on && now - t->lost > km_touch_grace(t->lost_key)) { km_tp_lift(t); lifted = 1; }
    if (dt > 0) { double k = fmin(1, dt / 0.05); t->vx += (*dx / dt - t->vx) * k; t->vy += (*dy / dt - t->vy) * k; }   // the pointer's own movement, before the spin's
    if (t->held && (t->sx || t->sy)) { double sdt = fmin(dt, KM_ML_DT_MAX); *dx += t->sx * sdt; *dy += t->sy * sdt; }
    return lifted;
}
// The sticks the finger holds (km_touch_sticks) put over sticks (lx, ly, rx, ry), where the mouse drives a stick and a finger is followed
static inline void km_tp_sticks(const keymap *m, const km_tp *t, int32_t sticks[4]) {
    if (!t->stick || !t->held) return;
    int32_t ts[4]; int dr[2]; km_touch_sticks(m, t->x - t->cx, t->y - t->cy, ts, dr);
    for (int sk = 0; sk < 2; sk++) if (dr[sk]) { sticks[sk * 2] = ts[sk * 2]; sticks[sk * 2 + 1] = ts[sk * 2 + 1]; }
}

// A tick of mouse look with the mode shift (keymap motion_hold, MOTIONHOLD): while that button is held (held: the buttons the keys and the mouse's buttons hold, km_buttons),
// the movement turns the motion controls only, as Motion controls would (st2 its own filters), and the sticks rest; let go, the mouse drives what it drives again (st).
// *shifted keeps whether it was, so each change starts clean (km_mouse_still: no movement carried across). The game (mouselook_mac.h) and the controller test alike
static inline void km_mouse_tick(const keymap *m, km_mouse *st, km_mouse *st2, int *shifted, uint64_t held, double dx, double dy, double dt, km_mouse_out *o) {
    int sh = m->motion_hold != KM_NONE && !km_mouse_moves(m, KM_OUT_MOTION) && (held & km_press_bits(m->motion_hold)) != 0;
    if (sh != *shifted) { if (sh) memset(st2, 0, sizeof *st2); km_mouse_still(st); *shifted = sh; }
    if (!sh) { km_mouse_step(m, st, dx, dy, dt, o); return; }
    keymap mm = *m; km_mouse_use(&mm, KM_OUT_MOTION);
    km_mouse_step(&mm, st2, dx, dy, dt, o);
    memset(o->sticks, 0, sizeof o->sticks);
}
