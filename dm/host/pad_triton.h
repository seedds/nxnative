// Valve's Steam Controller (2026, "Triton"; not the 2015 one of pad_steam.h), read from its own reports. Pure, so tests/t_pad_triton.c checks it without a controller;
// pad_triton_mac.h finds the devices, sends the commands and hands the state to front_mac.m's players.
// Protocol after SDL's HIDAPI Triton driver (SDL_hidapi_steam_triton.c and Valve's controller structs, SDL e4ed62ee3f7d7fda8bf8e0f09e42b14a7ac11984); this is a separate,
// altered implementation, not SDL's driver. SDL's notice, as its zlib license asks:
//   Copyright (C) 1997-2026 Sam Lantinga <slouken@libsdl.org>; Copyright (C) Valve Corporation. This software is provided 'as-is', without any express or implied
//   warranty. In no event will the authors be held liable for any damages arising from the use of this software. Permission is granted to anyone to use this software
//   for any purpose, including commercial applications, and to alter it and redistribute it freely, subject to the following restrictions: 1. The origin of this software
//   must not be misrepresented; you must not claim that you wrote the original software. If you use this software in a product, an acknowledgment in the product
//   documentation would be appreciated but is not required. 2. Altered source versions must be plainly marked as such, and must not be misrepresented as being the
//   original software. 3. This notice may not be removed or altered from any source distribution.
// Devices: USB 28de:1302, Bluetooth 28de:1303, and the Puck (wireless receiver) 28de:1304 / 1305, whose interfaces 2..5 are a controller each.
// Input reports 0x42 (USB), 0x45 (Bluetooth) and 0x47 (timestamped) share their first 18 bytes: the report ID, a sequence byte, 32 button bits (2..5), the analog triggers
// (6..9, 0..32767), the sticks (10..17, signed 16-bit, up positive as on the Switch), then the trackpads (x, y, pressure; two bytes later in 0x47, which inserts a timestamp),
// a sample tick and the accelerometer and gyro (34..45). Reports 0x46 and 0x79 are a receiver's connection events (byte 1: 1 disconnected, 2 connected).
// Commands are 64-byte feature reports, report ID 1: settings (0x87) turn the firmware's mouse and keys off ("lizard mode") and the IMU on; the firmware restores them a few
// seconds after they stop coming, so they are sent again every TRITON_KEEPALIVE_NS. Rumble is output report 0x80: the left and right motor, 16-bit each.
#pragma once
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "dm_input.h"
#include "stick_deadzone.h"

#define TRITON_VID 0x28DE
#define TRITON_PID_USB 0x1302
#define TRITON_PID_BT 0x1303
#define TRITON_PID_PUCK 0x1304
#define TRITON_PID_PUCK2 0x1305
#define TRITON_STATE_LEN 46        // the decoder reads the whole state, the motion included: shorter reports are dropped
#define TRITON_CMD_LEN 64
#define TRITON_RUMBLE_LEN 10
#define TRITON_KEEPALIVE_NS 3000000000ull
#define TRITON_RUMBLE_TICK_NS 40000000ull   // the motors stop by themselves when no report comes for a while: the level is sent again every tick

// A Triton device: USB and Bluetooth whole, a Puck by its controller interfaces (interface -1: not known, as over Bluetooth)
static inline int triton_device(int vid, int pid, int interface) {
    if (vid != TRITON_VID) return 0;
    if (pid == TRITON_PID_USB || pid == TRITON_PID_BT) return 1;
    return (pid == TRITON_PID_PUCK || pid == TRITON_PID_PUCK2) && interface >= 2 && interface <= 5;
}
static inline int triton_pid(int vid, int pid) { return vid == TRITON_VID && pid >= TRITON_PID_USB && pid <= TRITON_PID_PUCK2; }

typedef struct { int touch, click; int32_t x, y; } triton_trackpad;   // x, y: signed 16-bit, up positive
typedef struct {
    uint64_t buttons;            // Switch buttons by position (right A, bottom B, top X, left Y); the left trackpad clicked is the d-pad
    int home;                    // the Steam (Guide) button: Home (front_mac.m's quit prompt)
    int32_t s[4];                // left x, y, right x, y, past the radial dead zone
    triton_trackpad pad[2];      // left, right
    float acc[3], rot[3];        // the Switch frame: G, rad/s
} triton_state;

// The sticks' round dead zone: main's shared one (stick_deadzone.h; DM_STICK_DEADZONE_L / _R, read once), 10 % by default. The raw sticks drift a little at rest, and a
// game can take any stick off centre as input (Tears of the Kingdom then stops gyro aiming), so the centre stays exactly zero and the rest of the travel is stretched
#define TRITON_DEAD 0.10f
static inline unsigned triton_u16(const uint8_t *p) { return (unsigned)p[0] | ((unsigned)p[1] << 8); }
static inline int triton_i16(const uint8_t *p) { unsigned n = triton_u16(p); return n >= 32768 ? (int)n - 65536 : (int)n; }
static inline int32_t triton_axis(const uint8_t *p) { int n = triton_i16(p); return n == -32768 ? -32767 : n; }

// The report's button bits
enum {
    TRITON_B_SOUTH = 0, TRITON_B_EAST = 1, TRITON_B_WEST = 2, TRITON_B_NORTH = 3, TRITON_B_QAM = 4, TRITON_B_RS = 5, TRITON_B_MENU = 6,
    TRITON_B_R4 = 7, TRITON_B_R5 = 8, TRITON_B_R = 9, TRITON_B_DOWN = 10, TRITON_B_RIGHT = 11, TRITON_B_LEFT = 12, TRITON_B_UP = 13, TRITON_B_VIEW = 14,
    TRITON_B_LS = 15, TRITON_B_GUIDE = 16, TRITON_B_L4 = 17, TRITON_B_L5 = 18, TRITON_B_L = 19, TRITON_B_RPAD_TOUCH = 21, TRITON_B_RPAD_CLICK = 22,
    TRITON_B_ZR = 23, TRITON_B_LPAD_TOUCH = 25, TRITON_B_LPAD_CLICK = 26, TRITON_B_ZL = 27,
};
// Switch buttons by position, as front_mac.m reads a GameController pad; by its letters with DM_PAD_LETTERS (dm_input.h). Not mapped: the rear buttons (L4, L5, R4, R5), Quick Access and the trackpads' clicks
static const struct { uint8_t bit; uint32_t btn; } triton_buttons[] = {
    {TRITON_B_EAST, DM_BTN_A}, {TRITON_B_SOUTH, DM_BTN_B}, {TRITON_B_NORTH, DM_BTN_X}, {TRITON_B_WEST, DM_BTN_Y}, {TRITON_B_LS, DM_BTN_LS}, {TRITON_B_RS, DM_BTN_RS},
    {TRITON_B_L, DM_BTN_L}, {TRITON_B_R, DM_BTN_R}, {TRITON_B_ZL, DM_BTN_ZL}, {TRITON_B_ZR, DM_BTN_ZR}, {TRITON_B_MENU, DM_BTN_PLUS}, {TRITON_B_VIEW, DM_BTN_MINUS},
    {TRITON_B_LEFT, DM_BTN_LEFT}, {TRITON_B_UP, DM_BTN_UP}, {TRITON_B_RIGHT, DM_BTN_RIGHT}, {TRITON_B_DOWN, DM_BTN_DOWN},
};
enum { TRITON_IGNORED = 0, TRITON_STATE = 1, TRITON_CONNECTED = 2, TRITON_DISCONNECTED = -1 };
// One input report: TRITON_STATE with s filled, a receiver's connection event, or TRITON_IGNORED (another report, or one too short)
static inline int triton_decode(const uint8_t *p, size_t n, triton_state *s) {
    if (n < 2) return TRITON_IGNORED;
    if (p[0] == 0x46 || p[0] == 0x79) return p[1] == 1 ? TRITON_DISCONNECTED : p[1] == 2 ? TRITON_CONNECTED : TRITON_IGNORED;
    if (n < TRITON_STATE_LEN || (p[0] != 0x42 && p[0] != 0x45 && p[0] != 0x47)) return TRITON_IGNORED;
    uint32_t b = (uint32_t)p[2] | ((uint32_t)p[3] << 8) | ((uint32_t)p[4] << 16) | ((uint32_t)p[5] << 24);
    memset(s, 0, sizeof *s);
    for (size_t i = 0; i < sizeof triton_buttons / sizeof triton_buttons[0]; i++) if (b >> triton_buttons[i].bit & 1) s->buttons |= triton_buttons[i].btn;
    if (dm_pad_letters()) s->buttons = dm_face_by_letter(s->buttons);   // its letters, an Xbox pad's: A bottom, B right, X left, Y top
    if (triton_u16(p + 6) >= 16384) s->buttons |= DM_BTN_ZL;   // the analog triggers past half
    if (triton_u16(p + 8) >= 16384) s->buttons |= DM_BTN_ZR;
    s->home = b >> TRITON_B_GUIDE & 1;
    for (int k = 0; k < 2; k++)
        stick_deadzone_stick_f(triton_axis(p + 10 + 4 * k) / 32767.0f, triton_axis(p + 12 + 4 * k) / 32767.0f, stick_deadzone_for(k, TRITON_DEAD), &s->s[2 * k], &s->s[2 * k + 1]);
    int at = p[0] == 0x47 ? 20 : 18;
    for (int i = 0; i < 2; i++, at += 6) {
        triton_trackpad *t = &s->pad[i];
        t->touch = b >> (i ? TRITON_B_RPAD_TOUCH : TRITON_B_LPAD_TOUCH) & 1; t->click = b >> (i ? TRITON_B_RPAD_CLICK : TRITON_B_LPAD_CLICK) & 1;
        t->x = triton_axis(p + at); t->y = triton_axis(p + at + 2);
    }
    // The left trackpad clicked in a direction is the d-pad (as the 2015 controller's left pad, pad_steam.h)
    const triton_trackpad *l = &s->pad[0];
    if (l->click) {
        if (l->x < -8192) s->buttons |= DM_BTN_LEFT;
        if (l->x > 8192) s->buttons |= DM_BTN_RIGHT;
        if (l->y < -8192) s->buttons |= DM_BTN_DOWN;
        if (l->y > 8192) s->buttons |= DM_BTN_UP;
    }
    // SDL maps the sensor's (x, y, z) to (x, z, -y); the Switch's (x, -z, y) undoes that, so the axes stay as they come. The accelerometer reads specific force:
    // gravity is its opposite. Full scale: 2 G and 2000 degrees/s
    for (int i = 0; i < 3; i++) {
        s->acc[i] = -triton_i16(p + 34 + 2 * i) * (2.0f / 32768);
        s->rot[i] = triton_i16(p + 40 + 2 * i) * (2000.0f / 32768 * (float)M_PI / 180);
    }
    return TRITON_STATE;
}
// A trackpad touched, as a touchscreen point (front.h dm_touch: [0, 1) from the top left)
static inline void triton_touch_point(const triton_trackpad *t, float *x, float *y) {
    *x = fminf(0.999f, (t->x + 32767) / 65534.0f); *y = fminf(0.999f, (32767 - t->y) / 65534.0f);
}
// Settings (feature report 1, command 0x87, three bytes each): lizard mode off (setting 9 = 0), and the IMU (setting 48: 0x18 on, 0 off)
static inline void triton_lizard_off(uint8_t out[TRITON_CMD_LEN]) { memset(out, 0, TRITON_CMD_LEN); out[0] = 1; out[1] = 0x87; out[2] = 3; out[3] = 9; }
static inline void triton_imu(uint8_t out[TRITON_CMD_LEN], int on) { memset(out, 0, TRITON_CMD_LEN); out[0] = 1; out[1] = 0x87; out[2] = 3; out[3] = 48; out[4] = on ? 0x18 : 0; }
// Rumble (output report 0x80): the left and the right motor, 0..65535
static inline void triton_rumble(uint8_t out[TRITON_RUMBLE_LEN], uint16_t left, uint16_t right) {
    memset(out, 0, TRITON_RUMBLE_LEN); out[0] = 0x80;
    out[4] = (uint8_t)left; out[5] = (uint8_t)(left >> 8); out[7] = (uint8_t)right; out[8] = (uint8_t)(right >> 8);
}
// A motor's level from the game's vibration (gain and DM_RUMBLE_MIN already applied by haptics_apple.m's sink): the stronger of its two bands
static inline uint16_t triton_motor(float low, float high) {
    float v = fmaxf(low, high); v = isfinite(v) ? fmaxf(0, fminf(1, v)) : 0;
    return (uint16_t)lrintf(v * 65535);
}
