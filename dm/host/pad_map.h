// The controller mapping's targets (what an input presses on a Switch controller: the buttons, the sticks' directions, the shake and the motion sensor's turns) and the
// controller remap: what each input of a player's controller presses, applied by hle_hid.c (dm_pad_map_set) after the front end's default mapping (face buttons by position,
// a Nintendo pad by its labels: pad_apple.h). A controller's input is named for what the default mapping makes of it: pad source s is NpadButton bit s (0..15: B is the bottom
// face button on any pad) for s < PM_BUTTONS, then the sticks' directions (each stick left, up, right, down), then the Switch 2 GL and GR back buttons (DM_BTN_GL / DM_BTN_GR,
// which no game sees: unassigned by default, a target only through the remap). The remap's table to[source] is a target (KM_*) or KM_NONE.
// A source bound to a button presses it; a stick direction bound to a stick direction deflects it as far (one stick may take the other's, or turn round); a button bound to a
// stick direction deflects it fully; a stick direction bound to a button presses it past half (PM_HALF). Opposite directions of one stick subtract, each the most deflected of
// its sources. The motion turns (KM_TLEFT..) take mouse movement only, so no table holds them. The Joy-Con rail buttons (bits 24..27) and the shake (DM_BTN_SHAKE) pass
// through. Pure: input_map.h includes it, tests/t_keymap.c checks it.
#pragma once
#include <stdint.h>

enum {   // targets: 0..15 are the NpadButton bits (dm_input.h DM_BTN_*), then the shake, the sticks' directions (each stick left, up, right, down), the motion sensor's turns and SL / SR
    KM_A, KM_B, KM_X, KM_Y, KM_LS, KM_RS, KM_L, KM_R, KM_ZL, KM_ZR, KM_PLUS, KM_MINUS, KM_DLEFT, KM_DUP, KM_DRIGHT, KM_DDOWN,
    KM_SHAKE, KM_LLEFT, KM_LUP, KM_LRIGHT, KM_LDOWN, KM_RLEFT, KM_RUP, KM_RRIGHT, KM_RDOWN,
    KM_TLEFT, KM_TUP, KM_TRIGHT, KM_TDOWN,   // the motion controls: turned left or right (about the world's vertical), tilted up or down
    KM_SL, KM_SR,   // the rail buttons of the single Joy-Con the game is shown (DM_BTN_RSL / DM_BTN_RSR: hle_hid.c gives them to the side the game holds)
    KM_N
};
#define KM_NONE 0xff
#define PM_BUTTONS 16                 // pad sources 0..15: the buttons, which are their own targets' bits
#define PM_STICKS 8                   // then the sticks' directions, in KM_LLEFT..KM_RDOWN's order
#define PM_GL (PM_BUTTONS + PM_STICKS)   // then GL and GR
#define PM_GR (PM_GL + 1)
#define PM_N (PM_GR + 1)
#define PM_BACK ((1ull << 61) | (1ull << 62))   // dm_input.h DM_BTN_GL, DM_BTN_GR: never the game's
#define PM_MAX 32767                  // a stick fully over
#define PM_HALF 0x4000                // a stick direction past half: a button it is bound to is pressed (as hle_hid.c reads a stick as a button)
#define PM_SHAKE (1ull << 63)         // dm_input.h DM_BTN_SHAKE

static inline int km_is_button(int t) { return t >= 0 && t < PM_BUTTONS; }
static inline int km_is_stick(int t) { return t >= KM_LLEFT && t <= KM_RDOWN; }
static inline int km_is_motion(int t) { return t >= KM_TLEFT && t <= KM_TDOWN; }
// What a pressed target sets in a controller's state: a button's NpadButton bit, SL / SR's DM_BTN_RSL / DM_BTN_RSR (bits 26 / 27), the shake's PM_SHAKE; 0 for a stick or a motion turn
static inline uint64_t km_press_bits(int t) { return km_is_button(t) ? 1ull << t : t == KM_SL ? 1ull << 26 : t == KM_SR ? 1ull << 27 : t == KM_SHAKE ? PM_SHAKE : 0; }
static inline int km_pad_default(int s) { return s < PM_BUTTONS ? s : s < PM_GL ? KM_LLEFT + s - PM_BUTTONS : KM_NONE; }   // a controller input's default target: itself (GL, GR: none)
static inline void pm_identity(uint8_t to[PM_N]) { for (int s = 0; s < PM_N; s++) to[s] = (uint8_t)km_pad_default(s); }
static inline int pm_is_identity(const uint8_t to[PM_N]) { for (int s = 0; s < PM_N; s++) if (to[s] != km_pad_default(s)) return 0; return 1; }
// The sticks (lx, ly, rx, ry; y up) as their eight directions' deflections (0..PM_MAX), in pad source order
static inline void pm_directions(const int32_t ax[4], int32_t dir[PM_STICKS]) {
    for (int k = 0; k < 2; k++) {
        int32_t x = ax[k * 2], y = ax[k * 2 + 1];
        dir[k * 4 + 0] = x < 0 ? -x : 0; dir[k * 4 + 1] = y > 0 ? y : 0; dir[k * 4 + 2] = x > 0 ? x : 0; dir[k * 4 + 3] = y < 0 ? -y : 0;
    }
}
// A controller's state through the remap: buttons (DM_BTN_* bits) and sticks (lx, ly, rx, ry), in place
static inline void pm_apply(const uint8_t to[PM_N], uint64_t *buttons, int32_t ax[4]) {
    if (pm_is_identity(to)) { *buttons &= ~PM_BACK; return; }
    int32_t in[PM_STICKS], dir[PM_STICKS] = {0}; pm_directions(ax, in);
    uint64_t b = *buttons, out = b & ~(((1ull << PM_BUTTONS) - 1) | PM_BACK);   // the rail buttons and the shake pass
    for (int s = 0; s < PM_N; s++) {
        int t = to[s]; int32_t v = s < PM_BUTTONS ? (b >> s & 1 ? PM_MAX : 0) : s < PM_GL ? in[s - PM_BUTTONS] : (b >> (61 + s - PM_GL) & 1 ? PM_MAX : 0);
        if (!v || t == KM_NONE) continue;
        int pressed = s < PM_BUTTONS || s >= PM_GL || v > PM_HALF;
        if (km_press_bits(t)) { if (pressed) out |= km_press_bits(t); }
        else if (km_is_stick(t)) { int d = t - KM_LLEFT; if (v > dir[d]) dir[d] = v > PM_MAX ? PM_MAX : v; }
    }
    *buttons = out;
    ax[0] = dir[2] - dir[0]; ax[1] = dir[1] - dir[3]; ax[2] = dir[6] - dir[4]; ax[3] = dir[5] - dir[7];
}
// The pad sources held in a controller's state (bit s: source s; a stick direction past half), for a front end's press-to-bind
static inline uint32_t pm_sources(uint64_t buttons, const int32_t ax[4]) {
    int32_t dir[PM_STICKS]; pm_directions(ax, dir);
    uint32_t s = (uint32_t)(buttons & ((1u << PM_BUTTONS) - 1));
    for (int d = 0; d < PM_STICKS; d++) if (dir[d] > PM_HALF) s |= 1u << (PM_BUTTONS + d);
    if (buttons & (1ull << 61)) s |= 1u << PM_GL;
    if (buttons & (1ull << 62)) s |= 1u << PM_GR;
    return s;
}
