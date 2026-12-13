// The Steam Controller (2026)'s reports and commands (pad_triton.h): which devices are its controllers, each button by position (by its letters with DM_PAD_LETTERS), the triggers past half, the left trackpad
// clicked as the d-pad, the sticks' dead zone (the shared default and DM_STICK_DEADZONE_L / _R), the timestamped report's trackpads two bytes later, the motion's units and
// signs, a receiver's connection events, short and other reports dropped, the touch point, and the settings and rumble bytes
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "../pad_triton.h"

static uint8_t r[64];
static void report(uint8_t id, uint32_t b) {
    memset(r, 0, sizeof r); r[0] = id;
    r[2] = (uint8_t)b; r[3] = (uint8_t)(b >> 8); r[4] = (uint8_t)(b >> 16); r[5] = (uint8_t)(b >> 24);
}
static void put16(int at, int v) { r[at] = (uint8_t)v; r[at + 1] = (uint8_t)((unsigned)v >> 8); }
static triton_state st;
static uint64_t press(int bit) { report(0x42, 1u << bit); assert(triton_decode(r, TRITON_STATE_LEN, &st) == TRITON_STATE); return st.buttons; }

int main(void) {
    // Its controllers: USB and Bluetooth whole, a Puck's interfaces 2..5; not its other interfaces, Valve's first controller or another vendor
    assert(triton_device(0x28DE, 0x1302, 0) && triton_device(0x28DE, 0x1303, -1));
    assert(triton_device(0x28DE, 0x1304, 2) && triton_device(0x28DE, 0x1305, 5));
    assert(!triton_device(0x28DE, 0x1304, 1) && !triton_device(0x28DE, 0x1304, 6) && !triton_device(0x28DE, 0x1305, -1));
    assert(!triton_device(0x28DE, 0x1102, 0) && !triton_device(0x057E, 0x1302, 0));
    assert(triton_pid(0x28DE, 0x1302) && triton_pid(0x28DE, 0x1305) && !triton_pid(0x28DE, 0x1106));

    // Buttons by position: right A, bottom B, top X, left Y, and the rest
    assert(press(TRITON_B_EAST) == DM_BTN_A && press(TRITON_B_SOUTH) == DM_BTN_B && press(TRITON_B_NORTH) == DM_BTN_X && press(TRITON_B_WEST) == DM_BTN_Y);
    assert(press(TRITON_B_L) == DM_BTN_L && press(TRITON_B_R) == DM_BTN_R && press(TRITON_B_ZL) == DM_BTN_ZL && press(TRITON_B_ZR) == DM_BTN_ZR);
    assert(press(TRITON_B_LS) == DM_BTN_LS && press(TRITON_B_RS) == DM_BTN_RS && press(TRITON_B_MENU) == DM_BTN_PLUS && press(TRITON_B_VIEW) == DM_BTN_MINUS);
    assert(press(TRITON_B_LEFT) == DM_BTN_LEFT && press(TRITON_B_UP) == DM_BTN_UP && press(TRITON_B_RIGHT) == DM_BTN_RIGHT && press(TRITON_B_DOWN) == DM_BTN_DOWN);
    // DM_PAD_LETTERS: by its letters, an Xbox pad's; the rest as before
    setenv("DM_PAD_LETTERS", "1", 1); dm_pad_letters_reset();
    assert(press(TRITON_B_SOUTH) == DM_BTN_A && press(TRITON_B_EAST) == DM_BTN_B && press(TRITON_B_WEST) == DM_BTN_X && press(TRITON_B_NORTH) == DM_BTN_Y);
    assert(press(TRITON_B_L) == DM_BTN_L && press(TRITON_B_MENU) == DM_BTN_PLUS && press(TRITON_B_UP) == DM_BTN_UP);
    unsetenv("DM_PAD_LETTERS"); dm_pad_letters_reset();
    // No Switch button: the rear buttons, Quick Access, the trackpads' clicks and touches alone; Steam is Home
    int none[] = {TRITON_B_L4, TRITON_B_L5, TRITON_B_R4, TRITON_B_R5, TRITON_B_QAM, TRITON_B_RPAD_CLICK, TRITON_B_RPAD_TOUCH, TRITON_B_LPAD_TOUCH};
    for (size_t i = 0; i < sizeof none / sizeof none[0]; i++) { assert(press(none[i]) == 0); assert(!st.home); }
    assert(press(TRITON_B_GUIDE) == 0 && st.home);

    // The analog triggers count from half
    report(0x42, 0); put16(6, 16383); put16(8, 16384); assert(triton_decode(r, TRITON_STATE_LEN, &st) == TRITON_STATE);
    assert(st.buttons == DM_BTN_ZR);

    // The left trackpad is the d-pad only while clicked, by where the thumb is
    report(0x42, 1u << TRITON_B_LPAD_TOUCH); put16(18, -20000); put16(20, 20000); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.buttons == 0 && st.pad[0].touch && !st.pad[0].click && st.pad[0].x == -20000 && st.pad[0].y == 20000);
    report(0x42, 1u << TRITON_B_LPAD_TOUCH | 1u << TRITON_B_LPAD_CLICK); put16(18, -20000); put16(20, 20000); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.buttons == (DM_BTN_LEFT | DM_BTN_UP));
    report(0x42, 1u << TRITON_B_LPAD_CLICK); put16(18, 1000); put16(20, -9000); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.buttons == DM_BTN_DOWN);   // the centre's band presses nothing on its axis

    // The right trackpad: its touch and place, as a touchscreen point; in the timestamped report two bytes later
    report(0x42, 1u << TRITON_B_RPAD_TOUCH); put16(24, 32767); put16(26, 32767); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.pad[1].touch && st.pad[1].x == 32767);
    float x, y; triton_touch_point(&st.pad[1], &x, &y); assert(x > 0.99f && x < 1 && y == 0);
    report(0x47, 1u << TRITON_B_RPAD_TOUCH); put16(26, -32768); put16(28, -32767); assert(triton_decode(r, TRITON_STATE_LEN, &st) == TRITON_STATE);
    assert(st.pad[1].x == -32767 && st.pad[1].y == -32767);   // -32768 reads as -32767
    triton_touch_point(&st.pad[1], &x, &y); assert(x == 0 && y > 0.99f && y < 1);

    // The sticks: inside the 10 % dead zone the centre, past it the travel stretched to full
    report(0x45, 0); put16(10, 2000); put16(12, -2000); put16(14, 32767); put16(16, 0); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.s[0] == 0 && st.s[1] == 0 && st.s[2] == DM_STICK_MAX && st.s[3] == 0);
    report(0x45, 0); put16(10, 16384); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.s[0] > 14000 && st.s[0] < 16384);
    // DM_STICK_DEADZONE_L / _R replace it, each stick on its own
    setenv("DM_STICK_DEADZONE_L", "0", 1); setenv("DM_STICK_DEADZONE_R", "50", 1); stick_deadzone_env_reset();
    report(0x42, 0); put16(10, 3000); put16(14, 16000); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(st.s[0] == 3000 && st.s[2] == 0);
    unsetenv("DM_STICK_DEADZONE_L"); unsetenv("DM_STICK_DEADZONE_R"); stick_deadzone_env_reset();

    // Motion: gravity in G, opposite the accelerometer's specific force; the gyro in rad/s at 2000 degrees/s full scale
    report(0x42, 0); put16(34, 16384); put16(36, 0); put16(38, -16384); put16(40, 32767); put16(42, -16384); triton_decode(r, TRITON_STATE_LEN, &st);
    assert(fabsf(st.acc[0] + 1) < 1e-4f && st.acc[1] == 0 && fabsf(st.acc[2] - 1) < 1e-4f);
    assert(fabsf(st.rot[0] - 2000 * (float)M_PI / 180) < 0.01f && fabsf(st.rot[1] + 1000 * (float)M_PI / 180) < 0.01f);

    // A receiver's connection events; another report, a short state and an empty one are dropped
    uint8_t ev[2] = {0x79, 2}; assert(triton_decode(ev, 2, &st) == TRITON_CONNECTED);
    ev[1] = 1; assert(triton_decode(ev, 2, &st) == TRITON_DISCONNECTED);
    ev[0] = 0x46; ev[1] = 2; assert(triton_decode(ev, 2, &st) == TRITON_CONNECTED);
    ev[1] = 3; assert(triton_decode(ev, 2, &st) == TRITON_IGNORED);
    report(0x42, 1u << TRITON_B_EAST); assert(triton_decode(r, TRITON_STATE_LEN - 1, &st) == TRITON_IGNORED);
    report(0x43, 1u << TRITON_B_EAST); assert(triton_decode(r, TRITON_STATE_LEN, &st) == TRITON_IGNORED);
    assert(triton_decode(r, 1, &st) == TRITON_IGNORED);

    // Commands: settings (feature report 1, 0x87, three bytes each) and rumble (output report 0x80)
    uint8_t c[TRITON_CMD_LEN];
    triton_lizard_off(c); assert(c[0] == 1 && c[1] == 0x87 && c[2] == 3 && c[3] == 9 && c[4] == 0 && c[5] == 0);
    triton_imu(c, 1); assert(c[0] == 1 && c[1] == 0x87 && c[2] == 3 && c[3] == 48 && c[4] == 0x18);
    triton_imu(c, 0); assert(c[4] == 0);
    uint8_t m[TRITON_RUMBLE_LEN]; triton_rumble(m, 0x1234, 0xABCD);
    assert(m[0] == 0x80 && m[4] == 0x34 && m[5] == 0x12 && m[7] == 0xCD && m[8] == 0xAB && !m[1] && !m[6] && !m[9]);
    // A motor's level: the stronger band, clamped
    assert(triton_motor(0, 0) == 0 && triton_motor(1, 0.2f) == 65535 && triton_motor(0.1f, 0.5f) == 32768 && triton_motor(2, 0) == 65535 && triton_motor(NAN, 0) == 0);
    printf("t_pad_triton: ok\n");
    return 0;
}
