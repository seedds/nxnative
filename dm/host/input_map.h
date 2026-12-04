// Controls, one parser for the Mac host (front_mac.m, keyboard_mac.h), the launcher (launcher.c's check of saved choices), the settings window (keymap_bridge.c)
// and, for DM_PAD_MAP, the iOS front end (DmGamepad.m); pure C, so tests/t_input_map.c checks it without AppKit, UIKit or controllers.
//
// The Mac controller mapping (DM_KEYMAP): one map from input to target. An input is a key, a chord of Shift, Control or Option (either side) and a key (shift+up, ctrl+j, opt+1),
// a mouse button, a direction of mouse movement (mouse:left, mouse:up, mouse:right, mouse:down) or a controller's input (pad:a, pad:rup: named for what the default mapping
// makes of it, pad_map.h, so pad:b is the bottom face button on any pad). A target (pad_map.h KM_*) is a button, a stick's direction, the shake or a motion turn. An input
// presses one target, a target may have several inputs. The keyboard and the mouse are player 1's (keyboard_mac.h kb_on_key; mouselook_mac.h once a click captures the
// pointer); each player 1-8 has its own controller inputs (hle_hid.c dm_pad_map_set). Across kinds: a key or a button pushes a stick fully, a stick past half presses a
// button, the mouse's speed is a stick's deflection (keymap_mouse.h), a motion turn's rate or, fast enough, a press. The motion turns take mouse movement only. A key pressed
// with a modifier held is the chord's when the chord is bound, else the key's own. Keys are macOS virtual key codes, so a key's place (the US layout's names).
// DM_KEYMAP is a list of [P<n>.]<TARGET>=<input>[,<input>...] separated by spaces, ';' or new lines, applied in order over the default map (KM_DEFAULT): an entry takes its
// inputs from whatever had them, and replaces the target's inputs of the kinds it names (keys and mouse buttons; mouse:; pad:), so A=space keeps A's controller button;
// none (or nothing after =) is no key, mouse:none no mouse movement, pad:none no controller input. P<n>. (P1. to P8.) names player n's controller; without it, player 1's.
// Targets: A B X Y LS RS (stick presses) L R ZL ZR PLUS MINUS DLEFT DUP DRIGHT DDOWN SHAKE LLEFT LUP LRIGHT LDOWN RLEFT RUP RRIGHT RDOWN TURNLEFT TILTUP TURNRIGHT TILTDOWN
// SL SR (a single Joy-Con's rail buttons),
// any case. Keys: km_keys' names or #<code>, shift+, ctrl+ or opt+ before one for a chord (control+, option+, alt+ read too; a modifier key itself takes none); ⌘, Caps Lock
// and fn are never bound (⌘ is the menus'). MOUSERSTICKSPEED, MOUSELSTICKSPEED, MOUSEMOTIONSPEED (default 1, keymap_mouse.h) scale the mouse on each. PR #386's form reads
// too (NX2Apple ships it): <name>=<key code>,<name>=<key code>,… with its names (Plus, Minus, Left Up Right Down for the D-pad, LUp … RRight, Shake): a token of several
// entries separated by ',' takes its numbers as key codes. The default map is the Mac's fixed layout of before (WASD, the arrows the D-pad, Shift + the arrows the right
// stick, Space shakes, [ ] SL SR), every controller input as itself and no mouse movement. Pure, so tests/t_keymap.c checks it without a window.
//
// DM_PAD_MAP=<name>=<name>,... remaps the 16 standard controller buttons of every controller and assigns the Switch 2 GL / GR back buttons (Pro Controller 2, Joy-Con 2
// charging grip) after the default mapping (pad_apple.h / pad_hid.h / pad_gip_mac.h / Switch 2 / Joy-Con merged paths, plus GL / GR on Switch 2 separate Joy-Con device
// states): "none" drops a button, unnamed standard buttons keep their default, GL and GR are source-only and stay unassigned until named, other high bits (rail buttons,
// DM_BTN_SHAKE) pass through unchanged. In the host a malformed entry is logged with [RED] and skipped while valid entries still apply; input_map_valid() runs the same
// parsers silently so the Mac launcher only applies saved choices the host accepts whole.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include "dm_input.h"
#include "pad_map.h"

#define KM_KEYS 136   // virtual key codes 0..127, then the mouse buttons
#define KM_MOUSE 128  // the first mouse button's code (left click); KM_MOUSE_N of them
#define KM_MOUSE_N 5
enum { KM_PLAIN, KM_SHIFT, KM_CTRL, KM_OPT, KM_LAYERS };   // a key's modifier
#define KM_MOD_SHIFT 1   // km_key's mods: the event's modifier flags
#define KM_MOD_CTRL 2
#define KM_MOD_OPT 4
#define KM_MAXIS_N 4     // mouse movement's directions: left, up, right, down
#define KM_PLAYERS 8     // dm_input.h DM_PLAYERS
// An input as one number (a slot), as the panels, the bridge and the names use it: a key, layer * KM_KEYS + key code; then a controller's input, KM_PAD + pad source; then
// a mouse direction, KM_MAXIS + direction. A controller's input is a player's: every call taking one names the player
#define KM_KEY_SLOTS (KM_LAYERS * KM_KEYS)
#define KM_PAD KM_KEY_SLOTS
#define KM_MAXIS (KM_PAD + PM_N)
#define KM_SLOTS (KM_MAXIS + KM_MAXIS_N)
enum { KM_CLASS_KEY, KM_CLASS_MOUSE, KM_CLASS_PAD };   // an input's kind (km_class)
enum { KM_OUT_RSTICK, KM_OUT_LSTICK, KM_OUT_MOTION, KM_OUTS };   // what mouse movement moves, each with its sensitivity

// Each input's target, or KM_NONE: key[key slot], mouse[direction], pads[player][pad source]; mouse_speed[KM_OUT_*]
typedef struct { uint8_t key[KM_KEY_SLOTS], mouse[KM_MAXIS_N], pads[KM_PLAYERS][PM_N]; float mouse_speed[KM_OUTS]; } keymap;
// The keys held: pressed[code] 1 + the target the key pressed (it is released as it went down), held[target] the keys down on it, down[code] every key down, bound or not (the
// modifiers); mbtn the buttons the mouse's movement holds, mrx, mry, mlx, mly the sticks it holds (mouselook_mac.h)
typedef struct { uint8_t pressed[KM_KEYS], held[KM_N], down[KM_KEYS]; uint64_t mbtn; int32_t mrx, mry, mlx, mly; } km_state;

static const struct { const char *name, *label; } km_targets[KM_N] = {   // DM_KEYMAP's name, the panels' label
    {"A", "A"}, {"B", "B"}, {"X", "X"}, {"Y", "Y"}, {"LS", "Left stick press"}, {"RS", "Right stick press"}, {"L", "L"}, {"R", "R"}, {"ZL", "ZL"}, {"ZR", "ZR"},
    {"PLUS", "+"}, {"MINUS", "\xE2\x88\x92"}, {"DLEFT", "D-pad left"}, {"DUP", "D-pad up"}, {"DRIGHT", "D-pad right"}, {"DDOWN", "D-pad down"}, {"SHAKE", "Shake"},
    {"LLEFT", "Left stick left"}, {"LUP", "Left stick up"}, {"LRIGHT", "Left stick right"}, {"LDOWN", "Left stick down"},
    {"RLEFT", "Right stick left"}, {"RUP", "Right stick up"}, {"RRIGHT", "Right stick right"}, {"RDOWN", "Right stick down"},
    {"TURNLEFT", "Turn left"}, {"TILTUP", "Tilt up"}, {"TURNRIGHT", "Turn right"}, {"TILTDOWN", "Tilt down"},
    {"SL", "SL (single Joy-Con)"}, {"SR", "SR (single Joy-Con)"},
};
static const struct { const char *title; int n, targets[14]; } km_groups[] = {   // the panels' and the preset files' order
    {"Left stick", 4, {KM_LUP, KM_LDOWN, KM_LLEFT, KM_LRIGHT}},
    {"Right stick", 4, {KM_RUP, KM_RDOWN, KM_RLEFT, KM_RRIGHT}},
    {"Buttons", 14, {KM_A, KM_B, KM_X, KM_Y, KM_L, KM_R, KM_ZL, KM_ZR, KM_PLUS, KM_MINUS, KM_LS, KM_RS, KM_SL, KM_SR}},
    {"D-pad", 4, {KM_DUP, KM_DDOWN, KM_DLEFT, KM_DRIGHT}},
    {"Motion", 5, {KM_SHAKE, KM_TUP, KM_TDOWN, KM_TLEFT, KM_TRIGHT}},
};
#define KM_NGROUPS (int)(sizeof km_groups / sizeof km_groups[0])

static const struct { const char *name, *label; uint8_t code; } km_keys[] = {   // ANSI positions (Carbon kVK_*)
    {"a", "A", 0}, {"b", "B", 11}, {"c", "C", 8}, {"d", "D", 2}, {"e", "E", 14}, {"f", "F", 3}, {"g", "G", 5}, {"h", "H", 4}, {"i", "I", 34}, {"j", "J", 38},
    {"k", "K", 40}, {"l", "L", 37}, {"m", "M", 46}, {"n", "N", 45}, {"o", "O", 31}, {"p", "P", 35}, {"q", "Q", 12}, {"r", "R", 15}, {"s", "S", 1}, {"t", "T", 17},
    {"u", "U", 32}, {"v", "V", 9}, {"w", "W", 13}, {"x", "X", 7}, {"y", "Y", 16}, {"z", "Z", 6},
    {"1", "1", 18}, {"2", "2", 19}, {"3", "3", 20}, {"4", "4", 21}, {"5", "5", 23}, {"6", "6", 22}, {"7", "7", 26}, {"8", "8", 28}, {"9", "9", 25}, {"0", "0", 29},
    {"minus", "-", 27}, {"equal", "=", 24}, {"lbracket", "[", 33}, {"rbracket", "]", 30}, {"semicolon", ";", 41}, {"quote", "'", 39}, {"backslash", "\\", 42},
    {"comma", ",", 43}, {"period", ".", 47}, {"slash", "/", 44}, {"grave", "`", 50}, {"section", "\xC2\xA7", 10},
    {"space", "Space", 49}, {"return", "Return", 36}, {"tab", "Tab", 48}, {"delete", "Delete", 51}, {"escape", "Esc", 53},
    {"left", "\xE2\x86\x90", 123}, {"right", "\xE2\x86\x92", 124}, {"down", "\xE2\x86\x93", 125}, {"up", "\xE2\x86\x91", 126},
    {"lshift", "Left Shift", 56}, {"rshift", "Right Shift", 60}, {"lctrl", "Left Control", 59}, {"rctrl", "Right Control", 62}, {"lopt", "Left Option", 58}, {"ropt", "Right Option", 61},
    {"home", "Home", 115}, {"end", "End", 119}, {"pageup", "Page Up", 116}, {"pagedown", "Page Down", 121}, {"fdelete", "Forward Delete", 117}, {"help", "Help", 114},
    {"f1", "F1", 122}, {"f2", "F2", 120}, {"f3", "F3", 99}, {"f4", "F4", 118}, {"f5", "F5", 96}, {"f6", "F6", 97}, {"f7", "F7", 98}, {"f8", "F8", 100},
    {"f9", "F9", 101}, {"f10", "F10", 109}, {"f11", "F11", 103}, {"f12", "F12", 111},
    {"kp0", "Keypad 0", 82}, {"kp1", "Keypad 1", 83}, {"kp2", "Keypad 2", 84}, {"kp3", "Keypad 3", 85}, {"kp4", "Keypad 4", 86}, {"kp5", "Keypad 5", 87},
    {"kp6", "Keypad 6", 88}, {"kp7", "Keypad 7", 89}, {"kp8", "Keypad 8", 91}, {"kp9", "Keypad 9", 92}, {"kpdot", "Keypad .", 65}, {"kpstar", "Keypad *", 67},
    {"kpplus", "Keypad +", 69}, {"kpclear", "Keypad Clear", 71}, {"kpslash", "Keypad /", 75}, {"kpenter", "Keypad Enter", 76}, {"kpminus", "Keypad -", 78}, {"kpequal", "Keypad =", 81},
    {"click", "Click", 128}, {"rclick", "Right Click", 129}, {"mclick", "Middle Click", 130}, {"mouse4", "Mouse 4", 131}, {"mouse5", "Mouse 5", 132},
};
#define KM_NKEYS (sizeof km_keys / sizeof km_keys[0])

// A controller's inputs (pad sources, pad_map.h) by name (pad:<name>) and label; the face buttons' labels say where the button is, as the default mapping reads any pad
static const char *const km_pad_names[PM_N] = {"a", "b", "x", "y", "ls", "rs", "l", "r", "zl", "zr", "plus", "minus", "dleft", "dup", "dright", "ddown",
                                               "lleft", "lup", "lright", "ldown", "rleft", "rup", "rright", "rdown"};
static const char *const km_pad_labels[PM_N] = {"Pad A (right)", "Pad B (bottom)", "Pad X (top)", "Pad Y (left)", "Pad left stick press", "Pad right stick press", "Pad L", "Pad R",
                                                "Pad ZL", "Pad ZR", "Pad +", "Pad \xE2\x88\x92", "Pad D-pad \xE2\x86\x90", "Pad D-pad \xE2\x86\x91", "Pad D-pad \xE2\x86\x92", "Pad D-pad \xE2\x86\x93",
                                                "Pad left stick \xE2\x86\x90", "Pad left stick \xE2\x86\x91", "Pad left stick \xE2\x86\x92", "Pad left stick \xE2\x86\x93",
                                                "Pad right stick \xE2\x86\x90", "Pad right stick \xE2\x86\x91", "Pad right stick \xE2\x86\x92", "Pad right stick \xE2\x86\x93"};
static const char *const km_maxis_names[KM_MAXIS_N] = {"left", "up", "right", "down"};   // mouse:<name>
static const char *const km_maxis_labels[KM_MAXIS_N] = {"Mouse \xE2\x86\x90", "Mouse \xE2\x86\x91", "Mouse \xE2\x86\x92", "Mouse \xE2\x86\x93"};

// WASD left stick, arrow keys D-pad, Shift + arrow keys right stick, J=A K=B U=X I=Y, F G stick presses, Q=L E=R, Z=ZL C=ZR, Return=+ Tab=−, Space=shake, [ ]=SL SR
#define KM_DEFAULT "LUP=w LLEFT=a LDOWN=s LRIGHT=d RUP=shift+up RLEFT=shift+left RDOWN=shift+down RRIGHT=shift+right A=j B=k X=u Y=i LS=f RS=g L=q R=e ZL=z ZR=c " \
                   "PLUS=return MINUS=tab DLEFT=left DUP=up DRIGHT=right DDOWN=down SHAKE=space SL=lbracket SR=rbracket"

static inline int km_bindable(int code) { return code >= 0 && (code < KM_MOUSE ? code != 54 && code != 55 && code != 57 && code != 63 : code < KM_MOUSE + KM_MOUSE_N); }   // not ⌘ (54 right, 55 left), Caps Lock, fn
static inline int km_is_modifier(int code) { return code >= 56 && code <= 62 && code != 57; }   // Shift, Option, Control (flagsChanged, not keyDown)
static inline int km_class(int slot) { return slot < KM_PAD ? KM_CLASS_KEY : slot < KM_MAXIS ? KM_CLASS_PAD : KM_CLASS_MOUSE; }
static inline int km_slot_bindable(int slot) {   // an input: a key, a modifier with a key that is no modifier, a controller's input, a mouse direction
    if (slot >= KM_PAD) return slot < KM_SLOTS;
    return slot >= 0 && km_bindable(slot % KM_KEYS) && (slot < KM_KEYS || !km_is_modifier(slot % KM_KEYS));
}
static inline int km_fits(int target, int slot) {   // the input can drive the target: the motion turns take mouse movement only
    return target >= 0 && target < KM_N && km_slot_bindable(slot) && (!km_is_motion(target) || km_class(slot) == KM_CLASS_MOUSE);
}
// The cell an input's target is kept in (a controller's input: player's), NULL for no input
static inline uint8_t *km_cell(keymap *m, int player, int slot) {
    if (slot < 0 || slot >= KM_SLOTS) return NULL;
    if (slot < KM_PAD) return &m->key[slot];
    if (slot < KM_MAXIS) return player >= 0 && player < KM_PLAYERS ? &m->pads[player][slot - KM_PAD] : NULL;
    return &m->mouse[slot - KM_MAXIS];
}
static inline int km_get(const keymap *m, int player, int slot) { const uint8_t *c = km_cell((keymap *)m, player, slot); return c ? *c : KM_NONE; }

static const struct { const char *name, *label; int layer; } km_mods[] = {   // a chord's modifier: name+key (the first name is written), label then key (the menus' symbols)
    {"shift", "\xE2\x87\xA7", KM_SHIFT}, {"ctrl", "\xE2\x8C\x83", KM_CTRL}, {"control", NULL, KM_CTRL}, {"opt", "\xE2\x8C\xA5", KM_OPT}, {"option", NULL, KM_OPT}, {"alt", NULL, KM_OPT},
};
static inline int km_key_code(const char *name) {   // an input by name (a key, a chord: shift+up, pad:a, mouse:left); -1: no such input
    if (!strncasecmp(name, "pad:", 4)) { for (int i = 0; i < PM_N; i++) if (!strcasecmp(name + 4, km_pad_names[i])) return KM_PAD + i; return -1; }
    if (!strncasecmp(name, "mouse:", 6)) { for (int i = 0; i < KM_MAXIS_N; i++) if (!strcasecmp(name + 6, km_maxis_names[i])) return KM_MAXIS + i; return -1; }
    int layer = KM_PLAIN;
    for (size_t i = 0; i < sizeof km_mods / sizeof km_mods[0]; i++) {
        size_t l = strlen(km_mods[i].name);
        if (!strncasecmp(name, km_mods[i].name, l) && name[l] == '+' && name[l + 1]) { layer = km_mods[i].layer; name += l + 1; break; }
    }
    int c = -1;
    if (name[0] == '#' && name[1]) { char *end; long v = strtol(name + 1, &end, 10); c = !*end && km_bindable((int)v) ? (int)v : -1; }
    else for (size_t i = 0; i < KM_NKEYS; i++) if (!strcasecmp(km_keys[i].name, name)) { c = km_keys[i].code; break; }
    return c >= 0 && km_slot_bindable(layer * KM_KEYS + c) ? layer * KM_KEYS + c : -1;
}
static inline const char *km_key_label(int code) { for (size_t i = 0; i < KM_NKEYS; i++) if (km_keys[i].code == code) return km_keys[i].label; return NULL; }   // a key's; NULL: no name
static inline const char *km_mod_of(int slot, int label) {   // a key's modifier: its name or label, "" for none
    for (size_t i = 0; i < sizeof km_mods / sizeof km_mods[0]; i++) if (km_mods[i].layer == slot / KM_KEYS) return label ? km_mods[i].label : km_mods[i].name;
    return "";
}
static inline const char *km_slot_name(int slot, char *buf, size_t n) {   // an input as DM_KEYMAP writes it: shift+up, #<code> for a key with no name, pad:a, mouse:left
    if (slot >= KM_MAXIS) { snprintf(buf, n, "mouse:%s", km_maxis_names[slot - KM_MAXIS]); return buf; }
    if (slot >= KM_PAD) { snprintf(buf, n, "pad:%s", km_pad_names[slot - KM_PAD]); return buf; }
    int c = slot % KM_KEYS; const char *kn = NULL, *mod = km_mod_of(slot, 0);
    for (size_t i = 0; i < KM_NKEYS; i++) if (km_keys[i].code == c) { kn = km_keys[i].name; break; }
    if (kn) snprintf(buf, n, "%s%s%s", mod, *mod ? "+" : "", kn); else snprintf(buf, n, "%s%s#%d", mod, *mod ? "+" : "", c);
    return buf;
}
static inline const char *km_slot_label(int slot, char *buf, size_t n) {   // an input as the panels show it: ⇧↑, Key <code> for a key with no label, Pad B (bottom), Mouse ←
    if (slot >= KM_MAXIS) { snprintf(buf, n, "%s", km_maxis_labels[slot - KM_MAXIS]); return buf; }
    if (slot >= KM_PAD) { snprintf(buf, n, "%s", km_pad_labels[slot - KM_PAD]); return buf; }
    const char *kl = km_key_label(slot % KM_KEYS), *mod = km_mod_of(slot, 1);
    if (kl) snprintf(buf, n, "%s%s", mod, kl); else snprintf(buf, n, "%sKey %d", mod, slot % KM_KEYS);
    return buf;
}
// What mouse movement moves (KM_OUT_*), by its sensitivity's name (MOUSE<name>SPEED): each output's four targets, in the mouse directions' order
static const char *const km_out_names[KM_OUTS] = {"RSTICK", "LSTICK", "MOTION"};
static const char *const km_out_labels[KM_OUTS] = {"Right stick", "Left stick", "Motion controls"};
static inline int km_out_target(int out, int dir) { static const int base[KM_OUTS] = {KM_RLEFT, KM_LLEFT, KM_TLEFT}; return base[out] + dir; }   // dir: left, up, right, down
static inline int km_target_out(int t) { return t >= KM_RLEFT && t <= KM_RDOWN ? KM_OUT_RSTICK : t >= KM_LLEFT && t <= KM_LDOWN ? KM_OUT_LSTICK : km_is_motion(t) ? KM_OUT_MOTION : -1; }
static inline int km_speed_name(const char *name) {   // MOUSE<name>SPEED's output; -1: none
    for (int o = 0; o < KM_OUTS; o++) { char a[48]; snprintf(a, sizeof a, "MOUSE%sSPEED", km_out_names[o]); if (!strcasecmp(name, a)) return o; }
    return -1;
}
static inline int km_key_number(const char *v) {   // a key code in decimal (PR #386's form); -1: none, or a key never bound
    if (!*v || strspn(v, "0123456789") != strlen(v)) return -1;
    long c = strtol(v, NULL, 10); return c < KM_MOUSE && km_bindable((int)c) ? (int)c : -1;   // keys only, 0..127, as #386 took them
}
static inline int km_target(const char *name) {
    for (int t = 0; t < KM_N; t++) if (!strcasecmp(km_targets[t].name, name)) return t;
    static const char *const dpad[4] = {"Left", "Up", "Right", "Down"};   // PR #386's names of the D-pad
    for (int i = 0; i < 4; i++) if (!strcasecmp(dpad[i], name)) return KM_DLEFT + i;
    return -1;
}

// The target's inputs of a kind, player's (KM_CLASS_PAD: player's controller), cleared; whether it has one; the input presses the target, taken from whatever had it
static inline void km_clear(keymap *m, int player, int target, int cls) {
    if (cls == KM_CLASS_KEY) { for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target) m->key[c] = KM_NONE; }
    else if (cls == KM_CLASS_MOUSE) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target) m->mouse[d] = KM_NONE; }
    else if (player >= 0 && player < KM_PLAYERS) for (int s = 0; s < PM_N; s++) if (m->pads[player][s] == target) m->pads[player][s] = KM_NONE;
}
static inline int km_has(const keymap *m, int player, int target, int cls) {
    if (cls == KM_CLASS_KEY) { for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target) return 1; return 0; }
    if (cls == KM_CLASS_MOUSE) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target) return 1; return 0; }
    for (int s = 0; s < PM_N; s++) if (m->pads[player][s] == target) return 1;
    return 0;
}
static inline int km_bind(keymap *m, int player, int target, int slot) {   // 0: it cannot drive the target
    uint8_t *c = km_fits(target, slot) ? km_cell(m, player, slot) : NULL;
    if (c) *c = (uint8_t)target;
    return c != NULL;
}

// Mouse movement on one output: its four directions to the output's four targets (out -1: mouse movement moves nothing); whether its vertical is turned round (mouse up on
// the output's down); which output has all four (-1 none bound, -2 another arrangement); whether any direction is on the output (its sensitivity matters); any at all
static inline void km_mouse_use(keymap *m, int out) { for (int d = 0; d < KM_MAXIS_N; d++) m->mouse[d] = out >= 0 && out < KM_OUTS ? (uint8_t)km_out_target(out, d) : KM_NONE; }
static inline int km_mouse_inverted(const keymap *m, int out) { return out >= 0 && out < KM_OUTS && m->mouse[1] == km_out_target(out, 3) && m->mouse[3] == km_out_target(out, 1); }
static inline void km_mouse_invert(keymap *m, int out, int on) {   // mouse up and down swapped where they are this output's up and down
    if (out < 0 || out >= KM_OUTS) return;
    int up = km_out_target(out, 1), down = km_out_target(out, 3);
    if (on && m->mouse[1] == up && m->mouse[3] == down) { m->mouse[1] = (uint8_t)down; m->mouse[3] = (uint8_t)up; }
    else if (!on && m->mouse[1] == down && m->mouse[3] == up) { m->mouse[1] = (uint8_t)up; m->mouse[3] = (uint8_t)down; }
}
static inline int km_mouse_dest(const keymap *m) {
    int any = 0; for (int d = 0; d < KM_MAXIS_N; d++) any |= m->mouse[d] != KM_NONE;
    if (!any) return -1;
    for (int o = 0; o < KM_OUTS; o++)
        if (m->mouse[0] == km_out_target(o, 0) && m->mouse[2] == km_out_target(o, 2) && (km_mouse_inverted(m, o) || (m->mouse[1] == km_out_target(o, 1) && m->mouse[3] == km_out_target(o, 3)))) return o;
    return -2;
}
static inline int km_mouse_moves(const keymap *m, int out) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] != KM_NONE && km_target_out(m->mouse[d]) == out) return 1; return 0; }
static inline int km_mouse_on(const keymap *m) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] != KM_NONE) return 1; return 0; }

// Apply a map's entries over m; returns the number of entries or inputs it skipped, each named in err (may be NULL)
static inline int km_apply(keymap *m, const char *s, char *err, size_t errn) {
    int bad = 0; size_t used = 0; if (err && errn) *err = 0;
    #define KM_ERR(...) do { bad++; if (err && used < errn) { int k_ = snprintf(err + used, errn - used, "%s", used ? "; " : ""); if (k_ > 0) used += (size_t)k_; \
                             if (used < errn) { k_ = snprintf(err + used, errn - used, __VA_ARGS__); if (k_ > 0) used += (size_t)k_; } } } while (0)
    while (s && *s) {
        while (*s == ' ' || *s == '\t' || *s == ';' || *s == '\n' || *s == '\r') s++;
        if (!*s) break;
        const char *e = s; while (*e && *e != ' ' && *e != '\t' && *e != ';' && *e != '\n' && *e != '\r') e++;
        char tok[512]; size_t n = (size_t)(e - s); if (n >= sizeof tok) n = sizeof tok - 1;
        memcpy(tok, s, n); tok[n] = 0; s = e;
        int legacy = strchr(tok, '=') != strrchr(tok, '=');   // PR #386's form: entries separated by ',', a key by its code
        for (char *ent = tok, *nx; ent; ent = nx) {
            nx = legacy ? strchr(ent, ',') : NULL; if (nx) *nx++ = 0;
            char *eq = strchr(ent, '=');
            if (!eq) { KM_ERR("'%s' is not TARGET=input", ent); continue; }
            *eq = 0;
            int player = 0;   // P<n>. before a target: player n's controller inputs
            if ((ent[0] == 'P' || ent[0] == 'p') && ent[1] >= '1' && ent[1] < '1' + KM_PLAYERS && ent[2] == '.') { player = ent[1] - '1'; ent += 3; }
            int t = km_target(ent), out = km_speed_name(ent);
            if (out >= 0 && !player) { char *end; double v = strtod(eq + 1, &end);
                if (*end || v <= 0 || v > 10) { KM_ERR("%s=%s is not a speed above 0, up to 10", ent, eq + 1); continue; }
                m->mouse_speed[out] = (float)v; continue; }
            if (t < 0) { KM_ERR("no target '%s'", ent); continue; }
            int codes[KM_SLOTS], nc = 0, kinds = !eq[1] && !player ? 1 << KM_CLASS_KEY : 0;   // the kinds the entry names, whose inputs it replaces
            for (char *k = eq + 1, *next; k && *k; k = next) {
                next = strchr(k, ','); if (next) *next++ = 0;
                if (!*k) continue;
                if (!strcasecmp(k, "none")) { kinds |= 1 << KM_CLASS_KEY; continue; }
                if (!strcasecmp(k, "pad:none")) { kinds |= 1 << KM_CLASS_PAD; continue; }
                if (!strcasecmp(k, "mouse:none")) { kinds |= 1 << KM_CLASS_MOUSE; continue; }
                int digits = strspn(k, "0123456789") == strlen(k), code386 = digits && (legacy || strlen(k) > 1);   // #386's key code: in its list form, or 2+ digits (one digit is the digit key)
                int c = code386 ? km_key_number(k) : km_key_code(k);
                if (c < 0) KM_ERR("no input '%s' for %s", k, km_targets[t].name);
                else if (player && km_class(c) != KM_CLASS_PAD) KM_ERR("P%d.%s: %s is no controller input (the keyboard and the mouse are player 1's)", player + 1, km_targets[t].name, k);
                else if (!km_fits(t, c)) KM_ERR("%s cannot drive %s (the motion turns take mouse movement)", k, km_targets[t].name);
                else { kinds |= 1 << km_class(c); if (nc < KM_SLOTS) codes[nc++] = c; }
            }
            if (player && !eq[1]) kinds |= 1 << KM_CLASS_PAD;
            for (int cls = 0; cls < 3; cls++) if (kinds >> cls & 1) km_clear(m, player, t, cls);
            for (int i = 0; i < nc; i++) km_bind(m, player, t, codes[i]);
            if (legacy || (nc && km_class(codes[0]) == KM_CLASS_KEY && codes[0] < KM_KEYS && strspn(eq + 1, "0123456789,") == strlen(eq + 1)) || !strcasecmp(eq + 1, "none"))
                for (int a = 0; a < 4; a++) {   // #386's form: Shift + an arrow is the right stick only while the arrow is still its D-pad direction
                    static const int code[4] = {123, 126, 124, 125}, dpad[4] = {KM_DLEFT, KM_DUP, KM_DRIGHT, KM_DDOWN}, rs[4] = {KM_RLEFT, KM_RUP, KM_RRIGHT, KM_RDOWN};
                    uint8_t *chord = &m->key[KM_SHIFT * KM_KEYS + code[a]];
                    if (m->key[code[a]] != dpad[a] && *chord == rs[a]) *chord = KM_NONE;
                }
        }
    }
    #undef KM_ERR
    return bad;
}
static inline void km_default(keymap *m) {
    memset(m->key, KM_NONE, sizeof m->key); memset(m->mouse, KM_NONE, sizeof m->mouse);
    for (int p = 0; p < KM_PLAYERS; p++) pm_identity(m->pads[p]);
    for (int o = 0; o < KM_OUTS; o++) m->mouse_speed[o] = 1;
    km_apply(m, KM_DEFAULT, NULL, 0);
}
static inline int km_parse(keymap *m, const char *s, char *err, size_t errn) { km_default(m); return km_apply(m, s, err, errn); }   // DM_KEYMAP over the default map
static inline int km_same(const keymap *a, const keymap *b) {
    for (int o = 0; o < KM_OUTS; o++) if (a->mouse_speed[o] != b->mouse_speed[o]) return 0;
    return !memcmp(a->key, b->key, sizeof a->key) && !memcmp(a->mouse, b->mouse, sizeof a->mouse) && !memcmp(a->pads, b->pads, sizeof a->pads);
}
static inline int km_keys_same(const keymap *a, const keymap *b) {   // the keyboard's and the mouse's part (keys, mouse buttons and directions, sensitivities)
    for (int o = 0; o < KM_OUTS; o++) if (a->mouse_speed[o] != b->mouse_speed[o]) return 0;
    return !memcmp(a->key, b->key, sizeof a->key) && !memcmp(a->mouse, b->mouse, sizeof a->mouse);
}

// One target's entry value: player 1's (keys, mouse, its controller) or, player > 0, that player's controller; each input by name, none / pad:none where a kind the default
// has is empty (the map is read over the default: what is not named stays the default's). sep between inputs; returns the length (snprintf's)
static inline int km_entry(const keymap *m, int player, int t, const char *sep, char *out, size_t n) {
    size_t len = 0; int first = 1; char nm[32];
    #define KM_TOK(s_) do { int k_ = snprintf(len < n ? out + len : NULL, len < n ? n - len : 0, "%s%s", first ? "" : sep, s_); if (k_ > 0) len += (size_t)k_; first = 0; } while (0)
    if (n) *out = 0;
    int pad_default = 0; for (int s = 0; s < PM_N; s++) pad_default |= km_pad_default(s) == t;
    int pad_none = !km_has(m, player, t, KM_CLASS_PAD) && pad_default;
    if (!player) {
        // no key but other inputs: none says it (an entry with nothing after = is no key already)
        if (!km_has(m, 0, t, KM_CLASS_KEY) && !km_is_motion(t) && (pad_none || km_has(m, 0, t, KM_CLASS_PAD) || km_has(m, 0, t, KM_CLASS_MOUSE))) KM_TOK("none");
        for (int c = 0; c < KM_PAD; c++) if (m->key[c] == t) KM_TOK(km_slot_name(c, nm, sizeof nm));
        for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == t) KM_TOK(km_slot_name(KM_MAXIS + d, nm, sizeof nm));
    }
    for (int s = 0; s < PM_N; s++) if (m->pads[player][s] == t) KM_TOK(km_slot_name(KM_PAD + s, nm, sizeof nm));
    if (pad_none) KM_TOK("pad:none");
    #undef KM_TOK
    return (int)len;
}
#define KM_FORMAT_MAX 16384   // the full form of any map fits (every input of every target named, every player's controller), with its NUL; a preset file too
// The map in full, as the settings window saves it: every target with player 1's inputs ("A=j,pad:a B=k,pad:b ... "), the sensitivities, then each other player's targets
// whose controller inputs are not the default's (P2.A=pad:b). Returns the length (snprintf's: >= n when cut)
static inline int km_format(const keymap *m, char *out, size_t n) {
    size_t len = 0; if (n) *out = 0;
    #define KM_PUT(...) do { int k_ = snprintf(len < n ? out + len : NULL, len < n ? n - len : 0, __VA_ARGS__); if (k_ > 0) len += (size_t)k_; } while (0)
    for (int t = 0; t < KM_N; t++) { KM_PUT("%s%s=", t ? " " : "", km_targets[t].name); int k = km_entry(m, 0, t, ",", len < n ? out + len : NULL, len < n ? n - len : 0); len += (size_t)(k > 0 ? k : 0); }
    for (int o = 0; o < KM_OUTS; o++) KM_PUT(" MOUSE%sSPEED=%g", km_out_names[o], m->mouse_speed[o]);
    for (int p = 1; p < KM_PLAYERS; p++) for (int t = 0; t < KM_N; t++) {
        int differs = 0; for (int s = 0; s < PM_N; s++) differs |= (m->pads[p][s] == t) != (km_pad_default(s) == t);
        if (!differs) continue;
        KM_PUT(" P%d.%s=", p + 1, km_targets[t].name);
        int k = km_entry(m, p, t, ",", len < n ? out + len : NULL, len < n ? n - len : 0); len += (size_t)(k > 0 ? k : 0);
    }
    #undef KM_PUT
    return (int)len;
}

// One view of the map, as the panels show it: the keyboard and the mouse (KM_DEV_KEYBOARD, player 1's) or one player's controller (KM_DEV_CONTROLLER). km_view_inputs: the
// view's inputs of target as slots, their count, at most max in out; km_view_clear: the target loses them; km_view_bind: the input presses target in the view, which keeps
// its other inputs there only with add; returns the target the input had before if another, -1 none, -2 refused (it cannot drive the target)
enum { KM_DEV_KEYBOARD, KM_DEV_CONTROLLER };   // a view's device, and a preset's
static inline int km_view_inputs(const keymap *m, int device, int player, int target, int *out, int max) {
    int n = 0;
    if (device == KM_DEV_CONTROLLER) { for (int s = 0; s < PM_N; s++) if (m->pads[player][s] == target && n < max) out[n++] = KM_PAD + s; return n; }
    for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target && n < max) out[n++] = c;
    for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target && n < max) out[n++] = KM_MAXIS + d;
    return n;
}
static inline void km_view_clear(keymap *m, int device, int player, int target) {
    if (device == KM_DEV_CONTROLLER) km_clear(m, player, target, KM_CLASS_PAD); else { km_clear(m, 0, target, KM_CLASS_KEY); km_clear(m, 0, target, KM_CLASS_MOUSE); }
}
static inline int km_view_bind(keymap *m, int device, int player, int target, int slot, int add) {
    int p = device == KM_DEV_CONTROLLER ? player : 0;
    if (!km_fits(target, slot) || !km_cell(m, p, slot) || (device == KM_DEV_CONTROLLER) != (km_class(slot) == KM_CLASS_PAD)) return -2;
    int was = km_get(m, p, slot); was = was != KM_NONE && was != target ? was : -1;
    if (!add) km_view_clear(m, device, p, target);
    km_bind(m, p, target, slot); return was;
}

static inline int km_mods_held(const km_state *st, int mods) {   // the modifiers held: the event's flags (mods, KM_MOD_*; a modifier pressed before the window had the keyboard) and the keys seen down
    return mods | (st->down[56] || st->down[60] ? KM_MOD_SHIFT : 0) | (st->down[59] || st->down[62] ? KM_MOD_CTRL : 0) | (st->down[58] || st->down[61] ? KM_MOD_OPT : 0);
}
static inline int km_layer(int mods) { return mods & KM_MOD_SHIFT ? KM_SHIFT : mods & KM_MOD_CTRL ? KM_CTRL : mods & KM_MOD_OPT ? KM_OPT : KM_PLAIN; }   // a chord's layer, as the panels bind it
// The input a key pressed with mods held is: a bound chord of a modifier held (Shift's, then Control's, then Option's), else the key's own
static inline int km_resolve(const keymap *m, int code, int mods) {
    if (!km_is_modifier(code)) {
        static const int layer[3] = {KM_SHIFT, KM_CTRL, KM_OPT};
        for (int i = 0; i < 3; i++) if (mods & 1 << i && m->key[layer[i] * KM_KEYS + code] != KM_NONE) return layer[i] * KM_KEYS + code;
    }
    return code;
}
// A key went down or up; mods: the event's modifier flags (KM_MOD_*). Returns whether the key is one the game takes (a key repeat changes nothing)
static inline int km_key(const keymap *m, km_state *st, int code, int down, int mods) {
    if (code < 0 || code >= KM_KEYS) return 0;
    st->down[code] = (uint8_t)!!down;
    if (!down) {
        if (!st->pressed[code]) return m->key[code] != KM_NONE;
        int t = st->pressed[code] - 1; st->pressed[code] = 0;
        if (st->held[t]) st->held[t]--;
        return 1;
    }
    if (st->pressed[code]) return 1;
    int t = m->key[km_resolve(m, code, km_mods_held(st, mods))]; if (t == KM_NONE) return 0;
    st->pressed[code] = (uint8_t)(t + 1); st->held[t]++;
    return 1;
}
static inline int km_held(const km_state *st, int t) { return st->held[t] != 0; }
static inline uint64_t km_buttons(const km_state *st) {   // NpadButton bits, and the shake (PM_SHAKE); the mouse's presses too
    uint64_t b = st->mbtn; for (int t = 0; t < KM_N; t++) if (st->held[t]) b |= km_press_bits(t);
    return b;
}
static inline void km_sticks(const km_state *st, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {   // each direction full over, opposite keys cancel; the mouse's sticks where they are over further
    *lx = (km_held(st, KM_LRIGHT) - km_held(st, KM_LLEFT)) * PM_MAX; *ly = (km_held(st, KM_LUP) - km_held(st, KM_LDOWN)) * PM_MAX;
    *rx = (km_held(st, KM_RRIGHT) - km_held(st, KM_RLEFT)) * PM_MAX; *ry = (km_held(st, KM_RUP) - km_held(st, KM_RDOWN)) * PM_MAX;
    if (abs(st->mrx) > abs(*rx)) *rx = st->mrx;
    if (abs(st->mry) > abs(*ry)) *ry = st->mry;
    if (abs(st->mlx) > abs(*lx)) *lx = st->mlx;
    if (abs(st->mly) > abs(*ly)) *ly = st->mly;
}
static inline void km_release_all(km_state *st) { memset(st, 0, sizeof *st); }
static inline int km_holds_any(const km_state *st) { for (int t = 0; t < KM_N; t++) if (st->held[t]) return 1; return 0; }   // a key holds a target

// DM_PAD_MAP
enum {
    IM_BUTTONS = 16,
    IM_LUP = 16, IM_LDOWN, IM_LLEFT, IM_LRIGHT,
    IM_RUP, IM_RDOWN, IM_RLEFT, IM_RRIGHT,
    IM_SL, IM_SR, IM_SHAKE,
    IM_N
};
enum { IM_PAD_GL = IM_BUTTONS, IM_PAD_GR, IM_PAD_N };   // source-only controller back buttons (DM_BTN_GL / DM_BTN_GR), unassigned (-1) by default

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

// flagsChanged of a modifier key: whether that key is down now, from the event's device-dependent flags (IOKit's NX_DEVICE*KEYMASK),
// which tell left from right, falling back to the device-independent modifier flag when neither side bit is set (synthetic/remapped events).
static inline int key_modifier_down(unsigned code, unsigned long flags) {
    switch (code) {
        case 56: return (flags & (0x2ul | 0x4ul)) ? (flags & 0x2ul) != 0 : (flags & 0x20000ul) != 0;        // left Shift
        case 60: return (flags & (0x2ul | 0x4ul)) ? (flags & 0x4ul) != 0 : (flags & 0x20000ul) != 0;        // right Shift
        case 59: return (flags & (0x1ul | 0x2000ul)) ? (flags & 0x1ul) != 0 : (flags & 0x40000ul) != 0;     // left Control
        case 62: return (flags & (0x1ul | 0x2000ul)) ? (flags & 0x2000ul) != 0 : (flags & 0x40000ul) != 0;  // right Control
        case 58: return (flags & (0x20ul | 0x40ul)) ? (flags & 0x20ul) != 0 : (flags & 0x80000ul) != 0;     // left Option
        case 61: return (flags & (0x20ul | 0x40ul)) ? (flags & 0x40ul) != 0 : (flags & 0x80000ul) != 0;     // right Option
    }
    return 0;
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


static inline int im_pad_one(void *ctx, int f, const char *v, size_t n) {
    pad_map *m = (pad_map *)ctx;
    if (n == 4 && !strncasecmp(v, "none", 4)) { m->to[f] = -1; return 1; }
    int t = im_name(v, n);
    if (t < 0 || t >= IM_BUTTONS) return 0;
    m->to[f] = (int8_t)t;
    return 1;
}

static inline int pad_map_parse(pad_map *m, const char *spec) { return im_parse(spec, im_pad_source, im_pad_one, m, 1); }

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

// 1 when spec is a non-empty DM_KEYMAP (pad = 0) or DM_PAD_MAP (pad = 1) value that the host accepts whole; pure and silent (the launcher's check of saved choices)
static inline int input_map_valid(const char *spec, int pad) {
    if (!spec || !*spec) return 0;
    if (pad) { pad_map m; pad_map_default(&m); return !im_parse(spec, im_pad_source, im_pad_one, &m, 0); }
    keymap k; return !km_parse(&k, spec, NULL, 0);
}
