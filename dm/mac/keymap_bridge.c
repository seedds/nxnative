// The controller mapping (input_map.h, keymap_presets.h, keymap_mouse.h) for the settings window: Launcher.swift imports no C header, so it calls these by @_silgen_name. Its own
// file, linked beside launcher.c by pack_app.py, as save_sync.c is, so a test that builds the settings window without launcher.c's main (test_launcher_storage) links it too.
// The window keeps a map as dm_km_size() opaque bytes (a keymap) and reads and changes it one view at a time: the keyboard and the mouse (device KM_DEV_KEYBOARD)
// or a controller map (KM_DEV_CONTROLLER, pad: 0 the default, 1.. a kind of controller's own, dm_km_pad_*). An input is a slot (input_map.h): a key or chord, a mouse button from key code 128, a controller's input from
// dm_km_pad_slot(0), a mouse direction from dm_km_maxis_slot(0)
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "input_map.h"
#include "keymap_mouse.h"
#include "keymap_presets.h"

// The map's shape and names
int dm_km_size(void) { return (int)sizeof(keymap); }
int dm_km_slots(void) { return KM_SLOTS; }
int dm_km_outs(void) { return KM_OUTS; }
int dm_km_groups(void) { return KM_NGROUPS; }
const char *dm_km_group(int g, int *targets, int max, int *n) {   // the sheet's group g (km_groups: the panel's and the preset files' order): its title, its targets (n of them)
    *n = 0; if (g < 0 || g >= KM_NGROUPS) return "";
    for (int i = 0; i < km_groups[g].n && i < max; i++) targets[(*n)++] = km_groups[g].targets[i];
    return km_groups[g].title;
}
const char *dm_km_target_label(int t) { return t >= 0 && t < KM_N ? km_targets[t].label : ""; }
int dm_km_target_motion(int t) { return km_is_motion(t); }   // the target takes mouse movement only
const char *dm_km_out_label(int o) { return o >= 0 && o < KM_OUTS ? km_out_labels[o] : ""; }
const char *dm_km_slot_label(int slot) { static char b[64]; return km_slot_label(slot, b, sizeof b); }   // main thread only: one buffer, read before the next call
int dm_km_slot(int code, int mods) { return km_layer(mods) * KM_KEYS + code; }   // a key pressed with mods (KM_MOD_*: 1 Shift, 2 Control, 4 Option), as the panel binds it
int dm_km_mouse_key(int button) { return button >= 0 && button < KM_MOUSE_N ? KM_MOUSE + button : -1; }   // a mouse button's key code (NSEvent buttonNumber), -1 none
int dm_km_pad_slot(int source) { return source >= 0 && source < PM_N ? KM_PAD + source : -1; }   // a controller's input (pad_map.h pad source)
int dm_km_maxis_slot(int dir) { return dir >= 0 && dir < KM_MAXIS_N ? KM_MAXIS + dir : -1; }   // mouse movement left, up, right, down
int dm_km_bindable(int slot) { return km_slot_bindable(slot); }
int dm_km_fits(int target, int slot) { return km_fits(target, slot); }

// A map: read (DM_KEYMAP over the default; NULL or "": the default), written (km_format); one view's inputs, cleared, bound (input_map.h km_view_*)
int dm_km_read(const char *map, keymap *m) { return km_parse(m, map ? map : "", NULL, 0); }
int dm_km_format_max(void) { return KM_FORMAT_MAX; }
int dm_km_write(const keymap *m, char *out, size_t n) { return km_format(m, out, n); }
int dm_km_inputs(const keymap *m, int device, int pad, int target, int *out, int max) { return km_view_inputs(m, device, pad, target, out, max); }
void dm_km_clear(keymap *m, int device, int pad, int target) { km_view_clear(m, device, pad, target); }
int dm_km_bind(keymap *m, int device, int pad, int target, int slot, int add) { return km_view_bind(m, device, pad, target, slot, add); }
// The controller maps (input_map.h km_pad_*): map i's key ("" past the last: 0 is the default), the one a controller of this name plays by, its own (-1 none), its own made
// (a copy of the default; -1 all used), one dropped
const char *dm_km_pad_name(const keymap *m, int i) { return i >= 0 && i < KM_PADS ? m->pad_name[i] : ""; }
int dm_km_pad_find(const keymap *m, const char *name) { return km_pad_find(m, name); }
int dm_km_pad_own(const keymap *m, const char *name) { return km_pad_own(m, name); }
int dm_km_pad_add(keymap *m, const char *name) { return km_pad_add(m, name, 0); }
void dm_km_pad_remove(keymap *m, int i) { km_pad_remove(m, i); }
const char *dm_km_pad_key(const char *name) { static char k[KM_PAD_NAME]; return km_pad_key(name, k, sizeof k); }   // main thread only: one buffer

// The mouse: on one output (km_mouse_use: -1 none), which output has it (km_mouse_dest: -1 none, -2 another arrangement), whether an output takes any, its Invert Y, sensitivity
void dm_km_mouse_use(keymap *m, int out) { km_mouse_use(m, out); }
int dm_km_mouse_dest(const keymap *m) { return km_mouse_dest(m); }
int dm_km_mouse_moves(const keymap *m, int out) { return km_mouse_moves(m, out); }
int dm_km_mouse_inverted(const keymap *m, int out) { return km_mouse_inverted(m, out); }
void dm_km_mouse_invert(keymap *m, int out, int on) { km_mouse_invert(m, out, on); }
float dm_km_speed(const keymap *m, int o) { return o >= 0 && o < KM_OUTS ? m->mouse_speed[o] : 0; }
void dm_km_set_speed(keymap *m, int o, float v) { if (o >= 0 && o < KM_OUTS && v > 0 && v <= 10) m->mouse_speed[o] = v; }

// A device's presets (Default and the preset files, keymap_presets.h), as the last dm_km_presets_load found them: their names, one applied to the view, whether the view is
// one, the view saved as one
static km_preset g_presets[KM_MAX_PRESETS]; static int g_npresets;
int dm_km_presets_load(int device) {
    char err[2048]; g_npresets = km_presets_load(g_presets, KM_MAX_PRESETS, device, err, sizeof err);
    if (*err) fprintf(stderr, "[RED] launcher: controller mapping presets: entries skipped: %s\n", err);
    return g_npresets;
}
const char *dm_km_preset_name(int i) { return i >= 0 && i < g_npresets ? g_presets[i].name : ""; }
void dm_km_preset_apply(keymap *m, int i, int device, int pad) { if (i >= 0 && i < g_npresets) km_preset_apply(m, &g_presets[i].map, device, pad); }
int dm_km_preset_is(const keymap *m, int i, int device, int pad) { return i >= 0 && i < g_npresets && km_preset_is(m, &g_presets[i].map, device, pad); }
int dm_km_preset_save(const keymap *m, int device, int pad, const char *name, char *path, size_t n) { return km_preset_save(m, device, pad, name, path, n); }
const char *dm_km_preset_dir(void) { static char d[1024]; return km_preset_dir(d, sizeof d) ? d : ""; }

// The controller test (ControllerTest.swift): what an input presses through the map, as the game gets it. The keyboard as the game holds it (km_state, dm_km_state_size()
// bytes, zeroed to start): a key (or mouse button, 128 on) down or up with mods (KM_MOD_*: 1 Shift, 2 Control, 4 Option), and the buttons and sticks it holds; a controller's state through controller map pad's remap (pad_map.h pm_apply), in place; mouse movement a tick at a time (keymap_mouse.h, as the game's mouse look):
// st is dm_km_mouse_state_size() bytes kept between ticks (zeroed to start), sticks lx, ly, rx, ry, motion tilt, turn rate, yaw; returns whether a direction turns the sensor
int dm_km_state_size(void) { return (int)sizeof(km_state); }
void dm_km_key(const keymap *m, void *st, int code, int down, int mods) { km_key(m, (km_state *)st, code, down, mods); }
uint64_t dm_km_held(const void *st, int32_t *sticks) { const km_state *s = st; km_sticks(s, sticks, sticks + 1, sticks + 2, sticks + 3); return km_buttons(s); }
void dm_km_pad_apply(const keymap *m, int pad, uint64_t *buttons, int32_t *axes) { if (pad >= 0 && pad < KM_PADS) pm_apply(m->pads[pad], buttons, axes); }
int dm_km_mouse_state_size(void) { return (int)sizeof(km_mouse); }
void dm_km_mouse_still(void *st) { km_mouse_still((km_mouse *)st); }
// A tick with the mode shift (keymap_mouse.h km_mouse_tick): st and st2 dm_km_mouse_state_size() bytes each, shifted kept between ticks; as dm_km_mouse_step otherwise
int dm_km_mouse_tick(const keymap *m, void *st, void *st2, int *shifted, uint64_t held, double dx, double dy, double dt, int32_t *sticks, uint64_t *press, double *motion) {
    km_mouse_out o; km_mouse_tick(m, (km_mouse *)st, (km_mouse *)st2, shifted, held, dx, dy, dt, &o);
    memcpy(sticks, o.sticks, sizeof o.sticks); *press = o.press; motion[0] = o.tilt; motion[1] = o.turn_rate; motion[2] = o.yaw;
    return o.motion;
}
// The trackpad's mode (KM_TP_STICK 0, KM_TP_SWIPE 1) and the mode shift's button (a target, -1 none)
int dm_km_trackpad(const keymap *m) { return m->tp_mode; }
void dm_km_set_trackpad(keymap *m, int mode) { m->tp_mode = mode == KM_TP_SWIPE ? KM_TP_SWIPE : KM_TP_STICK; }
int dm_km_motion_hold(const keymap *m) { return m->motion_hold == KM_NONE ? -1 : m->motion_hold; }
void dm_km_set_motion_hold(keymap *m, int t) { m->motion_hold = t >= 0 && t < KM_N && km_press_bits(t) ? (uint8_t)t : KM_NONE; }
// The trackpad's finger as the game follows it (keymap_mouse.h km_tp), for the controller test: st is dm_km_tp_size() bytes, dm_km_tp_init'ed
int dm_km_tp_size(void) { return (int)sizeof(km_tp); }
void dm_km_tp_init(void *st, int stick, int edge) { km_tp_init((km_tp *)st, stick, edge); }
void dm_km_tp_key(void *st, double now) { km_tp_key((km_tp *)st, now); }
int dm_km_tp_touch(void *st, int fresh, double x, double y, double nx, double ny, double now) { return km_tp_touch((km_tp *)st, fresh, x, y, nx, ny, now); }
int dm_km_tp_end(void *st, double now) { return km_tp_end((km_tp *)st, now); }
int dm_km_tp_tick(void *st, double *dx, double *dy, double dt, double now) { return km_tp_tick((km_tp *)st, dx, dy, dt, now); }
void dm_km_tp_sticks(const keymap *m, const void *st, int32_t *sticks) { km_tp_sticks(m, (const km_tp *)st, sticks); }
int dm_km_mouse_step(const keymap *m, void *st, double dx, double dy, double dt, int32_t *sticks, uint64_t *press, double *motion) {
    km_mouse_out o; km_mouse_step(m, (km_mouse *)st, dx, dy, dt, &o);
    memcpy(sticks, o.sticks, sizeof o.sticks); *press = o.press; motion[0] = o.tilt; motion[1] = o.turn_rate; motion[2] = o.yaw;
    return o.motion;
}
