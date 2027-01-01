// Sony's DualShock 3 / Sixaxis (054c:0268) over USB, which GameController does not support: macOS has no driver for it, so the pad is listed as a HID joystick but sends
// nothing (its four lights blink) until the host puts it in operational mode, as the PS3 and Linux's hid-sony do (GET of feature report 0xF2, then 0xF5). Pure, so
// tests/t_pad_ds3.c checks it without a controller; pad_hid_mac.h finds the device and moves the reports.
// Input report 0x01 (49 bytes with its ID): byte 2 Select, L3, R3, Start, Up, Right, Down, Left; byte 3 L2, R2, L1, R1, Triangle, Circle, Cross, Square; byte 4 bit 0 PS;
// bytes 6-9 the sticks (0..255, 128 at rest, Y down); bytes 18 and 19 the analog L2 and R2 (0..255).
// Buttons by position, as front_mac.m maps GameController (right A, bottom B, top X, left Y): Circle is A, Cross B, Triangle X, Square Y (the DualShock has no letters, so
// DM_PAD_LETTERS keeps these positions). Start is Plus, Select Minus, L1 / R1 are L / R, L2 / R2 press ZL / ZR past 25% of their travel (as pad_gip.h and pad_xusb.h).
// The PS button is not a Switch button (a raw HID pad's Home does not quit, pad_hid_mac.h). Output report 0x01 sets the player lights and rumble (pad_ds3_output).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "dm_input.h"
#include "pad_hid.h"

#define PAD_DS3_VID 0x054c
#define PAD_DS3_PID 0x0268
#define PAD_DS3_REPORT 0x01
#define PAD_DS3_REPORT_LEN 49
#define PAD_DS3_OUT_LEN 49          // output report 0x01 as its descriptor declares it, ID included
#define PAD_DS3_TRIGGER_PRESS 63    // > 25% of 255 (>= 64), matching pad_gip.h and pad_xusb.h

static inline int pad_ds3_is(int vid, int pid) { return vid == PAD_DS3_VID && pid == PAD_DS3_PID; }

typedef struct {
    uint64_t buttons;   // Switch buttons (dm_input.h)
    int32_t s[4];       // lx, ly, rx, ry
    uint8_t l2, r2;     // analog triggers
    int ps, heard;
    int analog_seen;    // 1 once any nonzero analog L2 / R2 pressure is seen (avoids digital-bit bounce on official pads)
} pad_ds3;

static float pad_ds3_axis(uint8_t v) { return v >= 128 ? (v - 128) / 127.0f : (v - 128) / 128.0f; }
// One input report. Returns 1 when the input changed (read it), 0 otherwise.
// Before operational mode, the pad sends all-zero reports (sticks 0 instead of ~128); filter those only before g->heard so holding both sticks top-left during play still reports.
static int pad_ds3_decode(pad_ds3 *g, const uint8_t *r, size_t n) {
    if (n < 20 || r[0] != PAD_DS3_REPORT) return 0;
    if (!g->heard && !r[2] && !r[3] && !r[4] && !r[6] && !r[7] && !r[8] && !r[9] && !r[18] && !r[19]) return 0;
    static const struct { uint8_t byte, bit; uint64_t to; } map[] = {
        {2, 0, DM_BTN_MINUS}, {2, 1, DM_BTN_LS}, {2, 2, DM_BTN_RS}, {2, 3, DM_BTN_PLUS},
        {2, 4, DM_BTN_UP}, {2, 5, DM_BTN_RIGHT}, {2, 6, DM_BTN_DOWN}, {2, 7, DM_BTN_LEFT},
        {3, 2, DM_BTN_L}, {3, 3, DM_BTN_R}, {3, 4, DM_BTN_X}, {3, 5, DM_BTN_A}, {3, 6, DM_BTN_B}, {3, 7, DM_BTN_Y},
    };
    uint64_t m = 0;
    for (size_t i = 0; i < sizeof map / sizeof map[0]; i++) if (r[map[i].byte] >> map[i].bit & 1) m |= map[i].to;
    // L2 / R2: analog threshold past 25%, or the digital bit only on clones that never report analog pressure
    if (r[18] || r[19]) g->analog_seen = 1;
    if (r[18] > PAD_DS3_TRIGGER_PRESS || (!g->analog_seen && (r[3] & 1))) m |= DM_BTN_ZL;
    if (r[19] > PAD_DS3_TRIGGER_PRESS || (!g->analog_seen && (r[3] & 2))) m |= DM_BTN_ZR;
    int32_t s[4];
    pad_hid_stick_dz(pad_ds3_axis(r[6]), -pad_ds3_axis(r[7]), stick_deadzone_for(0, PAD_HID_DEAD), &s[0], &s[1]);   // Switch sticks are Y up
    pad_hid_stick_dz(pad_ds3_axis(r[8]), -pad_ds3_axis(r[9]), stick_deadzone_for(1, PAD_HID_DEAD), &s[2], &s[3]);
    int ps = r[4] & 1;
    int changed = !g->heard || m != g->buttons || memcmp(s, g->s, sizeof s) || ps != g->ps;
    g->buttons = m; memcpy(g->s, s, sizeof s); g->l2 = r[18]; g->r2 = r[19]; g->ps = ps; g->heard = 1;
    return changed;
}
// Output report 0x01 (Linux's hid-sony default_report): rumble (right weak motor on/off, left strong motor 0..255) and the lights of player p
// (0-based; 0-3 one light, 4-6 two as on the PS3, 7 all four for Switch player 8; -1 all off). Returns its length.
static size_t pad_ds3_output(uint8_t out[PAD_DS3_OUT_LEN], int p, int weak, uint8_t strong) {
    static const uint8_t led[5] = {0xff, 0x27, 0x10, 0x00, 0x32};   // each light on, steady
    static const uint8_t lights[8] = {0x02, 0x04, 0x08, 0x10, 0x12, 0x14, 0x18, 0x1e};
    memset(out, 0, PAD_DS3_OUT_LEN);
    out[0] = PAD_DS3_REPORT;
    out[2] = weak ? 0xff : 0x00; out[3] = weak ? 1 : 0;      // right (weak) motor: duration, on
    out[4] = strong ? 0xff : 0x00; out[5] = strong;          // left (strong) motor: duration, force
    out[10] = p >= 0 && p < 8 ? lights[p] : 0;
    for (int i = 0; i < 4; i++) memcpy(out + 11 + 5 * i, led, sizeof led);   // LEDs 4..1; bytes 31..35 stay zero
    return PAD_DS3_OUT_LEN;
}
