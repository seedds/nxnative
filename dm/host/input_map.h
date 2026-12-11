// Front end keyboard (Mac front_mac.m) and controller button maps (Mac front_mac.m, iOS DmGamepad.m; pure C so t_input_map.c tests it without AppKit/UIKit or controllers,
// and dm/mac/launcher.c validates saved choices with the same parser).
//
// DM_KEYMAP=<name>=<key code>,... moves a function to another macOS virtual key code (NSEvent.keyCode, decimal 0..127), or "none" to leave it unbound.
// Names match DM_KEYS (hle_hid.c): A..Down (16 buttons), LUp..LRight, RUp..RRight, SL, SR, Shake.
// Modifier-only keycodes (54..63: Command, Shift, CapsLock, Option, Control, Function) are rejected because AppKit reports them via flagsChanged, not keyDown/keyUp.
// A chord is shift+, ctrl+ or opt+ (control+, option+, alt+ read too) before a key code (RUp=shift+126, X=ctrl+38): an input of its own, so with that modifier held the
// key presses the chord's function when one is bound (Shift's chord, then Control's, then Option's), else its own. A chord the system takes first (⌃← and ⌃→ switch
// Spaces) never reaches the game.
// One key or chord holds one function: the function leaves its old key or chord, and the target's previous function is left unbound (so "A=40,B=38" swaps A and B).
// Shift+arrow keys drive the right stick only while an arrow key retains its default D-pad assignment; explicit remaps (a Shift+arrow chord too) take precedence.
// key_state tracks each pressed physical key's bound function until key-up, so key repeats, mid-hold Shift changes, or two keys driving the same function never collide or stick.
//
// DM_PAD_MAP=<name>=<name>,... remaps the 16 standard controller buttons and assigns Switch 2 GL / GR back buttons (Pro Controller 2, Joy-Con 2 charging grip) after default mapping
// (pad_apple.h / pad_hid.h / pad_gip_mac.h / Switch 2 / Joy-Con merged paths, plus GL / GR on Switch 2 separate Joy-Con device states).
// "none" drops a button; unnamed standard buttons keep their default; GL and GR are source-only and stay unassigned until named; other high bits (rail buttons, DM_BTN_SHAKE) pass through unchanged.
//
// In the host, malformed entries are logged with [RED] and skipped while valid entries still apply.
// input_map_valid() runs the same parser silently so the Mac launcher only applies saved choices the host accepts whole.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>
#include "dm_input.h"

enum {
    IM_BUTTONS = 16,
    IM_LUP = 16, IM_LDOWN, IM_LLEFT, IM_LRIGHT,
    IM_RUP, IM_RDOWN, IM_RLEFT, IM_RRIGHT,
    IM_SL, IM_SR, IM_SHAKE,
    IM_N
};
enum { IM_PAD_GL = IM_BUTTONS, IM_PAD_GR, IM_PAD_N };   // source-only controller back buttons (DM_BTN_GL / DM_BTN_GR), unassigned (-1) by default
#define IM_KEYS 128   // macOS virtual key codes are 0..127
enum { IM_SHIFT, IM_CTRL, IM_OPT, IM_MODS };                         // a chord's modifier
enum { IM_MOD_SHIFT = 1, IM_MOD_CTRL = 2, IM_MOD_OPT = 4 };          // the modifiers held as a key goes down (key_state_event), 1 << IM_SHIFT ...

typedef struct { int8_t fn[IM_KEYS], chord[IM_MODS][IM_KEYS]; } key_map;   // function held by each virtual key code, and by each chord of a modifier and it, -1 = none
typedef struct { uint8_t fn[IM_KEYS]; uint32_t held; } key_state;   // per-key pressed function + 1 (0 = released), and ORed held function bitmask
typedef struct { int8_t to[IM_PAD_N]; } pad_map;        // destination button bit (0..15) for each default button (0..15) and GL / GR (16..17), -1 = none

static const char *const im_names[IM_N] = {
    "A", "B", "X", "Y", "LS", "RS", "L", "R", "ZL", "ZR", "Plus", "Minus", "Left", "Up", "Right", "Down",
    "LUp", "LDown", "LLeft", "LRight", "RUp", "RDown", "RLeft", "RRight", "SL", "SR", "Shake",
};

static inline int im_name(const char *s, size_t n) {
    for (int f = 0; f < IM_N; f++) if (strlen(im_names[f]) == n && !strncasecmp(s, im_names[f], n)) return f;
    return -1;
}

static inline int im_pad_source(const char *s, size_t n) {
    int f = im_name(s, n);
    if (f >= 0 && f < IM_BUTTONS) return f;
    if (n == 2 && !strncasecmp(s, "GL", 2)) return IM_PAD_GL;
    if (n == 2 && !strncasecmp(s, "GR", 2)) return IM_PAD_GR;
    return -1;
}

// macOS virtual key codes 54..63 are modifier-only keys (RightCommand, Command, Shift, CapsLock, Option, Control, RightShift, RightOption, RightControl, Function).
static inline int key_code_modifier(unsigned code) { return code >= 54u && code <= 63u; }

static inline void key_map_default(key_map *m) {
    memset(m->fn, -1, sizeof m->fn); memset(m->chord, -1, sizeof m->chord);
    static const struct { uint8_t code; int8_t fn; } d[] = {
        {38, 0}, {40, 1}, {32, 2}, {34, 3},                           // J K U I -> A B X Y
        {3, 4}, {5, 5},                                               // F G -> LS RS
        {12, 6}, {14, 7}, {6, 8}, {8, 9},                             // Q E Z C -> L R ZL ZR
        {36, 10}, {48, 11},                                           // Return Tab -> Plus Minus
        {123, 12}, {126, 13}, {124, 14}, {125, 15},                   // Left Up Right Down
        {13, IM_LUP}, {1, IM_LDOWN}, {0, IM_LLEFT}, {2, IM_LRIGHT},   // W S A D -> left stick
        {33, IM_SL}, {30, IM_SR},                                     // [ ] -> SL SR on a single Joy-Con
        {49, IM_SHAKE},                                               // Space -> shake
    };
    for (size_t i = 0; i < sizeof d / sizeof *d; i++) m->fn[d[i].code] = d[i].fn;
}

static inline void pad_map_default(pad_map *m) {
    for (int b = 0; b < IM_BUTTONS; b++) m->to[b] = (int8_t)b;
    m->to[IM_PAD_GL] = m->to[IM_PAD_GR] = -1;
}

// Walks "<name>=<value>,...", calling one(ctx, fn, value, len) for each entry; returns the count of malformed entries.
static inline int im_parse(const char *spec, int (*lookup)(const char *, size_t), int (*one)(void *, int, const char *, size_t), void *ctx, int log) {
    int bad = 0;
    for (const char *p = spec; p && *p; ) {
        const char *end = strchr(p, ',');
        size_t n = end ? (size_t)(end - p) : strlen(p);
        const char *eq = (const char *)memchr(p, '=', n);
        int f = eq ? lookup(p, (size_t)(eq - p)) : -1;
        if (f < 0 || !one(ctx, f, eq + 1, n - (size_t)(eq + 1 - p))) {
            if (log) fprintf(stderr, "[dm] [RED] input map: '%.*s' is not <name>=<value>, left out\n", (int)n, p);
            bad++;
        }
        p = end ? end + 1 : NULL;
    }
    return bad;
}

static inline void im_key_clear(key_map *m, int f) {   // f leaves every key and chord
    for (int c = 0; c < IM_KEYS; c++) {
        if (m->fn[c] == f) m->fn[c] = -1;
        for (int i = 0; i < IM_MODS; i++) if (m->chord[i][c] == f) m->chord[i][c] = -1;
    }
}

// A chord's modifier before its key code ("shift+", "ctrl+", "opt+", any case; "control+", "option+", "alt+" too): IM_SHIFT ..., with v and n moved past it; -1 for none
static inline int im_chord_mod(const char **v, size_t *n) {
    static const struct { const char *name; int mod; } mods[] = {{"shift", IM_SHIFT}, {"ctrl", IM_CTRL}, {"control", IM_CTRL}, {"opt", IM_OPT}, {"option", IM_OPT}, {"alt", IM_OPT}};
    for (size_t i = 0; i < sizeof mods / sizeof *mods; i++) {
        size_t l = strlen(mods[i].name);
        if (*n > l && (*v)[l] == '+' && !strncasecmp(*v, mods[i].name, l)) { *v += l + 1; *n -= l + 1; return mods[i].mod; }
    }
    return -1;
}

static inline int im_key_one(void *ctx, int f, const char *v, size_t n) {
    key_map *m = (key_map *)ctx;
    if (n == 4 && !strncasecmp(v, "none", 4)) { im_key_clear(m, f); return 1; }
    int mod = im_chord_mod(&v, &n);
    if (!n || n > 3) return 0;
    unsigned code = 0;
    for (size_t i = 0; i < n; i++) {
        if (v[i] < '0' || v[i] > '9') return 0;
        code = code * 10u + (unsigned)(v[i] - '0');
    }
    if (code >= IM_KEYS || key_code_modifier(code)) return 0;
    im_key_clear(m, f);
    if (mod < 0) m->fn[code] = (int8_t)f; else m->chord[mod][code] = (int8_t)f;
    return 1;
}

static inline int im_pad_one(void *ctx, int f, const char *v, size_t n) {
    pad_map *m = (pad_map *)ctx;
    if (n == 4 && !strncasecmp(v, "none", 4)) { m->to[f] = -1; return 1; }
    int t = im_name(v, n);
    if (t < 0 || t >= IM_BUTTONS) return 0;
    m->to[f] = (int8_t)t;
    return 1;
}

static inline int key_map_parse(key_map *m, const char *spec) { return im_parse(spec, im_name, im_key_one, m, 1); }
static inline int pad_map_parse(pad_map *m, const char *spec) { return im_parse(spec, im_pad_source, im_pad_one, m, 1); }

// 1 when spec is a non-empty DM_KEYMAP (pad = 0) or DM_PAD_MAP (pad = 1) value that the host accepts whole; pure and silent.
static inline int input_map_valid(const char *spec, int pad) {
    if (!spec || !*spec) return 0;
    if (pad) { pad_map m; pad_map_default(&m); return !im_parse(spec, im_pad_source, im_pad_one, &m, 0); }
    key_map k; key_map_default(&k); return !im_parse(spec, im_name, im_key_one, &k, 0);
}

static inline int key_map_fn(const key_map *m, unsigned code) { return code < IM_KEYS ? m->fn[code] : -1; }
static inline int key_map_chord(const key_map *m, int mod, unsigned code) { return code < IM_KEYS && mod >= 0 && mod < IM_MODS ? m->chord[mod][code] : -1; }

// Shift+arrow acts as the right stick only when the arrow key still carries its default D-pad assignment.
static inline int im_shift_arrow_fn(unsigned code, int f) {
    if (code == 123 && f == 12) return IM_RLEFT;
    if (code == 126 && f == 13) return IM_RUP;
    if (code == 124 && f == 14) return IM_RRIGHT;
    if (code == 125 && f == 15) return IM_RDOWN;
    return f;
}

// The function a key pressed with mods (IM_MOD_*) held presses: a bound chord of a modifier held (Shift's, then Control's, then Option's), else the key's own,
// which Shift turns into the right stick on an arrow that keeps its D-pad function
static inline int key_map_resolve(const key_map *m, unsigned code, int mods) {
    if (code >= IM_KEYS) return -1;
    if (!key_code_modifier(code)) for (int i = 0; i < IM_MODS; i++) if ((mods >> i & 1) && m->chord[i][code] >= 0) return m->chord[i][code];
    return mods & IM_MOD_SHIFT ? im_shift_arrow_fn(code, m->fn[code]) : m->fn[code];
}

static inline void key_state_clear(key_state *s) { memset(s, 0, sizeof *s); }

// Applies one key-down or key-up event, mods (IM_MOD_*) the modifiers held; returns 1 when the event changed a mapped key's state.
static inline int key_state_event(key_state *s, const key_map *m, unsigned code, int down, int mods) {
    if (code >= IM_KEYS) return 0;
    if (!down) {
        if (!s->fn[code]) return 0;
        s->fn[code] = 0;
    } else {
        if (s->fn[code]) return 0;
        int f = key_map_resolve(m, code, mods);
        if (f < 0) return 0;
        s->fn[code] = (uint8_t)(f + 1);
    }
    uint32_t held = 0;
    for (int c = 0; c < IM_KEYS; c++) if (s->fn[c]) held |= 1u << (s->fn[c] - 1);
    s->held = held;
    return 1;
}

static inline uint64_t key_state_buttons(uint32_t held) {
    return (uint64_t)(held & 0xffffu)
         | ((held >> IM_SL & 1u) ? DM_BTN_RSL : 0ull)
         | ((held >> IM_SR & 1u) ? DM_BTN_RSR : 0ull)
         | ((held >> IM_SHAKE & 1u) ? DM_BTN_SHAKE : 0ull);
}

static inline void key_state_sticks(uint32_t held, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
#define IM_D(f) ((int32_t)((held >> (f)) & 1u))
    *lx = (IM_D(IM_LRIGHT) - IM_D(IM_LLEFT)) * DM_STICK_MAX;
    *ly = (IM_D(IM_LUP)    - IM_D(IM_LDOWN)) * DM_STICK_MAX;
    *rx = (IM_D(IM_RRIGHT) - IM_D(IM_RLEFT)) * DM_STICK_MAX;
    *ry = (IM_D(IM_RUP)    - IM_D(IM_RDOWN)) * DM_STICK_MAX;
#undef IM_D
}

// Resolves only GL / GR back buttons (DM_BTN_GL / DM_BTN_GR), leaving standard and rail buttons untouched (separate Joy-Con device states).
static inline uint64_t pad_map_apply_back(const pad_map *m, uint64_t btn) {
    uint64_t out = btn & ~(DM_BTN_GL | DM_BTN_GR);
    if ((btn & DM_BTN_GL) && m->to[IM_PAD_GL] >= 0) out |= 1ull << m->to[IM_PAD_GL];
    if ((btn & DM_BTN_GR) && m->to[IM_PAD_GR] >= 0) out |= 1ull << m->to[IM_PAD_GR];
    return out;
}

// Remaps the 16 standard controller buttons (DM_BTN_* bits 0..15) and assigns GL / GR back buttons (DM_BTN_GL / DM_BTN_GR);
// other high bits (rail buttons, DM_BTN_SHAKE) pass through.
static inline uint64_t pad_map_apply(const pad_map *m, uint64_t btn) {
    uint64_t out = btn & ~(0xffffull | DM_BTN_GL | DM_BTN_GR);
    for (int b = 0; b < IM_BUTTONS; b++) if ((btn >> b & 1ull) && m->to[b] >= 0) out |= 1ull << m->to[b];
    if ((btn & DM_BTN_GL) && m->to[IM_PAD_GL] >= 0) out |= 1ull << m->to[IM_PAD_GL];
    if ((btn & DM_BTN_GR) && m->to[IM_PAD_GR] >= 0) out |= 1ull << m->to[IM_PAD_GR];
    return out;
}

static inline int pad_map_is_default(const pad_map *m) {
    for (int b = 0; b < IM_BUTTONS; b++) if (m->to[b] != b) return 0;
    return m->to[IM_PAD_GL] < 0 && m->to[IM_PAD_GR] < 0;
}
