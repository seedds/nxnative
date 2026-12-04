// The Mac keyboard and mouse as player 1's controller (DM_KBD_PLAYER=separate: a player of their own, joined at the first key the game takes; each: kbd_hid_mac.h reads every
// keyboard as a player of its own, and the mouse stays player 1's), and the controllers' remap, through the controls (input_map.h: DM_KEYMAP over the default, the settings window's saved
// choice), their in-game panel (keymap_panel_mac.h) and mouse movement (mouselook_mac.h: its directions on the sticks, the motion controls or buttons, once a click captures
// the pointer); each player's controller inputs go to the host through the map of the controller that player is (kb_pad_sync). Included by front_mac.m after the
// controller applet's prompt state (g_cp): its key monitor hands every key of the game window that is no menu shortcut to kb_key; kb_start (after pads_start) reads DM_KEYMAP,
// adds Window › Controller Mapping… (⌘⇧K) and watches what that monitor does not: the Shift, Control and Option keys, which macOS reports as flagsChanged, not as key downs and ups,
// and the mouse; keys_release lets go of everything the keyboard and mouse hold, and of a captured pointer, wherever front_mac.m lets its input go (focus lost, the
// controller applet's prompt, the text box).
#pragma once
#import <Cocoa/Cocoa.h>
#include "input_map.h"

static keymap g_km;      // the controls (DM_KEYMAP over the default, read in kb_start)
static km_state g_ks;    // the keys held and what each pressed (a key goes back up as it went down, whatever Shift does meanwhile)
static void kb_push(void) {   // separate: to the keyboard's player once it has joined (front_mac.m g_kbd_slot), else ORed with player 1's controller
    int32_t lx, ly, rx, ry; km_sticks(&g_ks, &lx, &ly, &rx, &ry);
    if (!g_kbd_sep) dm_input_set(km_buttons(&g_ks), lx, ly, rx, ry);
    else if (g_kbd_slot >= 0) dm_kbd_set_player(g_kbd_slot, km_buttons(&g_ks), lx, ly, rx, ry);
}
static void kb_on_key(unsigned short c, int down, int mods);
static int kb_mods(NSEventModifierFlags f) {   // an event's Shift, Control and Option as km_key's mods
    return (f & NSEventModifierFlagShift ? KM_MOD_SHIFT : 0) | (f & NSEventModifierFlagControl ? KM_MOD_CTRL : 0) | (f & NSEventModifierFlagOption ? KM_MOD_OPT : 0);
}
static const char *pad_player_name(int p);   // front_mac.m: the name of the controller that is player p, NULL for none (or every controller player 1's, DM_PAD_MERGE)
static int kp_click(NSEvent *e);   // keymap_panel_mac.h: what a mouse press is while the panel waits for a key (then it is that input, not the game's)
static void kb_map_changed(void);   // the panel changed g_km
#include "mouselook_mac.h"      // the two use the map, the state, kb_push and kb_on_key; the panel lets the pointer go (ml_release)
#include "keymap_panel_mac.h"
// The map's controller inputs to the host (hle_hid.c dm_pad_map_set): each player's, the map of the controller that is that player (its own, else the default), at the
// start, after each change in the panel and whenever the players change (front_mac.m pads_players)
static void kb_pad_sync(void) { for (int p = 0; p < DM_PLAYERS; p++) dm_pad_map_set(p, g_km.pads[km_pad_find(&g_km, pad_player_name(p))]); }
static void keys_release(void) { ml_release(); kp_forget(); km_release_all(&g_ks); kb_push(); kbd_hid_release(); }
static void kb_map_changed(void) { keys_release(); kb_pad_sync(); }   // the panel changed the map: no key stays down under its old target, the controllers follow

// A key went down or up (a modifier key too: flagsChanged); mods: the modifiers held as it went down (KM_MOD_*). With a modifier held a key is its chord's target when
// the chord is bound (Shift + ↑ the right stick by default), until it is released
static void kb_on_key(unsigned short c, int down, int mods) {
    if (!g_in.kbd_on) return;
    if (cp_blocks_input(g_cp.phase)) {   // the prompt has the keyboard: Return or the key of A is done, Escape or the key of B closes it, no key reaches the game
        int t = c < KM_KEYS ? g_km.key[c] : KM_NONE;
        if (down && g_cp.phase == CP_OPEN) {   // separate: a key the game takes joins the keyboard first (its player counts for the prompt)
            if (c == 53) g_cp_cancel = 1;
            else if (c == 36) g_cp_confirm = 1;
            else if (g_kbd_sep && g_kbd_slot < 0 && t != KM_NONE) g_kbd_slot = kbd_slot_join(&g_kbd_owner, "keyboard");
            else if (t == KM_B) g_cp_cancel = 1;
            else if (t == KM_A) g_cp_confirm = 1;
            cp_poll();
        }
        return;
    }
    if (kp_take_key(c, down, mods)) return;   // the Controller Mapping panel waits for a key
    if (c < KM_MOUSE && kbd_hid_active()) return;   // each: every keyboard is read on its own (kbd_hid_mac.h); the mouse's buttons stay here
    int took = km_key(&g_km, &g_ks, c, down, mods);   // a key the game takes
    if (g_kbd_sep && g_kbd_slot < 0 && (!kbd_hid_should_join(down, km_holds_any(&g_ks)) || (g_kbd_slot = kbd_slot_join(&g_kbd_owner, "keyboard")) < 0)) return;
    if (took && down) cursor_hide_for_input();
    kb_push();
}
static int kb_modifier_down(NSEvent *e) {   // flagsChanged of a Shift, Control or Option key: whether that very key is down now (the device-dependent bits of NX_DEVICE*KEYMASK)
    NSUInteger f = e.modifierFlags;
    switch (e.keyCode) {
        case 56: return (f & 0x2) != 0;   case 60: return (f & 0x4) != 0;     // left, right Shift
        case 59: return (f & 0x1) != 0;   case 62: return (f & 0x2000) != 0;  // left, right Control
        case 58: return (f & 0x20) != 0;  case 61: return (f & 0x40) != 0;    // left, right Option
    }
    return 0;
}

// front_mac.m's key monitor: a key down or up of the game window that is no menu shortcut. Esc while the pointer is captured lets it go
static void kb_key(NSEvent *e) {
    if (ml_event(e) == 1) return;
    if (!e.isARepeat) kb_on_key(e.keyCode, e.type == NSEventTypeKeyDown, kb_mods(e.modifierFlags));
}

static void kb_start(NSWindow *win) {
    (void)kp_fixed();   // fixed or not: as the game started
    const char *e = getenv("DM_KEYMAP"); char err[512];
    if (!e || !*e) km_default(&g_km);
    else {
        if (km_parse(&g_km, e, err, sizeof err)) LOG("[RED] front end: DM_KEYMAP: skipped %s", err);
        static char map[KM_FORMAT_MAX]; km_format(&g_km, map, sizeof map);
        LOG("front end: controls (DM_KEYMAP): %s", map);
    }
    const char *pm = getenv("DM_PAD_MAP");   // what the buttons of a controller without a map of its own press: map 0 (input_map.h)
    if (pm && *pm) { int bad = pad_map_parse(g_km.pads[0], pm); LOG("front end: controller buttons from DM_PAD_MAP (%s)%s", pm, bad ? ", malformed entries left out" : ""); }
    kb_pad_sync();
    NSMenu *wm = [NSApp.mainMenu itemWithTitle:@"Window"].submenu;   // Window › Controller Mapping… (⌘⇧K)
    NSMenuItem *it = [wm addItemWithTitle:@"Controller Mapping…" action:@selector(show:) keyEquivalent:@"k"];
    it.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagShift; it.target = g_kp = [DmKeymapPanel new];
    // Shift, Control and Option: a key of the map only when bound (km_is_modifier); the event goes on either way (menus track modifiers). The mouse: mouselook_mac.h
    [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskFlagsChanged | ML_EVENTS handler:^NSEvent *(NSEvent *ev) {
        if (ev.type == NSEventTypeFlagsChanged) {
            if (ev.window == win && km_is_modifier(ev.keyCode)) kb_on_key(ev.keyCode, kb_modifier_down(ev), 0);
            return ev;
        }
        return ml_event(ev) == 1 ? nil : ev;
    }];
}
