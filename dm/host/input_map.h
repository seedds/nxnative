// Controls, one parser for the Mac host (front_mac.m, keyboard_mac.h), the launcher (launcher.c's check of saved choices), the settings window (keymap_bridge.c)
// and, for DM_PAD_MAP, the iOS front end (DmGamepad.m); pure C, so tests/t_input_map.c checks it without AppKit, UIKit or controllers.
//
// The Mac controller mapping (DM_KEYMAP): one map from input to target. An input is a key, a chord of Shift, Control or Option (either side) and a key (shift+up, ctrl+j, opt+1),
// a mouse button, a direction of mouse movement (mouse:left, mouse:up, mouse:right, mouse:down) or a controller's input (pad:a, pad:rup: named for what the default mapping
// makes of it, pad_map.h, so pad:b is the bottom face button on any pad). A target (pad_map.h KM_*) is a button, a stick's direction, the shake or a motion turn. An input
// presses one target, a target may have several inputs. The keyboard and the mouse have one map, whichever player they are (keyboard_mac.h kb_on_key; mouselook_mac.h once a
// click captures the pointer; kbd_hid_mac.h for each keyboard of its own). A controller plays by the default mapping (every input as itself), or a kind of controller by a map
// of its own, by its name (a controller map: the front end gives each player the map of the controller it is, hle_hid.c dm_pad_map_set). Across kinds: a key or a button pushes a stick fully, a stick past half presses a
// button, the mouse's speed is a stick's deflection (keymap_mouse.h), a motion turn's rate or, fast enough, a press. The motion turns take mouse movement only. A key pressed
// with a modifier held is the chord's when the chord is bound, else the key's own. Keys are macOS virtual key codes, so a key's place (the US layout's names).
// DM_KEYMAP is a list of [<controller>.]<TARGET>=<input>[,<input>...] separated by spaces, ';' or new lines, applied in order over the default map (KM_DEFAULT): an entry takes its
// inputs from whatever had them, and replaces the target's inputs of the kinds it names (keys and mouse buttons; mouse:; pad:), so A=space keeps A's controller button;
// none (or nothing after =) is no key, mouse:none no mouse movement, pad:none no controller input. <controller>. names a kind of controller's own map, by its name as a key
// (km_pad_key: xbox-wireless-controller. for the Xbox Wireless Controller), whose entries name controller inputs only; it starts as the default (every input as itself).
// A controller input without it is left out (the form before controller maps wrote them: A=j,pad:a).
// Targets: A B X Y LS RS (stick presses) L R ZL ZR PLUS MINUS DLEFT DUP DRIGHT DDOWN SHAKE LLEFT LUP LRIGHT LDOWN RLEFT RUP RRIGHT RDOWN TURNLEFT TILTUP TURNRIGHT TILTDOWN
// SL SR (a single Joy-Con's rail buttons),
// any case. Keys: km_keys' names or #<code>, shift+, ctrl+ or opt+ before one for a chord (control+, option+, alt+ read too; a modifier key itself takes none); ⌘, Caps Lock
// and fn are never bound (⌘ is the menus'). MOUSERSTICKSPEED, MOUSELSTICKSPEED, MOUSEMOTIONSPEED (default 1, keymap_mouse.h) scale the mouse on each;
// TRACKPAD=stick (the default: a finger holds a stick by where it is) or swipe (by its speed, as a mouse); MOTIONHOLD=<button> (default none): while that button is held,
// the mouse and the trackpad turn the motion controls instead (a game's motion aiming, held with its aiming button). PR #386's form reads
// too (NX2Apple ships it): <name>=<key code>,<name>=<key code>,… with its names (Plus, Minus, Left Up Right Down for the D-pad, LUp … RRight, Shake): a token of several
// entries separated by ',' takes its numbers as key codes. The default map is the Mac's fixed layout of before (WASD, the arrows the D-pad, Shift + the arrows the right
// stick, Space shakes, [ ] SL SR), every controller input as itself and no mouse movement. Pure, so tests/t_keymap.c checks it without a window.
//
// DM_PAD_MAP=<name>=<name>,... remaps the 16 standard buttons of every controller without a map of its own (the keymap's map 0; a controller map replaces it), with the
// controller maps in hle_hid.c, and assigns the Switch 2 GL / GR back buttons (Pro Controller 2, Joy-Con 2 charging grip; pad sources PM_GL / PM_GR): "none" drops a
// button, unnamed standard buttons keep their default, GL and GR are inputs only and stay unassigned until named, other high bits (rail buttons, DM_BTN_SHAKE) pass
// through unchanged. In the host a malformed entry is logged with [RED] and skipped while valid entries still apply; input_map_valid() runs the same parsers silently so
// the Mac launcher only applies saved choices the host accepts whole. The iOS front end (DmGamepad.m) applies it itself, as a pad_map.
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
#define KM_PADS 8        // controller maps: 0 every controller's without its own (each input as itself; in the game DM_PAD_MAP's), then up to 7 kinds of controller's own
#define KM_PAD_NAME 48   // a controller map's key (km_pad_key), with its NUL
// An input as one number (a slot), as the panels, the bridge and the names use it: a key, layer * KM_KEYS + key code; then a controller's input, KM_PAD + pad source; then
// a mouse direction, KM_MAXIS + direction. A controller's input is a controller map's: every call taking one names the map (pad: 0 the default)
#define KM_KEY_SLOTS (KM_LAYERS * KM_KEYS)
#define KM_PAD KM_KEY_SLOTS
#define KM_MAXIS (KM_PAD + PM_N)
#define KM_SLOTS (KM_MAXIS + KM_MAXIS_N)
enum { KM_CLASS_KEY, KM_CLASS_MOUSE, KM_CLASS_PAD };   // an input's kind (km_class)
enum { KM_OUT_RSTICK, KM_OUT_LSTICK, KM_OUT_MOTION, KM_OUTS };   // what mouse movement moves, each with its sensitivity

// Each input's target, or KM_NONE: key[key slot], mouse[direction], pads[controller map][pad source]; pad_name[map] its key ("" for the default, and for a map not
// used: the maps used come first); mouse_speed[KM_OUT_*]
// tp_mode: how a trackpad moves the sticks the mouse drives (KM_TP_STICK: a finger holds them by where it is, keymap_mouse.h km_touch_sticks; KM_TP_SWIPE: by its speed, as a
// mouse); motion_hold: the button (a target with km_press_bits) whose holding turns the mouse and the trackpad to the motion controls (km_mouse_tick), KM_NONE none
enum { KM_TP_STICK, KM_TP_SWIPE };
typedef struct { uint8_t key[KM_KEY_SLOTS], mouse[KM_MAXIS_N], pads[KM_PADS][PM_N]; char pad_name[KM_PADS][KM_PAD_NAME]; float mouse_speed[KM_OUTS]; uint8_t tp_mode, motion_hold; } keymap;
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
                                               "lleft", "lup", "lright", "ldown", "rleft", "rup", "rright", "rdown", "gl", "gr"};
static const char *const km_pad_labels[PM_N] = {"Pad A (right)", "Pad B (bottom)", "Pad X (top)", "Pad Y (left)", "Pad left stick press", "Pad right stick press", "Pad L", "Pad R",
                                                "Pad ZL", "Pad ZR", "Pad +", "Pad \xE2\x88\x92", "Pad D-pad \xE2\x86\x90", "Pad D-pad \xE2\x86\x91", "Pad D-pad \xE2\x86\x92", "Pad D-pad \xE2\x86\x93",
                                                "Pad left stick \xE2\x86\x90", "Pad left stick \xE2\x86\x91", "Pad left stick \xE2\x86\x92", "Pad left stick \xE2\x86\x93",
                                                "Pad right stick \xE2\x86\x90", "Pad right stick \xE2\x86\x91", "Pad right stick \xE2\x86\x92", "Pad right stick \xE2\x86\x93",
                                                "Pad GL (back)", "Pad GR (back)"};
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
// A controller's name as a controller map's key: lower case letters and digits, '-' between words ("Xbox Wireless Controller": xbox-wireless-controller); "" for none
static inline const char *km_pad_key(const char *name, char *out, size_t n) {
    size_t k = 0; if (!n) return out;
    for (const char *c = name ? name : ""; *c && k + 1 < n; c++) {
        char ch = *c >= 'A' && *c <= 'Z' ? (char)(*c - 'A' + 'a') : *c;
        if ((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9')) out[k++] = ch; else if (k && out[k - 1] != '-') out[k++] = '-';
    }
    while (k && out[k - 1] == '-') k--;
    out[k] = 0; return out;
}
// The controller maps: the one a controller of this name (or key) plays by, its own or else the default (0); the map of its own, -1 none; its own map, made (a copy of map 0,
// the default) when it has none, -1 when all KM_PADS are used; one map dropped (its controllers play by the default again)
static inline int km_pad_own(const keymap *m, const char *name) {
    char k[KM_PAD_NAME]; km_pad_key(name, k, sizeof k);
    for (int i = 1; *k && i < KM_PADS; i++) if (!strcmp(m->pad_name[i], k)) return i;
    return -1;
}
static inline int km_pad_find(const keymap *m, const char *name) { int i = km_pad_own(m, name); return i < 0 ? 0 : i; }
static inline int km_pad_add(keymap *m, const char *name, int fresh) {
    char k[KM_PAD_NAME]; km_pad_key(name, k, sizeof k);
    if (!*k) return -1;
    int i = km_pad_own(m, k); if (i >= 0) return i;
    for (i = 1; i < KM_PADS; i++) if (!m->pad_name[i][0]) {
        memset(m->pad_name[i], 0, KM_PAD_NAME); memcpy(m->pad_name[i], k, strlen(k));
        if (fresh) pm_identity(m->pads[i]); else memcpy(m->pads[i], m->pads[0], PM_N);
        return i;
    }
    return -1;
}
static inline void km_pad_remove(keymap *m, int i) {
    if (i < 1 || i >= KM_PADS) return;
    for (; i + 1 < KM_PADS; i++) { memcpy(m->pads[i], m->pads[i + 1], PM_N); memcpy(m->pad_name[i], m->pad_name[i + 1], KM_PAD_NAME); }
    pm_identity(m->pads[KM_PADS - 1]); memset(m->pad_name[KM_PADS - 1], 0, KM_PAD_NAME);
}
// The cell an input's target is kept in (a controller's input: controller map pad's), NULL for no input
static inline uint8_t *km_cell(keymap *m, int pad, int slot) {
    if (slot < 0 || slot >= KM_SLOTS) return NULL;
    if (slot < KM_PAD) return &m->key[slot];
    if (slot < KM_MAXIS) return pad >= 0 && pad < KM_PADS ? &m->pads[pad][slot - KM_PAD] : NULL;
    return &m->mouse[slot - KM_MAXIS];
}
static inline int km_get(const keymap *m, int pad, int slot) { const uint8_t *c = km_cell((keymap *)m, pad, slot); return c ? *c : KM_NONE; }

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

// The target's inputs of a kind (KM_CLASS_PAD: controller map pad's), cleared; whether it has one; the input presses the target, taken from whatever had it
static inline void km_clear(keymap *m, int pad, int target, int cls) {
    if (cls == KM_CLASS_KEY) { for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target) m->key[c] = KM_NONE; }
    else if (cls == KM_CLASS_MOUSE) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target) m->mouse[d] = KM_NONE; }
    else if (pad >= 0 && pad < KM_PADS) for (int s = 0; s < PM_N; s++) if (m->pads[pad][s] == target) m->pads[pad][s] = KM_NONE;
}
static inline int km_has(const keymap *m, int pad, int target, int cls) {
    if (cls == KM_CLASS_KEY) { for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target) return 1; return 0; }
    if (cls == KM_CLASS_MOUSE) { for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target) return 1; return 0; }
    for (int s = 0; s < PM_N; s++) if (m->pads[pad][s] == target) return 1;
    return 0;
}
static inline int km_bind(keymap *m, int pad, int target, int slot) {   // 0: it cannot drive the target
    uint8_t *c = km_fits(target, slot) ? km_cell(m, pad, slot) : NULL;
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

// Apply a map's entries over m; returns the number of entries or inputs it skipped, each named in err (may be NULL). bare: a controller input without <controller>. is map
// 0's (a controller preset file's form, keymap_presets.h), else it is left out
static inline int km_apply_in(keymap *m, const char *s, char *err, size_t errn, int bare) {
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
            int pad = 0; const char *dev = NULL;   // <controller>. before a target: that kind of controller's own map
            char *dot = strrchr(ent, '.');
            if (dot) { *dot = 0; dev = ent; ent = dot + 1; }
            int t = km_target(ent), out = km_speed_name(ent);
            if (dev && (pad = km_pad_add(m, dev, 1)) < 0) { KM_ERR("%s.%s: no controller map for '%s' (%d at most)", dev, ent, dev, KM_PADS - 1); continue; }
            if (out >= 0 && !pad) { char *end; double v = strtod(eq + 1, &end);
                if (*end || v <= 0 || v > 10) { KM_ERR("%s=%s is not a speed above 0, up to 10", ent, eq + 1); continue; }
                m->mouse_speed[out] = (float)v; continue; }
            if (!pad && !strcasecmp(ent, "TRACKPAD")) {
                if (!strcasecmp(eq + 1, "stick")) m->tp_mode = KM_TP_STICK; else if (!strcasecmp(eq + 1, "swipe")) m->tp_mode = KM_TP_SWIPE;
                else KM_ERR("TRACKPAD=%s is not stick or swipe", eq + 1);
                continue; }
            if (!pad && !strcasecmp(ent, "MOTIONHOLD")) {
                int h = !eq[1] || !strcasecmp(eq + 1, "none") ? KM_NONE : km_target(eq + 1);
                if (h != KM_NONE && (h < 0 || !km_press_bits(h))) { KM_ERR("MOTIONHOLD=%s is not a button", eq + 1); continue; }
                m->motion_hold = (uint8_t)h; continue; }
            if (t < 0) { KM_ERR("no target '%s'", ent); continue; }
            int codes[KM_SLOTS], nc = 0, kinds = !eq[1] && !pad ? 1 << KM_CLASS_KEY : 0;   // the kinds the entry names, whose inputs it replaces
            for (char *k = eq + 1, *next; k && *k; k = next) {
                next = strchr(k, ','); if (next) *next++ = 0;
                if (!*k) continue;
                if (!strcasecmp(k, "none")) { kinds |= 1 << KM_CLASS_KEY; continue; }
                if (!strcasecmp(k, "pad:none")) { if (pad || bare) kinds |= 1 << KM_CLASS_PAD; continue; }
                if (!strcasecmp(k, "mouse:none")) { kinds |= 1 << KM_CLASS_MOUSE; continue; }
                int digits = strspn(k, "0123456789") == strlen(k), code386 = digits && (legacy || strlen(k) > 1);   // #386's key code: in its list form, or 2+ digits (one digit is the digit key)
                int c = code386 ? km_key_number(k) : km_key_code(k);
                if (c < 0) KM_ERR("no input '%s' for %s", k, km_targets[t].name);
                else if (pad && km_class(c) != KM_CLASS_PAD) KM_ERR("%s.%s: %s is no controller input", m->pad_name[pad], km_targets[t].name, k);
                else if (!km_fits(t, c)) KM_ERR("%s cannot drive %s (the motion turns take mouse movement)", k, km_targets[t].name);
                else if (km_class(c) == KM_CLASS_PAD && !pad && !bare) continue;   // the form before controller maps: every controller's, now the default's
                else { kinds |= 1 << km_class(c); if (nc < KM_SLOTS) codes[nc++] = c; }
            }
            if (pad && !eq[1]) kinds |= 1 << KM_CLASS_PAD;
            for (int cls = 0; cls < 3; cls++) if (kinds >> cls & 1) km_clear(m, pad, t, cls);
            for (int i = 0; i < nc; i++) km_bind(m, pad, t, codes[i]);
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
static inline int km_apply(keymap *m, const char *s, char *err, size_t errn) { return km_apply_in(m, s, err, errn, 0); }
static inline void km_default(keymap *m) {
    memset(m->key, KM_NONE, sizeof m->key); memset(m->mouse, KM_NONE, sizeof m->mouse);
    for (int p = 0; p < KM_PADS; p++) pm_identity(m->pads[p]);
    memset(m->pad_name, 0, sizeof m->pad_name);
    for (int o = 0; o < KM_OUTS; o++) m->mouse_speed[o] = 1;
    m->tp_mode = KM_TP_STICK; m->motion_hold = KM_NONE;
    km_apply(m, KM_DEFAULT, NULL, 0);
}
static inline int km_parse(keymap *m, const char *s, char *err, size_t errn) { km_default(m); return km_apply(m, s, err, errn); }   // DM_KEYMAP over the default map
static inline int km_keys_same(const keymap *a, const keymap *b) {   // the keyboard's and the mouse's part (keys, mouse buttons and directions, sensitivities, the trackpad and the mode shift)
    for (int o = 0; o < KM_OUTS; o++) if (a->mouse_speed[o] != b->mouse_speed[o]) return 0;
    if (a->tp_mode != b->tp_mode || a->motion_hold != b->motion_hold) return 0;
    return !memcmp(a->key, b->key, sizeof a->key) && !memcmp(a->mouse, b->mouse, sizeof a->mouse);
}
static inline int km_same(const keymap *a, const keymap *b) { return km_keys_same(a, b) && !memcmp(a->pads, b->pads, sizeof a->pads) && !memcmp(a->pad_name, b->pad_name, sizeof a->pad_name); }
enum { KM_DEV_KEYBOARD, KM_DEV_CONTROLLER };   // a view's device (km_view_*), a preset's, an entry's (km_entry)

// One target's entry value in a device's part (the keys' and the mouse's, or controller map pad's), as the saved string and the preset files write it: each input by
// name, none / pad:none where the part has none (the map is read over the default: what is not named stays the default's). sep between inputs; returns the length (snprintf's)
static inline int km_entry(const keymap *m, int device, int pad, int t, const char *sep, char *out, size_t n) {
    size_t len = 0; int first = 1; char nm[32];
    #define KM_TOK(s_) do { int k_ = snprintf(len < n ? out + len : NULL, len < n ? n - len : 0, "%s%s", first ? "" : sep, s_); if (k_ > 0) len += (size_t)k_; first = 0; } while (0)
    if (n) *out = 0;
    if (device == KM_DEV_KEYBOARD) {
        // no key but mouse movement: none says it (an entry with nothing after = is no key already)
        if (!km_has(m, 0, t, KM_CLASS_KEY) && !km_is_motion(t) && km_has(m, 0, t, KM_CLASS_MOUSE)) KM_TOK("none");
        for (int c = 0; c < KM_PAD; c++) if (m->key[c] == t) KM_TOK(km_slot_name(c, nm, sizeof nm));
        for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == t) KM_TOK(km_slot_name(KM_MAXIS + d, nm, sizeof nm));
    } else {
        for (int s = 0; s < PM_N; s++) if (m->pads[pad][s] == t) KM_TOK(km_slot_name(KM_PAD + s, nm, sizeof nm));
        if (!km_has(m, pad, t, KM_CLASS_PAD)) KM_TOK("pad:none");
    }
    #undef KM_TOK
    return (int)len;
}
#define KM_FORMAT_MAX 16384   // the full form of any map fits (every input of every target named, every controller map), with its NUL; a preset file too
// The map as the settings window saves it. The keys' and the mouse's part whole, every target and the sensitivities ("A=j B=k ... "), once it differs from the default:
// a key layout is kept as made, so a later default never takes a key from it; then each controller map's targets that differ (xbox-wireless-controller.A=pad:b: a
// controller's default, each input as itself, does not move). "" for the default; a controller map the same as the default is not kept. Returns the length (snprintf's)
static inline int km_format(const keymap *m, char *out, size_t n) {
    size_t len = 0; if (n) *out = 0; keymap d; km_default(&d);
    #define KM_PUT(...) do { int k_ = snprintf(len < n ? out + len : NULL, len < n ? n - len : 0, __VA_ARGS__); if (k_ > 0) len += (size_t)k_; } while (0)
    #define KM_ENTRY(p_, t_) do { int k_ = km_entry(m, p_ ? KM_DEV_CONTROLLER : KM_DEV_KEYBOARD, p_, t_, ",", len < n ? out + len : NULL, len < n ? n - len : 0); len += (size_t)(k_ > 0 ? k_ : 0); } while (0)
    if (!km_keys_same(m, &d)) {
        for (int t = 0; t < KM_N; t++) { KM_PUT("%s%s=", t ? " " : "", km_targets[t].name); KM_ENTRY(0, t); }
        for (int o = 0; o < KM_OUTS; o++) KM_PUT(" MOUSE%sSPEED=%g", km_out_names[o], m->mouse_speed[o]);
        KM_PUT(" TRACKPAD=%s MOTIONHOLD=%s", m->tp_mode == KM_TP_SWIPE ? "swipe" : "stick", m->motion_hold == KM_NONE ? "none" : km_targets[m->motion_hold].name);
    }
    for (int p = 1; p < KM_PADS && m->pad_name[p][0]; p++) for (int t = 0; t < KM_N; t++) {
        int differs = 0; for (int s = 0; s < PM_N; s++) differs |= (m->pads[p][s] == t) != (km_pad_default(s) == t);
        if (differs) { KM_PUT("%s%s.%s=", len ? " " : "", m->pad_name[p], km_targets[t].name); KM_ENTRY(p, t); }
    }
    #undef KM_ENTRY
    #undef KM_PUT
    return (int)len;
}

// One view of the map, as the panels show it: the keyboard and the mouse (KM_DEV_KEYBOARD) or a controller map (KM_DEV_CONTROLLER, pad). km_view_inputs: the
// view's inputs of target as slots, their count, at most max in out; km_view_clear: the target loses them; km_view_bind: the input presses target in the view, which keeps
// its other inputs there only with add; returns the target the input had before if another, -1 none, -2 refused (it cannot drive the target)
static inline int km_view_inputs(const keymap *m, int device, int pad, int target, int *out, int max) {
    int n = 0;
    if (device == KM_DEV_CONTROLLER) { for (int s = 0; s < PM_N; s++) if (m->pads[pad][s] == target && n < max) out[n++] = KM_PAD + s; return n; }
    for (int c = 0; c < KM_PAD; c++) if (m->key[c] == target && n < max) out[n++] = c;
    for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == target && n < max) out[n++] = KM_MAXIS + d;
    return n;
}
static inline void km_view_clear(keymap *m, int device, int pad, int target) {
    if (device == KM_DEV_CONTROLLER) km_clear(m, pad, target, KM_CLASS_PAD); else { km_clear(m, 0, target, KM_CLASS_KEY); km_clear(m, 0, target, KM_CLASS_MOUSE); }
}
static inline int km_view_bind(keymap *m, int device, int pad, int target, int slot, int add) {
    int p = device == KM_DEV_CONTROLLER ? pad : 0;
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

// DM_PAD_MAP as the iOS front end applies it (DmGamepad.m), and the Mac's Switch 2 paths read it (front_mac.m g_padmap, from the keymap's map 0: pm_pad_map)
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

static inline int im_pad_one(void *ctx, int f, const char *v, size_t n) {   // into a pad_map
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

// DM_PAD_MAP into a remap table (pad_map.h: a button's target is its DM_BTN_* bit, GL and GR are the sources PM_GL and PM_GR), over what it holds: the host's is the keymap's
// map 0, every controller's without a map of its own
static inline int im_pm_one(void *ctx, int f, const char *v, size_t n) {
    uint8_t *to = (uint8_t *)ctx; int s = f == IM_PAD_GL ? PM_GL : f == IM_PAD_GR ? PM_GR : f;
    if (n == 4 && !strncasecmp(v, "none", 4)) { to[s] = KM_NONE; return 1; }
    int t = im_name(v, n);
    if (t < 0 || t >= IM_BUTTONS) return 0;
    to[s] = (uint8_t)t;
    return 1;
}
static inline int pm_parse(uint8_t to[PM_N], const char *spec) { return im_parse(spec, im_pad_source, im_pm_one, to, 1); }
// A remap table's buttons and GL / GR as a pad_map (one bound to a stick: none), for the Mac's Switch 2 paths (front_mac.m g_padmap)
static inline void pm_pad_map(const uint8_t to[PM_N], pad_map *m) {
    for (int b = 0; b < IM_BUTTONS; b++) m->to[b] = km_is_button(to[b]) ? (int8_t)to[b] : -1;
    m->to[IM_PAD_GL] = km_is_button(to[PM_GL]) ? (int8_t)to[PM_GL] : -1;
    m->to[IM_PAD_GR] = km_is_button(to[PM_GR]) ? (int8_t)to[PM_GR] : -1;
}

// 1 when spec is a non-empty DM_KEYMAP (pad = 0) or DM_PAD_MAP (pad = 1) value that the host accepts whole; pure and silent (the launcher's check of saved choices)
static inline int input_map_valid(const char *spec, int pad) {
    if (!spec || !*spec) return 0;
    if (pad) { pad_map m; pad_map_default(&m); return !im_parse(spec, im_pad_source, im_pad_one, &m, 0); }
    keymap k; return !km_parse(&k, spec, NULL, 0);
}
