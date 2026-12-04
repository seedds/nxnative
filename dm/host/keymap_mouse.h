// Mouse movement through the controller mapping (input_map.h's mouse directions), one tick at a time: mouselook_mac.h ticks it at 120 Hz in the game, and the settings window's
// controller test the same way. dx, dy are the pointer's movement since the last tick in points (y down), dt the tick's length. A game reads a stick as a rate (a camera
// turning), not a position, so the movement's speed is the stick's deflection: each direction's speed on its target at the output's sensitivity (KM_ML_FULL points a second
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
