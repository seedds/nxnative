// Mac input focus routing policy (front_mac.m, GitHub issue #3206).
// Keyboard and mouse input reach the game only while the game window is key, not minimized, and not behind an in-app modal dialog.
// Controllers follow the same rule by default (GitHub issue #128: release everything on focus loss so nothing stays pressed).
// With DM_PAD_BACKGROUND=1, controllers stay active, GameController monitors background events when the window loses key focus
// (so button-up events continue to arrive while another app is active), and guest focus stays InFocus by default unless DM_FOCUS_KEEP=0,
// while minimizing or opening an in-app modal dialog still releases controllers immediately and stops background GameController monitoring.
#pragma once
#include <stdlib.h>

typedef struct {
    int pad_bg;        // DM_PAD_BACKGROUND=1: keep controllers active out of focus
    int key;           // game window is key
    int miniaturized;  // game window is minimized
    int modal;         // in-app modal dialog (user select / text input) is open
    int kbd_on;        // derived: keyboard and mouse reach the game
    int pad_on;        // derived: controllers reach the game
    int gc_bg;         // derived: GCController.shouldMonitorBackgroundEvents
} front_mac_input;

typedef struct {
    int kbd_release;   // release held keyboard keys and mouse touch
    int pad_release;   // release held controller buttons/sticks and pause HID/BLE motion
    int pad_resume;    // resume HID/BLE motion and reread current controller state
    int gc_bg_changed; // GCController.shouldMonitorBackgroundEvents changed (new value in state->gc_bg)
} front_mac_input_diff;

static inline int front_mac_pad_background(const char *env) {
    return env && atoi(env) != 0;
}

static inline int front_mac_keep_focus(const char *setting, const char *keys, const char *ctl, int pad_bg) {
    if (setting) return atoi(setting) != 0;
    return (keys && *keys) || (ctl && *ctl) || pad_bg != 0;
}

static inline void front_mac_input_init(front_mac_input *s, int pad_bg, int key, int miniaturized) {
    s->pad_bg = pad_bg ? 1 : 0;
    s->key = key ? 1 : 0;
    s->miniaturized = miniaturized ? 1 : 0;
    s->modal = 0;
    s->kbd_on = s->key && !s->miniaturized;
    s->pad_on = !s->miniaturized && (s->key || s->pad_bg);
    s->gc_bg = s->pad_bg && s->pad_on;
}

static inline front_mac_input_diff front_mac_input_sync(front_mac_input *s, int key, int miniaturized, int modal) {
    int old_kbd = s->kbd_on, old_pad = s->pad_on, old_gc_bg = s->gc_bg;
    s->key = key ? 1 : 0;
    s->miniaturized = miniaturized ? 1 : 0;
    s->modal = modal ? 1 : 0;
    s->kbd_on = s->key && !s->miniaturized && !s->modal;
    s->pad_on = !s->miniaturized && !s->modal && (s->key || s->pad_bg);
    s->gc_bg = s->pad_bg && s->pad_on;
    front_mac_input_diff d = {
        .kbd_release = old_kbd && !s->kbd_on,
        .pad_release = old_pad && !s->pad_on,
        .pad_resume = !old_pad && s->pad_on,
        .gc_bg_changed = old_gc_bg != s->gc_bg,
    };
    return d;
}

// Horizon FocusState (1 InFocus, 2 OutOfFocus, 3 Background) from Mac window, modal, and Home quit prompt state.
// An in-app modal dialog takes key focus from the game window without changing FocusState (the applet layer owns g_seen);
// deminiaturizing while a modal is open still leaves Background (3 -> 2).
static inline int front_mac_focus_state(const front_mac_input *s, int focus_keep, int hq_prompt, int current) {
    if (s->miniaturized) return 3;
    if (hq_prompt) return 2;
    if (s->key || focus_keep) return 1;
    return s->modal && current == 1 ? 1 : 2;
}

static inline int front_mac_pause_on_focus_loss(const char *env, int focus_keep) {
    return !focus_keep && env && atoi(env) != 0;
}

// Minimizing alone keeps the silent audio sink running. The optional focus pause stops it too.
// While waiting for the game to leave an exit-request handling section (dm_oe_request_exit), neither hold may park it.
enum { FRONT_MAC_WINDOW_RUNNING, FRONT_MAC_WINDOW_MINIMIZED, FRONT_MAC_WINDOW_PAUSED };
static inline int front_mac_window_hold(int pause_unfocused, int key, int minimized, int modal, int exiting) {
    if (exiting) return FRONT_MAC_WINDOW_RUNNING;
    if (pause_unfocused && (minimized || (!key && !modal))) return FRONT_MAC_WINDOW_PAUSED;
    return minimized ? FRONT_MAC_WINDOW_MINIMIZED : FRONT_MAC_WINDOW_RUNNING;
}
