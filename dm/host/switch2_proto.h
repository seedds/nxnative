// Nintendo Switch 2 controllers over Bluetooth LE (Pro Controller 2, Joy-Con 2 left and right): the protocol and the state a pad is made of. Pure C, no platform headers, so
// tests/t_switch2.c checks it on any machine; pad_switch2_apple.m is the CoreBluetooth transport the Mac and iOS front ends share.
//
// Where it comes from: the GATT identifiers, command framing and report layout are the community's reverse engineering of the controllers (Peter Sharma's "Finally the Controller
// Works", ndeadly/switch2_controller_research, trevlars/switch2-controllers-linux, Nadeflore/switch2-controllers and others; the same protocol seedds/nxnative PR 645 uses on iOS).
// This code was written from those notes; none of it is copied from them.
// Observed here on real hardware (a left and a right Joy-Con 2, macOS 27): the Joy-Con 2s advertise product ids 0x2067 (left) and 0x2066 (right) with Nintendo's company id
// 0x0553; they use the same three characteristics as the Pro Controller 2 (input, command, command reply); after the same handshake they send the same 63-byte input report; a
// Joy-Con's one stick sits in the stick slot of its side (left: first pair, right: second pair) but its calibration is stored in the first stick slot (memory 0x130A8).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "dm_input.h"
#include "stick_deadzone.h"

#define S2_COMPANY_ID 0x0553
#define S2_VENDOR_ID  0x057E
enum { S2_PID_JOYCON_R = 0x2066, S2_PID_JOYCON_L = 0x2067, S2_PID_PRO = 0x2069 };

// GATT characteristics of the proprietary service. Every write is Write Without Response.
#define S2_UUID_INPUT   "AB7DE9BE-89FE-49AD-828F-118F09DF7FD2"   // notifications: 63-byte input reports
#define S2_UUID_CMD_WR  "649D4AC9-8EB7-4E6C-AF44-1EA54FE5F005"   // commands
#define S2_UUID_CMD_RSP "C765A961-D9D8-4D36-A20A-5315B111836A"   // command replies (notifications)

enum { S2_CMD_MEMORY = 0x02, S2_CMD_LEDS = 0x09, S2_CMD_FEATURE = 0x0C, S2_CMD_PAIR = 0x15 };
enum { S2_SUB_MEMORY_READ = 0x04, S2_SUB_LEDS_SET = 0x07, S2_SUB_FEATURE_SET = 0x02, S2_SUB_FEATURE_ENABLE = 0x04,
       S2_SUB_PAIR_HOST = 0x01, S2_SUB_PAIR_KEY1 = 0x04, S2_SUB_PAIR_KEY2 = 0x02, S2_SUB_PAIR_DONE = 0x03 };
// Features to switch on: buttons, sticks, motion, battery current and the magnetometer (the mask the console uses; all bits makes a Joy-Con 2 report phantom ZL / ZR)
#define S2_FEATURES (0x01 | 0x02 | 0x04 | 0x20 | 0x80)
// The Joy-Con 2's mouse sensor (on its rail side): its own feature bit; the console sets it while a game reads the sensor. Measured on a right Joy-Con 2 slid on a desk: report 0x10 and
// 0x12 are int16 position counters that wrap (x right, y toward the player), 0x14 and 0x16 jump from about 1,600 and 150 on a surface to about 4,600 and 3,200 when lifted
#define S2_FEATURE_MOUSE 0x10
#define S2_MOUSE_SURFACE_MAX 1000   // 0x16 below this: on a surface
enum { S2_ADDR_INFO = 0x00013000u, S2_ADDR_STICK1 = 0x00013080u, S2_ADDR_STICK2 = 0x000130C0u, S2_ADDR_USER_STICK1 = 0x001FC042u, S2_ADDR_USER_STICK2 = 0x001FC082u };
// Each stick's factory block (S2_ADDR_STICK1 / 2): its stick parameters (S2_STICK_PARAMS bytes), then its calibration (9 bytes: 0x130A8, 0x130E8)
enum { S2_STICK_PARAMS = 0x28, S2_STICK_BLOCK = S2_STICK_PARAMS + 9 };

// Raw button bits (32-bit little endian at report offset 4; the top three bits are always set). The right Joy-Con's rail buttons are 0x10 / 0x20 and the left's 0x100000 / 0x200000
// (the Switch 1 order: SR before SL).
enum {
    S2_Y = 0x1, S2_X = 0x2, S2_B = 0x4, S2_A = 0x8, S2_SR_R = 0x10, S2_SL_R = 0x20, S2_R = 0x40, S2_ZR = 0x80, S2_MINUS = 0x100, S2_PLUS = 0x200,
    S2_RSTICK = 0x400, S2_LSTICK = 0x800, S2_HOME = 0x1000, S2_CAPTURE = 0x2000, S2_C = 0x4000,
    S2_DOWN = 0x10000, S2_UP = 0x20000, S2_RIGHT = 0x40000, S2_LEFT = 0x80000, S2_SR_L = 0x100000, S2_SL_L = 0x200000, S2_L = 0x400000, S2_ZL = 0x800000,
    S2_GR = 0x1000000, S2_GL = 0x2000000,
};

static inline uint16_t s2_u16(const uint8_t *p) { return (uint16_t)(p[0] | (uint16_t)p[1] << 8); }
static inline uint32_t s2_u32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static inline int16_t s2_s16(const uint8_t *p) { return (int16_t)s2_u16(p); }

// clock_ms: the controller's own clock; raw: accel xyz, gyro xyz in counts; mouse_*: S2_FEATURE_MOUSE; charge: the charge status at 0x21 (ndeadly's hid_reports.md; 0 on battery,
// as command 0x0B 0x04 gives it)
typedef struct { uint32_t clock_ms, buttons; uint16_t lx, ly, rx, ry; int16_t raw[6]; uint16_t battery_mv, charge; int16_t mouse_x, mouse_y; uint16_t mouse_q, mouse_s; } s2_report;

// A 63-byte input notification (the same characteristic also carries longer audio packets; the length tells them apart)
static inline int s2_report_parse(const uint8_t *d, size_t n, s2_report *r) {
    if (r) memset(r, 0, sizeof *r);
    if (!d || !r || n < 0x3C || n > 0x50) return 0;
    r->clock_ms = s2_u32(d); r->buttons = s2_u32(d + 4);
    uint32_t a = (uint32_t)d[10] | (uint32_t)d[11] << 8 | (uint32_t)d[12] << 16, b = (uint32_t)d[13] | (uint32_t)d[14] << 8 | (uint32_t)d[15] << 16;
    r->lx = (uint16_t)(a & 0xFFF); r->ly = (uint16_t)(a >> 12); r->rx = (uint16_t)(b & 0xFFF); r->ry = (uint16_t)(b >> 12);
    r->battery_mv = s2_u16(d + 0x1F); r->charge = s2_u16(d + 0x21);
    for (int i = 0; i < 6; i++) r->raw[i] = s2_s16(d + 0x30 + 2 * i);
    r->mouse_x = s2_s16(d + 0x10); r->mouse_y = s2_s16(d + 0x12); r->mouse_q = s2_u16(d + 0x14); r->mouse_s = s2_u16(d + 0x16);
    return 1;
}
// The movement between two counter readings (they wrap at 16 bits), and whether the sensor sees a surface
static inline int32_t s2_mouse_delta(int16_t now, int16_t before) { return (int16_t)(uint16_t)((uint16_t)now - (uint16_t)before); }
static inline int s2_mouse_on_surface(const s2_report *r) { return r->mouse_s < S2_MOUSE_SURFACE_MAX; }
// Whether the report carries the sensor at all: with S2_FEATURE_MOUSE off the four fields are zero (on a surface 0x14 reads about 1,600, lifted about 4,600)
static inline int s2_mouse_present(const s2_report *r) { return r->mouse_x || r->mouse_y || r->mouse_q || r->mouse_s; }

// Command frame: cmd, 0x91, transport 0x01 (Bluetooth), subcommand, 0, payload length, 0, 0, payload. Returns the frame length, 0 when it does not fit.
static inline size_t s2_command(uint8_t *out, size_t cap, uint8_t cmd, uint8_t sub, const uint8_t *payload, size_t n) {
    if (!out || n > 0xFF || cap < 8 + n) return 0;
    out[0] = cmd; out[1] = 0x91; out[2] = 0x01; out[3] = sub; out[4] = 0; out[5] = (uint8_t)n; out[6] = out[7] = 0;
    if (n) memcpy(out + 8, payload, n);
    return 8 + n;
}
// Memory read payload: length, 0x7E, 0, 0, address (little endian). The reply is the 8-byte frame header, then 8 bytes starting with the length and ending with the address, then the data
static inline void s2_memory_payload(uint8_t out[8], uint8_t len, uint32_t addr) {
    out[0] = len; out[1] = 0x7E; out[2] = out[3] = 0;
    out[4] = (uint8_t)addr; out[5] = (uint8_t)(addr >> 8); out[6] = (uint8_t)(addr >> 16); out[7] = (uint8_t)(addr >> 24);
}
#define S2_REPLY_DATA 16   // offset of the data in a memory-read reply
// Whether a memory-read reply answers the read of len bytes at addr: its length and address (bytes 8 and 12-15). A reply that comes after its command timed out would otherwise be
// taken for the next one's. Bytes 9-11 are not compared: a Pro Controller 2 does not echo the request's 0x7E there (comparing all 8 refused every read on hardware)
static inline int s2_memory_reply_for(const uint8_t *d, size_t n, uint8_t len, uint32_t addr) {
    return d && n >= S2_REPLY_DATA + len && d[8] == len && s2_u32(d + 12) == addr;
}
// A command reply is for command cmd when it starts with it and byte 1 is 1 (done) or 2 (status)
static inline int s2_reply_is(const uint8_t *d, size_t n, uint8_t cmd) { return d && n >= 8 && d[0] == cmd && (d[1] == 1 || d[1] == 2); }

// Advertisement (manufacturer data after the two company-id bytes): vendor id at 3, product id at 5; six bytes from offset 10 are the host the controller wakes toward (little
// endian), all zero in pairing mode (Sync held until the player lights sweep)
typedef struct { uint16_t vid, pid; int pairing; uint8_t host[6]; } s2_advert;
static inline int s2_advert_parse(const uint8_t *d, size_t n, s2_advert *a) {
    if (a) memset(a, 0, sizeof *a);
    if (!d || !a || n < 16) return 0;
    a->vid = s2_u16(d + 3); a->pid = s2_u16(d + 5);
    a->pairing = 1; for (int i = 10; i < 16; i++) { a->host[i - 10] = d[i]; if (d[i]) a->pairing = 0; }
    return a->vid == S2_VENDOR_ID && (a->pid == S2_PID_PRO || a->pid == S2_PID_JOYCON_L || a->pid == S2_PID_JOYCON_R);
}
// What the host does with an advertisement. host: this host's Bluetooth address (little endian), NULL when it cannot be known (iOS has no API for it).
// In pairing mode the controller is bonded to this host (S2_ADV_PAIR), or used without bonding when the address is unknown (S2_ADV_TAKE: it needs Sync again next time).
// A wake toward this host is connected (S2_ADV_WAKE). A wake toward another host (a nearby Switch 2) is left alone, and nothing is written to it.
enum { S2_ADV_IGNORE, S2_ADV_WAKE, S2_ADV_PAIR, S2_ADV_TAKE };
static inline int s2_advert_use(const s2_advert *a, const uint8_t *host) {
    if (a->pairing) return host ? S2_ADV_PAIR : S2_ADV_TAKE;
    return host && !memcmp(a->host, host, 6) ? S2_ADV_WAKE : S2_ADV_IGNORE;
}

// Bonding, the console's 0x15 commands, in order: the host's address (S2_SUB_PAIR_HOST: 0x00, 0x02, the address twice, little endian), two 16-byte keys after a 0x00
// (S2_SUB_PAIR_KEY1, S2_SUB_PAIR_KEY2), then S2_SUB_PAIR_DONE with 0x00. From then on a button press wakes the controller with an advertisement naming this host, and it connects
// without Sync. The keys are the host's choice: fresh random keys work (tested on a left and a right Joy-Con 2: each bonded, woke and reconnected). The reply to the first key was
// the same bytes on both Joy-Cons and with any key sent; the reply to the second changes with the key. Nothing here uses the link keys afterwards: the GATT link is not encrypted.
#define S2_PAIR_HOST_LEN 14
#define S2_PAIR_KEY_LEN 17
static inline void s2_pair_host_payload(uint8_t out[S2_PAIR_HOST_LEN], const uint8_t host[6]) { out[0] = 0x00; out[1] = 0x02; memcpy(out + 2, host, 6); memcpy(out + 8, host, 6); }
static inline void s2_pair_key_payload(uint8_t out[S2_PAIR_KEY_LEN], const uint8_t key[16]) { out[0] = 0x00; memcpy(out + 1, key, 16); }

// The controller info block (0x40 bytes at S2_ADDR_INFO): serial at 2 (14 characters), vendor id at 18, product id at 20
static inline int s2_info_parse(const uint8_t *d, size_t n, uint16_t *vid, uint16_t *pid, char serial[15]) {
    if (!d || n < 0x16) return 0;
    *vid = s2_u16(d + 18); *pid = s2_u16(d + 20);
    memcpy(serial, d + 2, 14); serial[14] = 0;
    for (int i = 0; i < 14; i++) if (serial[i] < 0x20 || serial[i] > 0x7e) serial[i] = '?';
    return 1;
}

// Stick calibration (0x0B bytes): centre, maximum and minimum travel, each a packed 12-bit pair
// dead: the stick's own dead zone in raw counts (s2_params_dead), 0 when unknown. dead_set: a dead zone chosen for the stick on this host, a share of its travel
// (S2_DEAD_SET_MIN..S2_DEAD_SET_MAX), 0 for none. The controller refuses writes below 0x1F5000, its stick parameters included, so a dead zone of the user's own cannot live in
// it: the host keeps it per controller serial and stick (pad_switch2_apple.m, dm_switch2_set_dead_zone). Both belong to the stick, not to its calibration: whatever builds a
// calibration from another carries them
typedef struct { float cx, cy, maxx, maxy, minx, miny; int valid; float dead, dead_set; } s2_cal;
static inline void s2_cal_default(s2_cal *c) { c->cx = c->cy = 2048; c->maxx = c->maxy = c->minx = c->miny = 1200; c->valid = 0; c->dead = 0; c->dead_set = 0; }
static inline int s2_cal_blank(const uint8_t *d, size_t n) { return !d || n < 3 || (d[0] == 0xFF && d[1] == 0xFF && d[2] == 0xFF); }
static inline int s2_cal_parse(const uint8_t *d, size_t n, s2_cal *c) {
    if (!d || !c || n < 9 || s2_cal_blank(d, n)) return 0;
    uint32_t p = (uint32_t)d[0] | (uint32_t)d[1] << 8 | (uint32_t)d[2] << 16, q = (uint32_t)d[3] | (uint32_t)d[4] << 8 | (uint32_t)d[5] << 16, r = (uint32_t)d[6] | (uint32_t)d[7] << 8 | (uint32_t)d[8] << 16;
    c->cx = (float)(p & 0xFFF); c->cy = (float)(p >> 12);
    c->maxx = (float)(q & 0xFFF); c->maxy = (float)(q >> 12);   // travel above and below the centre, not absolute positions
    c->minx = (float)(r & 0xFFF); c->miny = (float)(r >> 12);
    c->valid = c->maxx > 100 && c->maxy > 100 && c->minx > 100 && c->miny > 100;
    c->dead = c->dead_set = 0;   // the 9 bytes hold no dead zone: the caller gives the stick's (s2_cal_from_flash, readCal), and none is left from whatever c held
    return c->valid;
}
// Stick parameters (S2_STICK_PARAMS bytes before each stick's calibration, 0x13080 and 0x130C0): a format byte, then 13 packed 12-bit pairs, x and y. They are the same on
// every controller of a model and differ between models (the left and right Joy-Con 2 hold the same bytes), so they are the model's stick constants, as the Switch 1 controllers'
// "stick parameters" at 0x6086 / 0x6098 are, whose third value is the dead zone the console applies (about 15 % of the travel on a Joy-Con, 10 % on a Pro Controller:
// dekuNukem/Nintendo_Switch_Reverse_Engineering, spi_flash_notes.md). Dumps of real controllers (ndeadly/switch2_controller_research memory_layout.md; GP2040-CE's
// Switch2ProDescriptors.h) read, pair by pair:
//   Pro Controller 2 (format 01): 2477 1621 160 160 226 226 3482 3482 1290 1290 1583 1583
//   Joy-Con 2, left and right (02): 2732/2730 1363 147 147 210 210 3276/3482 3276/3482 724 724 1167 1167
// The last pair is the model's nominal travel (in their own calibrations the same dumps' sticks travel 1510 to 1615 and 1163 to 1237 counts). The third pair is taken as the dead zone:
// 10 % of the nominal travel on the Pro Controller 2 and 12.6 % on a Joy-Con 2, where the Switch 1 models' dead zones lie. That reading is inferred from those two facts, not from
// the console's hid code, so a value outside S2_DEAD_MIN..S2_DEAD_MAX of the travel is not trusted and S2_DEAD_SHARE is used instead.
// Returns the dead zone in raw counts, 0 for a block that is blank, too short or not of that shape.
static inline float s2_params_dead(const uint8_t *d, size_t n) {
    if (!d || n < S2_STICK_PARAMS || d[0] == 0xFF) return 0;
    const uint8_t *t = d + 1 + 3 * 2;   // the third pair
    uint32_t p = (uint32_t)t[0] | (uint32_t)t[1] << 8 | (uint32_t)t[2] << 16, x = p & 0xFFF, y = p >> 12;
    if (x != y || x == 0 || x == 0xFFF) return 0;   // the pairs of these values hold the same x and y
    return (float)x;
}

// One stick's calibration from its factory block (S2_STICK_BLOCK bytes at S2_ADDR_STICK1 / 2: the parameters, then the calibration) and its user calibration (0x0B bytes at
// S2_ADDR_USER_STICK1 / 2, blank unless the stick was calibrated on a console; either may be NULL): the user's centre and travel when set, else the factory's, and the dead zone
// from the parameters either way. Returns 2 for the user's calibration, 1 for the factory's, 0 for none (c keeps the typical travel, s2_cal_default, and any dead zone read).
static inline int s2_cal_from_flash(const uint8_t *block, size_t n, const uint8_t *user, size_t un, s2_cal *c) {
    s2_cal_default(c); s2_cal t; s2_cal_default(&t);   // t whole: s2_cal_parse fills the calibration only, and *c takes all of it
    if (block && n >= S2_STICK_PARAMS) c->dead = s2_params_dead(block, n);
    float dead = c->dead;
    if (user && s2_cal_parse(user, un, &t)) { *c = t; c->dead = dead; return 2; }
    if (block && n >= S2_STICK_BLOCK && s2_cal_parse(block + S2_STICK_PARAMS, n - S2_STICK_PARAMS, &t)) { *c = t; c->dead = dead; return 1; }
    return 0;
}

// The share of the travel a stick's dead zone takes when the stick has none of its own (none read, or one outside S2_DEAD_MIN..S2_DEAD_MAX): the Pro Controller 2's value
#define S2_DEAD_SHARE 0.10f
#define S2_DEAD_MIN 0.03f
#define S2_DEAD_MAX 0.25f
// The range a dead zone set on this host may take (the Controller panel's slider)
#define S2_DEAD_SET_MIN 0.01f
#define S2_DEAD_SET_MAX 0.30f
// A dead zone to set, held to that range; 0 (or less, or not a number) clears it
static inline float s2_dead_set_clamp(float share) { return !(share > 0) ? 0 : share < S2_DEAD_SET_MIN ? S2_DEAD_SET_MIN : share > S2_DEAD_SET_MAX ? S2_DEAD_SET_MAX : share; }
// The stick's own dead zone as a share of its mean travel, 0 when it has none to trust
static inline float s2_cal_dead_own(const s2_cal *c) {
    float travel = (c->maxx + c->minx + c->maxy + c->miny) / 4, share = travel > 0 ? c->dead / travel : 0;
    return share >= S2_DEAD_MIN && share <= S2_DEAD_MAX ? share : 0;
}
// The dead zone: the one set on this host (the Controller panel), else the stick's own, else the default; DM_STICK_DEADZONE_L / _R still replace it (stick_deadzone_for)
static inline float s2_cal_dead_share(const s2_cal *c) {
    float set = s2_dead_set_clamp(c->dead_set); if (set > 0) return set;
    float own = s2_cal_dead_own(c); return own > 0 ? own : S2_DEAD_SHARE;
}
static inline float s2_cal_default_dead(const s2_cal *c) {
    s2_cal d; if (!c || !c->valid) { s2_cal_default(&d); if (c) { d.dead = c->dead; d.dead_set = c->dead_set; } c = &d; }
    return s2_cal_dead_share(c);
}
// A stick in -1..1 (x right, y up): each axis over its travel on that side of the centre, then a round dead zone (the stick's own, s2_cal_dead_share, or DM_STICK_DEADZONE_L / _R),
// and past it the deflection scaled back to start at 0, as pad_hid_stick does. A stick that comes to rest a little off its centre reads 0, and the output grows from 0 at the dead zone's
// edge instead of jumping to it, and a small movement keeps both axes (a dead zone per axis would zero the smaller one). Each axis is clamped after the scale.
// Before (2026-11), each axis had its own dead zone of 40 raw counts with no scale: a Pro Controller 2's right stick comes to rest 0 to 60 counts off its centre, so it read 0 or
// a constant 3 to 5 % after a release, and Breath of the Wild, which decides at the start of an aim whether the right stick is in use, left motion aiming off about half the time.
static inline void s2_cal_apply_dead(const s2_cal *c, uint16_t rawx, uint16_t rawy, float dead, float *x, float *y) {
    s2_cal d; if (!c || !c->valid) { s2_cal_default(&d); if (c) { d.dead = c->dead; d.dead_set = c->dead_set; } c = &d; }
    float sx = (float)rawx - c->cx, sy = (float)rawy - c->cy;
    float tx = sx >= 0 ? c->maxx : c->minx, ty = sy >= 0 ? c->maxy : c->miny;
    float nx = tx > 0 ? sx / tx : 0, ny = ty > 0 ? sy / ty : 0;
    stick_deadzone_apply_f(nx, ny, dead, x, y);
}
static inline void s2_cal_apply(const s2_cal *c, uint16_t rawx, uint16_t rawy, float *x, float *y) {
    s2_cal_apply_dead(c, rawx, rawy, s2_cal_default_dead(c), x, y);
}

// The calibration a stick is read with from its two blocks: the user's when it parses, else the factory's, else the defaults (valid 0); *fac is the factory block, or a copy of *cal
// when that one did not read, so a travel is always judged against something. Returns cal->valid
static inline int s2_cal_pick(const s2_cal *user, int has_user, const s2_cal *factory, int has_factory, s2_cal *cal, s2_cal *fac) {
    if (has_user && user) *cal = *user; else if (has_factory && factory) *cal = *factory; else s2_cal_default(cal);
    if (has_factory && factory) *fac = *factory; else *fac = *cal;
    return cal->valid;
}

// ---- Writing a user stick calibration (DM_SW2_CALIBRATE: switch2_ops_apple.m) ----
// The user calibration of a stick slot is 11 bytes, the first slot's at 0x1FC040 and the second's at 0x1FC080: the marker B2 A1 (Switch 1's user-calibration marker), then the
// 9 bytes s2_cal_parse reads, which is why the reads start at 0x1FC042 and 0x1FC082 (SDL's SDL_hidapi_switch2.c and Linux's hid-nintendo.c read both there and check the marker
// the same way; no console-calibrated controller has been seen to confirm the second: a Pro Controller 2 never calibrated on a console holds 0xFF at both). Its
// sector 0x1FC000..0x1FCFFF holds only user calibration (ndeadly/switch2_controller_research memory_layout.md: motion at 0x1FC000, the sticks after it), all 0xFF until a
// calibration is written. Command 0x02: subcommand 0x05 writes (length, 0x7E, 0, 0, address, data; addresses below 0x1F5000 are refused), 0x03 erases the 0x1000-byte sector
// holding an address to 0xFF (0, 0, 0, 0, address). Whether a write over bytes that are not 0xFF needs the erase first is documented nowhere, so the host writes straight only
// into a blank block and otherwise erases the sector and writes it back whole (only once the sector reads blank: an answered erase is not proof of one), then reads
// everything back.
enum { S2_SUB_MEMORY_ERASE = 0x03, S2_SUB_MEMORY_WRITE = 0x05 };
#define S2_ADDR_USER_CAL_SECTOR 0x001FC000u
#define S2_SECTOR_SIZE 0x1000u
#define S2_USER_STICK1_OFF 0x40u   // the first stick slot's block in the sector (marker at 0x1FC040, calibration at S2_ADDR_USER_STICK1)
#define S2_USER_STICK2_OFF 0x80u   // the second's (marker at 0x1FC080, calibration at S2_ADDR_USER_STICK2)
static inline uint32_t s2_user_slot_off(int slot) { return slot ? S2_USER_STICK2_OFF : S2_USER_STICK1_OFF; }
#define S2_USER_CAL_LEN 11
static inline int s2_all_ff(const uint8_t *d, size_t n) { for (size_t i = 0; i < n; i++) if (d[i] != 0xFF) return 0; return 1; }
// A calibration as the 9 bytes s2_cal_parse reads: centre, travel above, travel below, each pair packed x | y << 12, little endian
static inline void s2_cal_pack(const s2_cal *c, uint8_t out[9]) {
    float v[6] = {c->cx, c->cy, c->maxx, c->maxy, c->minx, c->miny};
    for (int i = 0; i < 3; i++) {
        uint32_t x = (uint32_t)fminf(fmaxf(roundf(v[2 * i]), 0.f), 4095.f), y = (uint32_t)fminf(fmaxf(roundf(v[2 * i + 1]), 0.f), 4095.f), p = x | y << 12;
        out[3 * i] = (uint8_t)p; out[3 * i + 1] = (uint8_t)(p >> 8); out[3 * i + 2] = (uint8_t)(p >> 16);
    }
}
static inline void s2_user_cal_block(const s2_cal *c, uint8_t out[S2_USER_CAL_LEN]) { out[0] = 0xB2; out[1] = 0xA1; s2_cal_pack(c, out + 2); }
static inline int s2_user_cal_marked(const uint8_t *d) { return d[0] == 0xB2 && d[1] == 0xA1; }
// The calibration with its centre moved to (cx, cy) and the same end stops: travel is measured from the centre, so what the centre gains one side loses the other.
// 0 when c is not a calibration read from the controller (the defaults are no travel of this stick's) or the new travel would not be one (s2_cal_parse's rule)
static inline int s2_cal_recentre(const s2_cal *c, float cx, float cy, s2_cal *out) {
    if (!c || !c->valid) return 0;
    cx = roundf(cx); cy = roundf(cy);
    float dx = cx - c->cx, dy = cy - c->cy;
    out->cx = cx; out->cy = cy; out->dead = c->dead; out->dead_set = c->dead_set;   // the dead zone is the stick's (s2_params_dead, or set here), not its calibration's
    out->maxx = c->maxx - dx; out->minx = c->minx + dx; out->maxy = c->maxy - dy; out->miny = c->miny + dy;
    out->valid = out->maxx > 100 && out->maxy > 100 && out->minx > 100 && out->miny > 100;
    return out->valid;
}
// Where a released stick rests: S2_STICK_REST_MS of reports in which neither axis moved more than S2_STICK_REST_SPREAD counts (a touch starts it over), averaged.
// Returns 1 with the rest in out
#define S2_STICK_REST_MS 2000u
#define S2_STICK_REST_SPREAD 24
#define S2_STICK_REST_MAX 300.f    // a rest farther than this from the calibrated centre (a quarter of the travel) is a held stick, not drift: nothing is written
typedef struct { int n; uint32_t t0; uint16_t lo[2], hi[2]; uint64_t sum[2]; } s2_stick_rest;
// The same for hold_ms of reports (S2_STICK_REST_MS is the 2 s of the DM_SW2_CALIBRATE write)
static inline int s2_stick_rest_update_for(s2_stick_rest *r, uint16_t x, uint16_t y, uint32_t ms, uint32_t hold_ms, float out[2]) {
    uint16_t v[2] = {x, y};
    if (r->n) for (int i = 0; i < 2; i++) {
        uint16_t lo = v[i] < r->lo[i] ? v[i] : r->lo[i], hi = v[i] > r->hi[i] ? v[i] : r->hi[i];
        if (hi - lo > S2_STICK_REST_SPREAD) { r->n = 0; break; }
        r->lo[i] = lo; r->hi[i] = hi;
    }
    if (!r->n) { r->t0 = ms; for (int i = 0; i < 2; i++) { r->lo[i] = r->hi[i] = v[i]; r->sum[i] = 0; } }
    r->n++; r->sum[0] += x; r->sum[1] += y;
    if (ms - r->t0 < hold_ms || r->n < 10) return 0;
    out[0] = (float)r->sum[0] / (float)r->n; out[1] = (float)r->sum[1] / (float)r->n;
    return 1;
}
static inline int s2_stick_rest_update(s2_stick_rest *r, uint16_t x, uint16_t y, uint32_t ms, float out[2]) {
    return s2_stick_rest_update_for(r, x, y, ms, S2_STICK_REST_MS, out);
}
static inline int s2_stick_rest_near(const s2_cal *c, float x, float y) { return fabsf(x - c->cx) <= S2_STICK_REST_MAX && fabsf(y - c->cy) <= S2_STICK_REST_MAX; }
// A release for the stick tester: the stick goes more than S2_RELEASE_AWAY counts from c's centre on either axis, then rests closer than that for S2_RELEASE_HOLD_MS (milliseconds of the controller's clock).
// Returns 1 once per release with the averaged rest in out, then waits for the next push; while the stick is away its rest window starts over
#define S2_RELEASE_AWAY 300
#define S2_RELEASE_HOLD_MS 300u
typedef struct { int away; s2_stick_rest rest; } s2_release;
static inline int s2_release_update(s2_release *r, const s2_cal *c, uint16_t x, uint16_t y, uint32_t ms, float out[2]) {
    if (fabsf((float)x - c->cx) > S2_RELEASE_AWAY || fabsf((float)y - c->cy) > S2_RELEASE_AWAY) { r->away = 1; r->rest.n = 0; return 0; }
    if (!r->away) { r->rest.n = 0; return 0; }
    if (!s2_stick_rest_update_for(&r->rest, x, y, ms, S2_RELEASE_HOLD_MS, out)) return 0;
    r->away = 0; r->rest.n = 0;
    return 1;
}
// The edge of a stick for a new calibration: the furthest offset from c's centre in each direction, in counts (up: right and up, down: left and down; zero-initialised to start)
#define S2_REACH_MIN_FRAC 0.7f     // a reach under this share of the limits' travel (the factory calibration's) in that direction is a stick not rotated all the way
#define S2_REACH_MAX_FRAC 1.25f    // over this share of the limits' travel in any direction is not this stick's edge
#define S2_REACH_TRIM 0.97f        // the new travel is this share of the reach, so the edge reads full tilt
#define S2_REACH_SHORT_RIGHT 1
#define S2_REACH_SHORT_LEFT 2
#define S2_REACH_SHORT_UP 4
#define S2_REACH_SHORT_DOWN 8
#define S2_REACH_TOO_FAR 16
typedef struct { float up[2], down[2]; } s2_reach;
static inline void s2_reach_update(s2_reach *r, const s2_cal *c, uint16_t x, uint16_t y) {
    float dx = (float)x - c->cx, dy = (float)y - c->cy;
    if (dx > r->up[0]) r->up[0] = dx;
    if (-dx > r->down[0]) r->down[0] = -dx;
    if (dy > r->up[1]) r->up[1] = dy;
    if (-dy > r->down[1]) r->down[1] = -dy;
}
// The S2_REACH_SHORT_ bits of the directions whose reach is under S2_REACH_MIN_FRAC of limits' travel that way (0: every way far enough)
static inline int s2_reach_short(const s2_reach *r, const s2_cal *limits) {
    int f = 0;
    if (r->up[0] < S2_REACH_MIN_FRAC * limits->maxx) f |= S2_REACH_SHORT_RIGHT;
    if (r->down[0] < S2_REACH_MIN_FRAC * limits->minx) f |= S2_REACH_SHORT_LEFT;
    if (r->up[1] < S2_REACH_MIN_FRAC * limits->maxy) f |= S2_REACH_SHORT_UP;
    if (r->down[1] < S2_REACH_MIN_FRAC * limits->miny) f |= S2_REACH_SHORT_DOWN;
    return f;
}
// The calibration with c's centre (the one the reach was measured from) and the reach, trimmed, as travel; out is written only when this returns 0. Otherwise the S2_REACH_
// bits of what is wrong, judged against limits' travel: the factory calibration's, since a stored user calibration may be the short travel being replaced (all four SHORT
// bits when the result would not be a calibration by s2_cal_parse's rule)
static inline int s2_reach_travel(const s2_reach *r, const s2_cal *c, const s2_cal *limits, s2_cal *out) {
    int f = s2_reach_short(r, limits);
    if (r->up[0] > S2_REACH_MAX_FRAC * limits->maxx || r->down[0] > S2_REACH_MAX_FRAC * limits->minx ||
        r->up[1] > S2_REACH_MAX_FRAC * limits->maxy || r->down[1] > S2_REACH_MAX_FRAC * limits->miny) f |= S2_REACH_TOO_FAR;
    if (f) return f;
    s2_cal t; t.cx = c->cx; t.cy = c->cy; t.dead = c->dead; t.dead_set = c->dead_set;
    t.maxx = r->up[0] * S2_REACH_TRIM; t.minx = r->down[0] * S2_REACH_TRIM; t.maxy = r->up[1] * S2_REACH_TRIM; t.miny = r->down[1] * S2_REACH_TRIM;
    t.valid = t.maxx > 100 && t.maxy > 100 && t.minx > 100 && t.miny > 100;
    if (!t.valid) return S2_REACH_SHORT_RIGHT | S2_REACH_SHORT_LEFT | S2_REACH_SHORT_UP | S2_REACH_SHORT_DOWN;
    *out = t;
    return 0;
}
// An offset from the centre as a share of the travel that way (d >= 0: up, else down; a travel under 1 count counts as 1)
static inline float s2_share(float d, float up, float down) { return d / fmaxf(d >= 0 ? up : down, 1.f); }
// The edges step's turns around the stick's edge: the angle swept while the stick is at least S2_TURN_SHARE of its travel out (x, y: s2_share each way, y up), signed so a
// still stick's jitter and a turn back cancel out; a stick pulled in starts the angle over. Returns the most turns reached so far, at most S2_TURNS_WANTED
#define S2_TURN_SHARE 0.6f
#define S2_TURNS_WANTED 2.f
typedef struct { int have; float last, winding, turns; } s2_turns;
static inline float s2_turns_update(s2_turns *t, float x, float y) {
    const float pi = 3.14159265f;
    if (hypotf(x, y) < S2_TURN_SHARE) { t->have = 0; return t->turns; }
    float a = atan2f(y, x);
    if (t->have) {
        float d = a - t->last;
        if (d > pi) d -= 2 * pi; else if (d < -pi) d += 2 * pi;
        t->winding += d;
        float n = fminf(S2_TURNS_WANTED, fabsf(t->winding) / (2 * pi));
        if (n > t->turns) t->turns = n;
    }
    t->last = a; t->have = 1;
    return t->turns;
}
// Payloads of the write (returns its length, 0 when the data does not fit a command) and of the erase (1, or 0 when refused). Neither is built for an address below
// S2_WRITE_FLOOR: the controller refuses those, and the host never sends one
#define S2_WRITE_FLOOR 0x001F5000u
static inline size_t s2_memory_write_payload(uint8_t *out, size_t cap, uint32_t addr, const uint8_t *data, size_t n) {
    if (!out || !data || n == 0 || n > 0x80 || cap < 8 + n || 8 + n > 0xFF || addr < S2_WRITE_FLOOR) return 0;
    s2_memory_payload(out, (uint8_t)n, addr); memcpy(out + 8, data, n);
    return 8 + n;
}
static inline int s2_memory_erase_payload(uint8_t out[8], uint32_t addr) {
    if (!out || addr < S2_WRITE_FLOOR) return 0;
    out[0] = out[1] = out[2] = out[3] = 0;
    out[4] = (uint8_t)addr; out[5] = (uint8_t)(addr >> 8); out[6] = (uint8_t)(addr >> 16); out[7] = (uint8_t)(addr >> 24);
    return 1;
}

// ---- What else a controller tells and does (the Controller menu and panel; ndeadly/switch2_controller_research commands.md and memory_layout.md, each checked on a Pro Controller 2) ----
// Commands: the firmware version (0x10 0x01, no payload); the player lights flashing (0x09 0x08: 1 on, 0 off, 8 bytes); a vibration sample (0x0A 0x02: its id, 4 bytes; 2 is
// the console's "search for controllers" tone, 1 a low buzz of about a second); power off (0x06 0x02, 12 zero bytes: the console sends it over USB when it sleeps docked; over
// Bluetooth the controller answers, disconnects and goes dark, and a button press wakes it)
enum { S2_CMD_POWER = 0x06, S2_CMD_VIBRATION = 0x0A, S2_CMD_FIRMWARE = 0x10 };
enum { S2_SUB_POWER_OFF = 0x02, S2_SUB_LEDS_FLASH = 0x08, S2_SUB_VIB_SAMPLE = 0x02, S2_SUB_FIRMWARE_VERSION = 0x01 };
enum { S2_SAMPLE_BUZZ = 1, S2_SAMPLE_SEARCH = 2 };
#define S2_POWER_OFF_LEN 12
#define S2_LEDS_FLASH_LEN 8
#define S2_VIB_SAMPLE_LEN 4
#define S2_CMD_REPLY_DATA 8   // a command reply's data after its 8-byte header (a memory read's starts at S2_REPLY_DATA)
// The firmware version reply's data: the controller's version, its type (0 Joy-Con L, 1 Joy-Con R, 2 Pro Controller, 3 GameCube), the Bluetooth patch, and on a Pro Controller with
// updated firmware the audio jack's DSP firmware (FF FF FF without it). A Pro Controller 2 answered 02 01 04 02 0c 00 00 00 00 02 03 00: 2.1.4, Bluetooth 12.0.0, DSP 0.2.3
typedef struct { uint8_t fw[3], type, bt[3], dsp[3]; int has_dsp; } s2_firmware;
static inline int s2_firmware_parse(const uint8_t *d, size_t n, s2_firmware *f) {
    if (f) memset(f, 0, sizeof *f);
    if (!d || !f || n < 7) return 0;
    memcpy(f->fw, d, 3); f->type = d[3]; memcpy(f->bt, d + 4, 3);
    if (n >= 11 && !(d[8] == 0xFF && d[9] == 0xFF && d[10] == 0xFF)) { memcpy(f->dsp, d + 8, 3); f->has_dsp = 1; }
    return 1;
}
// "2.1.4" and, with the DSP firmware, " (DSP 0.2.3)"
static inline void s2_firmware_text(const s2_firmware *f, char *out, size_t cap) {
    if (f->has_dsp) snprintf(out, cap, "%u.%u.%u (DSP %u.%u.%u)", f->fw[0], f->fw[1], f->fw[2], f->dsp[0], f->dsp[1], f->dsp[2]);
    else snprintf(out, cap, "%u.%u.%u", f->fw[0], f->fw[1], f->fw[2]);
}
// The colours in the identity block (S2_ADDR_INFO): body at 0x19, buttons 0x1C, highlight 0x1F, grip 0x22, each red, green, blue. 0 when the block is short or blank there
enum { S2_COLOUR_BODY, S2_COLOUR_BUTTONS, S2_COLOUR_HIGHLIGHT, S2_COLOUR_GRIP };
static inline int s2_info_colours(const uint8_t *d, size_t n, uint8_t out[4][3]) {
    if (!d || n < 0x25) return 0;
    for (int i = 0; i < 4; i++) memcpy(out[i], d + 0x19 + 3 * i, 3);
    return !(out[0][0] == 0xFF && out[0][1] == 0xFF && out[0][2] == 0xFF);
}
// The pairing table (S2_ADDR_PAIRINGS): a count, then from 8 an entry of 0x28 bytes per host, its address first (as s2_pair_host_payload sends it, little endian) and its link
// key at 0x12. Only the count and whether host is among the addresses are taken: the keys are secrets and nothing here keeps them. -1 for a blank or unreadable table
#define S2_ADDR_PAIRINGS 0x001FA000u
#define S2_PAIRINGS_READ (8 + 0x28 * 4)   // enough for four hosts
static inline int s2_pairings(const uint8_t *d, size_t n, const uint8_t host[6], int *has_host) {
    if (has_host) *has_host = 0;
    if (!d || n < 1 || d[0] == 0xFF) return -1;
    int count = d[0];
    for (int i = 0; i < count && host && has_host; i++) {
        size_t at = 8 + (size_t)0x28 * (size_t)i;
        if (at + 6 > n) break;
        if (!memcmp(d + at, host, 6)) *has_host = 1;
    }
    return count;
}
// The battery level, about: 0x1FB04A holds ten descending 16-bit values (a Pro Controller 2: 3737, 3540, 3404, 3285, 3216, 3174, 3069, 3063, 2986, 2730), in the range of the
// battery voltage the input report gives (3450 mV on one), read as the controller's thresholds for 100, 90 .. 10 %. That reading is inferred from their shape, not documented,
// so the level is shown as "about". The table is per model (memory_layout.md: the same on every controller of a type). 0 for a table that is not of that shape
#define S2_ADDR_BATTERY_TABLE 0x001FB04Au
#define S2_BATTERY_STEPS 10
static inline int s2_battery_table(const uint8_t *d, size_t n, uint16_t t[S2_BATTERY_STEPS]) {
    if (!d || n < 2 * S2_BATTERY_STEPS) return 0;
    for (int i = 0; i < S2_BATTERY_STEPS; i++) {
        t[i] = s2_u16(d + 2 * i);
        if (t[i] < 2000 || t[i] > 4500 || (i && t[i] >= t[i - 1])) return 0;
    }
    return 1;
}
// The level for mv between the thresholds, 0..100; -1 without a table or a reading
static inline int s2_battery_level(const uint16_t t[S2_BATTERY_STEPS], int have_table, unsigned mv) {
    if (!have_table || !mv) return -1;
    if (mv >= t[0]) return 100;
    for (int i = 0; i + 1 < S2_BATTERY_STEPS; i++)
        if (mv >= t[i + 1]) return 100 - 10 * i - (int)lroundf(10.f * (float)(t[i] - mv) / (float)(t[i] - t[i + 1]));
    return 0;   // below the last threshold (10 %)
}

// Player LED patterns of the console for players 1..8
static const uint8_t s2_led_pattern[8] = {0x01, 0x03, 0x07, 0x0F, 0x09, 0x05, 0x0D, 0x06};

// ---- One controller (one Bluetooth device) and the pad a player holds (one or two of them) ----

typedef struct { int have; uint16_t pid; s2_report r; s2_cal cal[2]; } s2_dev;   // cal[0]: the first stick slot (a Joy-Con's only stick), cal[1]: the second (Pro Controller 2's right stick)
typedef struct { s2_dev pro, left, right; } s2_pad_state;                       // a Pro Controller 2 in pro, or Joy-Con 2s in left / right

// A device's own buttons as NpadButtons. A Joy-Con held on its own (alone: 1) is used sideways, so its rail buttons are the shoulder buttons and its stick the left stick.
static inline uint64_t s2_buttons(uint32_t b, int joycon, int alone) {
    uint64_t m = 0;
    if (b & S2_A) m |= DM_BTN_A; if (b & S2_B) m |= DM_BTN_B; if (b & S2_X) m |= DM_BTN_X; if (b & S2_Y) m |= DM_BTN_Y;
    if (b & S2_L) m |= DM_BTN_L; if (b & S2_R) m |= DM_BTN_R; if (b & S2_ZL) m |= DM_BTN_ZL; if (b & S2_ZR) m |= DM_BTN_ZR;
    if (b & S2_PLUS) m |= DM_BTN_PLUS; if (b & S2_MINUS) m |= DM_BTN_MINUS; if (b & S2_LSTICK) m |= DM_BTN_LS; if (b & S2_RSTICK) m |= DM_BTN_RS;
    if (b & S2_LEFT) m |= DM_BTN_LEFT; if (b & S2_UP) m |= DM_BTN_UP; if (b & S2_RIGHT) m |= DM_BTN_RIGHT; if (b & S2_DOWN) m |= DM_BTN_DOWN;
    if (b & S2_GL) m |= DM_BTN_GL; if (b & S2_GR) m |= DM_BTN_GR;
    if (joycon && alone) {
        if (b & (S2_SL_L | S2_SL_R)) m |= DM_BTN_L;
        if (b & (S2_SR_L | S2_SR_R)) m |= DM_BTN_R;
    }
    return m;
}

// The pad's buttons and sticks (-32767..32767, y up): a Pro Controller 2's as they are; two Joy-Cons together are a Pro Controller (the left's stick is the left stick, the
// right's the right stick); one Joy-Con alone is used sideways. Returns 0 when the pad holds no controller.
static inline int s2_pad_input(const s2_pad_state *p, uint64_t *buttons, int32_t st[4]) {
    float x, y; uint64_t m = 0; st[0] = st[1] = st[2] = st[3] = 0;
#define STICK(i, side, dev, c, rx_, ry_) do { \
    const s2_cal *cal_ = &(dev)->cal[c]; \
    s2_cal_apply_dead(cal_, rx_, ry_, stick_deadzone_for(side, s2_cal_default_dead(cal_)), &x, &y); \
    st[i] = (int32_t)lrintf(x * DM_STICK_MAX); st[(i) + 1] = (int32_t)lrintf(y * DM_STICK_MAX); \
} while (0)
    if (p->pro.have) {
        m = s2_buttons(p->pro.r.buttons, 0, 0);
        STICK(0, 0, &p->pro, 0, p->pro.r.lx, p->pro.r.ly); STICK(2, 1, &p->pro, 1, p->pro.r.rx, p->pro.r.ry);
    } else if (p->left.have && p->right.have) {
        m = s2_buttons(p->left.r.buttons, 1, 0) | s2_buttons(p->right.r.buttons, 1, 0);
        STICK(0, 0, &p->left, 0, p->left.r.lx, p->left.r.ly); STICK(2, 1, &p->right, 0, p->right.r.rx, p->right.r.ry);
    } else if (p->left.have) {
        m = s2_buttons(p->left.r.buttons, 1, 1); STICK(0, 0, &p->left, 0, p->left.r.lx, p->left.r.ly);
    } else if (p->right.have) {
        m = s2_buttons(p->right.r.buttons, 1, 1); STICK(0, 1, &p->right, 0, p->right.r.rx, p->right.r.ry);   // sideways, its stick is the left stick
    } else return 0;
#undef STICK
    *buttons = m;
    return 1;
}

// The pad's Home, Capture, A and B as raw buttons of its controllers (the Home hold-to-quit prompt and Capture screenshot hook read them)
static inline int s2_pad_home(const s2_pad_state *p) { return ((p->pro.have ? p->pro.r.buttons : 0) | (p->left.have ? p->left.r.buttons : 0) | (p->right.have ? p->right.r.buttons : 0)) & S2_HOME ? 1 : 0; }
static inline int s2_pad_capture(const s2_pad_state *p) { return ((p->pro.have ? p->pro.r.buttons : 0) | (p->left.have ? p->left.r.buttons : 0) | (p->right.have ? p->right.r.buttons : 0)) & S2_CAPTURE ? 1 : 0; }
static inline void s2_pad_ab(const s2_pad_state *p, int *a, int *b) {
    uint32_t m = (p->pro.have ? p->pro.r.buttons : 0) | (p->right.have ? p->right.r.buttons : 0);   // A and B are on the right side (a left Joy-Con alone has none: the prompt also takes the keyboard)
    *a |= (m & S2_A) != 0; *b |= (m & S2_B) != 0;
}

// Rumble. Each controller lists its own vibration channel: the right Joy-Con 2's is S2_UUID_VIB_JOYCON_R, the left one's S2_UUID_VIB_JOYCON_L (it has no FA19B0FB; this one takes its
// place in its channel list), the Pro Controller 2's S2_UUID_VIB_PRO (from the notes, untested). The report is a zero byte, then a 16-byte block per actuator (a Joy-Con 2 has one; the
// Pro Controller 2's second block is its right grip): 0x40 | the number of samples (1 to 3) << 4 | a 4-bit sequence, then that many five-byte samples, played in turn (0x50 plays
// only the first of three: the Switch 2's own encoder sets the count). A sample is two bands, low then high, each a 10-bit frequency code
// and a 10-bit amplitude, 40 bits little endian. The frequency code is logarithmic, 96 steps an octave with code 333 at 110 Hz (about 9.9 Hz at 0, 16 kHz at 1023): the Switch 2's own
// conversion from a game's VibrationValue. The amplitude is linear, 1023 at full. (An earlier reading of the code as plain hertz played every effect 3 to 5 times too low.)
#define S2_UUID_VIB_JOYCON_R "FA19B0FB-CD1F-46A7-84A1-BBB09E00C149"
#define S2_UUID_VIB_JOYCON_L "289326CB-A471-485D-A8F4-240C14F18241"
#define S2_UUID_VIB_PRO      "CC483F51-9258-427D-A939-630C31F72B05"

// The console's own command path, for Joy-Con 2s that take only it. The console sends its commands on the "vibration + command" channel (GATT handle 0x0016, one UUID per
// controller type) as a report: 0x00, a 16-byte rumble block, then the 8-byte command header and its payload; replies still come on S2_UUID_CMD_RSP. Nintendo's Joy-Con 2s also
// take bare commands on S2_UUID_CMD_WR, which the host uses first; some third-party ones (a NYXI Hyperion 3, advertising as a Joy-Con 2: 0x0553, 057E:2066 / 2067) answer only
// here. Such a controller also sends only its side report (handle 0x000E: 0x07 left, 0x08 right), never the common 63-byte report on S2_UUID_INPUT, and it ends the connection
// about 30 s after it is made unless the host is subscribed to that side report. Pro Controller 2's side report (0x09) is not mapped yet.
#define S2_UUID_VC_JOYCON_R   "65A724B3-F1E7-4A61-8078-A342376B27FF"
#define S2_UUID_VC_JOYCON_L   "CE49A830-DCED-48AE-931E-C8CF88AADBEA"
#define S2_UUID_SIDE_JOYCON_R "D5A9E01E-2FFC-4CCA-B20C-8B67142BF442"
#define S2_UUID_SIDE_JOYCON_L "CC1BBBB5-7354-4D32-A716-A81CB241A32A"
#define S2_VC_PREFIX 17   // the report ID 0x00 and the idle rumble block before the command
static inline size_t s2_command_vc(uint8_t *out, size_t cap, uint8_t cmd, uint8_t sub, const uint8_t *payload, size_t n) {
    if (!out || cap < S2_VC_PREFIX) return 0;
    size_t k = s2_command(out + S2_VC_PREFIX, cap - S2_VC_PREFIX, cmd, sub, payload, n);
    if (!k) return 0;
    memset(out, 0, S2_VC_PREFIX);
    return S2_VC_PREFIX + k;
}

// A Joy-Con's side report (63 bytes, report ID omitted) rewritten as the common report s2_report_parse reads. Layout (novakpetya/linux-switch2 PROTOCOL.md, sections 13-27,
// checked on a Hyperion 3): 0 counter, 1 power, 2 and 3 buttons, 5..7 the Joy-Con's one stick (packed 12-bit, as the common report packs it), then a motion length byte (0x0F on
// a right Joy-Con, after its NFC state byte; 0x0E on a left one) and that many bytes of motion. The compact 30-byte form (the only form seen over BLE on a Mac) holds bit fields
// little-endian across the payload: a u12 sample time (800 Hz: 24 ticks per 30 ms report), the orientation as a smallest-three quaternion (selector at bit 32, three u25 components
// at bits 41, 72 and 103, each (2 raw / (2^25 - 1) - 1) / sqrt 2, the omitted one positive) and the accelerometer as s16 at bits 144, 176 and 208 (~4096 per g). It has no gyro:
// the angular rate is the change of orientation between two reports, 2 (conj(q_before) q_now).xyz / dt, in the controller's own axes. The axes are the common report's (X Y Z,
// + + +), so the values go into its motion block as they are, the gyro in the host's raw unit (gyro_rad: radians per count).
typedef struct { float q[4]; int st, have; } s2_side_motion;   // the last compact orientation (w x y z) and its sample time
static inline uint64_t s2_bitfield(const uint8_t *p, int start, int n) { uint64_t v = 0; for (int i = 0; i < n; i++) { int b = start + i; if (p[b >> 3] >> (b & 7) & 1) v |= 1ull << i; } return v; }
static inline int16_t s2_clamp16(float v) { return (int16_t)(!isfinite(v) ? 0 : v > 32767.f ? 32767 : v < -32767.f ? -32767 : (int)lrintf(v)); }
static inline void s2_side_quat(const uint8_t *m, float q[4]) {
    static const int at[3] = {41, 72, 103}, ord[4][4] = {{0, 1, 2, 3}, {1, 2, 3, 0}, {2, 3, 0, 1}, {3, 0, 1, 2}};
    int sel = (int)s2_bitfield(m, 32, 2); float c[3], k[4] = {0};
    for (int i = 0; i < 3; i++) c[i] = (2.f * (float)s2_bitfield(m, at[i], 25) / (float)((1u << 25) - 1) - 1.f) / 1.41421356f;
    for (int i = 0; i < 3; i++) k[ord[sel][i]] = c[i];
    k[ord[sel][3]] = sqrtf(fmaxf(0.f, 1.f - c[0] * c[0] - c[1] * c[1] - c[2] * c[2]));
    q[0] = k[3]; q[1] = k[0]; q[2] = k[1]; q[3] = k[2];
}
static inline int s2_side_to_common(const uint8_t *d, size_t n, int right, uint32_t clock_ms, float gyro_rad, s2_side_motion *sm, uint8_t out[63]) {
    if (!d || !out || n < 8) return 0;
    memset(out, 0, 63);
    uint32_t btn = 0xE0000000u;
    static const uint32_t r2[8] = {S2_B, S2_A, S2_Y, S2_X, S2_R, S2_ZR, S2_PLUS, S2_RSTICK}, r3[8] = {S2_HOME, 0, S2_GR, 0, S2_C, 0, S2_SR_R, S2_SL_R};
    static const uint32_t l2[8] = {S2_DOWN, S2_RIGHT, S2_LEFT, S2_UP, S2_L, S2_ZL, S2_MINUS, S2_LSTICK}, l3[8] = {S2_CAPTURE, 0, S2_GL, 0, 0, 0, S2_SR_L, S2_SL_L};
    for (int i = 0; i < 8; i++) { if (d[2] >> i & 1) btn |= right ? r2[i] : l2[i]; if (d[3] >> i & 1) btn |= right ? r3[i] : l3[i]; }
    memcpy(out, &clock_ms, 4); memcpy(out + 4, &btn, 4);
    memcpy(out + (right ? 13 : 10), d + 5, 3);
    size_t lo = right ? 0x0F : 0x0E; size_t ml = n > lo ? d[lo] : 0;
    if (ml != 30 || n < lo + 1 + ml) return 1;
    const uint8_t *m = d + lo + 1; int16_t raw[6] = {0};
    int st = (int)s2_bitfield(m, 0, 12); float q[4];
    for (int i = 0; i < 3; i++) raw[i] = (int16_t)s2_bitfield(m, 144 + 32 * i, 16);
    s2_side_quat(m, q);
    if (sm && sm->have) {
        float dt = (float)((st - sm->st) & 0xFFF) * 0.00125f; const float *a = sm->q;
        if (a[0] * q[0] + a[1] * q[1] + a[2] * q[2] + a[3] * q[3] < 0) for (int i = 0; i < 4; i++) q[i] = -q[i];
        if (dt > 0.f && dt < 0.25f && gyro_rad > 0.f) {
            float x = a[0] * q[1] - a[1] * q[0] - a[2] * q[3] + a[3] * q[2];
            float y = a[0] * q[2] + a[1] * q[3] - a[2] * q[0] - a[3] * q[1];
            float z = a[0] * q[3] - a[1] * q[2] + a[2] * q[1] - a[3] * q[0];
            float k = 2.f / dt / gyro_rad;
            raw[3] = s2_clamp16(k * x); raw[4] = s2_clamp16(k * y); raw[5] = s2_clamp16(k * z);
        }
    }
    if (sm) { memcpy(sm->q, q, sizeof sm->q); sm->st = st; sm->have = 1; }
    memcpy(out + 0x30, raw, sizeof raw);
    return 1;
}
typedef struct { uint16_t lf_hz, lf_amp, hf_hz, hf_amp; } s2_haptic;   // *_hz: the frequency code (s2_freq_code), *_amp: 0..1023
static inline void s2_haptic_pack(const s2_haptic *v, uint8_t out[5]) {
    uint64_t x = (uint64_t)(v->lf_hz & 0x3FF) | (uint64_t)(v->lf_amp & 0x3FF) << 10 | (uint64_t)(v->hf_hz & 0x3FF) << 20 | (uint64_t)(v->hf_amp & 0x3FF) << 30;
    for (int i = 0; i < 5; i++) out[i] = (uint8_t)(x >> (8 * i));
}
static inline float s2_freq_hz(uint16_t code) { return 110.f * exp2f(((float)code - 333.f) / 96.f); }
// Hz to code as the console rounds it (checked against its own encoder on 200,000 random values): the hertz clamped to 9.935..16034, the code truncated, then of it and the next one
// the one whose frequency is nearer
static inline uint16_t s2_freq_code(float hz) {
    if (!(hz >= 9.935f)) hz = 9.935f; if (hz > 16034.f) hz = 16034.f;
    int c = (int)(96.f * log2f(hz) - 318.0105285644531f);
    if (c > 0x3FE) return (uint16_t)(c > 0x3FF ? 0x3FF : c);
    if (c < 0) c = 0;
    return (uint16_t)(fabsf(s2_freq_hz((uint16_t)(c + 1)) - hz) < fabsf(s2_freq_hz((uint16_t)c) - hz) ? c + 1 : c);
}
// 0..1 to 0..1023 the same way: truncated, then the nearer of it and the next
static inline uint16_t s2_amp_code(float a) {
    if (!(a > 0.f)) a = 0.f; if (a > 1.f) a = 1.f;
    int c = (int)(a * 1023.f); if (c > 0x3FE) return 0x3FF;
    return (uint16_t)(fabsf((float)(c + 1) / 1023.f - a) < fabsf((float)c / 1023.f - a) ? c + 1 : c);
}
// The console's total-strength limit for one sample: both bands scaled by 0.98, or so that they add up to 0.98 when they add up to more than 1
static inline void s2_rumble_cap(float *low, float *high) { float sum = *low + *high, k = sum > 1.f ? 0.98f / sum : 0.98f; *low *= k; *high *= k; }
// A game's vibration (amplitudes 0..1, frequencies in Hz) as a sample, coded as the console codes it
static inline s2_haptic s2_haptic_from(float amp_low, float freq_low, float amp_high, float freq_high) {
    s2_haptic v = {s2_freq_code(freq_low), s2_amp_code(amp_low), s2_freq_code(freq_high), s2_amp_code(amp_high)};
    return v;
}
static inline int s2_haptic_on(const s2_haptic *v) { return v->lf_amp || v->hf_amp; }
// Three samples per block, each its own (HD rumble: the game's values at 5 ms steps instead of one value repeated); the header says three
static inline size_t s2_rumble_packet3(uint8_t out[33], const s2_haptic first[3], const s2_haptic second[3], uint8_t seq) {
    size_t o = 0; out[o++] = 0x00;
    for (int blk = 0; blk < 2; blk++) { out[o++] = (uint8_t)(0x40 | 3 << 4 | (seq & 0x0F)); for (int i = 0; i < 3; i++) { s2_haptic_pack(blk ? &second[i] : &first[i], out + o); o += 5; } }
    return o;
}
// What one controller of a pad plays from the player's two motors (m[0] left, m[1] right, the full-key handles): a Pro Controller 2 both, one per block (its two grips); a Joy-Con of
// a pair its own side's, in both blocks; a Joy-Con alone (the whole pad, held sideways) the stronger of the two in each band
static inline void s2_rumble_pick(const s2_pad_state *p, const s2_dev *dev, const s2_haptic m[2], s2_haptic *a, s2_haptic *b) {
    if (dev == &p->pro) { *a = m[0]; *b = m[1]; return; }
    int right = dev == &p->right;
    if ((right ? p->left.have : p->right.have)) { *a = *b = m[right]; return; }
    s2_haptic v = m[0];
    if (m[1].lf_amp > v.lf_amp) { v.lf_amp = m[1].lf_amp; v.lf_hz = m[1].lf_hz; }
    if (m[1].hf_amp > v.hf_amp) { v.hf_amp = m[1].hf_amp; v.hf_hz = m[1].hf_hz; }
    *a = *b = v;
}
// The motors s2_rumble_pick reads for that controller: bit 0 left, bit 1 right
static inline unsigned s2_rumble_motors(const s2_pad_state *p, const s2_dev *dev) {
    if (dev == &p->pro) return 3;
    int right = dev == &p->right;
    return (right ? p->left.have : p->right.have) ? 1u << right : 3;
}

// Rumble timing. A game sets its vibration about every 5 ms and holds each value until the next, so a value set for one step is a 5 ms pulse; a packet's three samples are three
// such 5 ms slots. Each value the game sets plays once, in the first slot that ends after it was set, so a one-step pulse stays one sample long and no value is skipped. Without it
// a pulse lasts until the next packet (one to three samples), which doubles the energy of a run of short pulses. A slot with no new value repeats the one before. Values that pile
// up (a game setting them faster than one per slot) wait their turn, but none waits more than S2_RUMBLE_BACKLOG slots: an older one is passed over for a newer one then.
// The host records the player's values with their times (s2_rumble_log_add); each controller keeps its own place (s2_rumble_cursor) and takes its slots in time order.
#define S2_RUMBLE_SLOT_NS 5000000ull
#define S2_RUMBLE_BACKLOG 5
#define S2_RUMBLE_LOG 64
typedef struct { uint64_t t[S2_RUMBLE_LOG]; s2_haptic m[S2_RUMBLE_LOG][2]; uint64_t n; } s2_rumble_log;   // a player's values (both motors) and when each was set, oldest first
typedef struct { uint64_t next, end; s2_haptic now[2]; } s2_rumble_cursor;   // the first value not yet played, the end of the last slot, what is playing
static inline void s2_rumble_log_add(s2_rumble_log *l, uint64_t t, const s2_haptic m[2]) {
    uint64_t i = l->n % S2_RUMBLE_LOG; l->t[i] = t; l->m[i][0] = m[0]; l->m[i][1] = m[1]; l->n++;
}
static inline int s2_haptic_same(const s2_haptic *a, const s2_haptic *b) { return a->lf_hz == b->lf_hz && a->lf_amp == b->lf_amp && a->hf_hz == b->hf_hz && a->hf_amp == b->hf_amp; }
// The next slot (ending at c->end + one slot): the oldest value not yet played that was set before its end becomes what plays. A value that changes none of the motors this controller
// plays (motors, s2_rumble_motors) takes no slot.
static inline void s2_rumble_slot(const s2_rumble_log *l, s2_rumble_cursor *c, unsigned motors) {
    uint64_t end = c->end += S2_RUMBLE_SLOT_NS, late = S2_RUMBLE_BACKLOG * S2_RUMBLE_SLOT_NS;
    if (c->next > l->n) c->next = l->n;   // another player's log (the pad changed player): from its next value
    else if (l->n - c->next > S2_RUMBLE_LOG) c->next = l->n - S2_RUMBLE_LOG;   // overwritten: start at the oldest kept
    for (; c->next < l->n; c->next++) {
        uint64_t i = c->next % S2_RUMBLE_LOG;
        if (l->t[i] >= end) return;   // not set yet at this slot's end
        if (c->next + 1 < l->n && l->t[(c->next + 1) % S2_RUMBLE_LOG] + late < end) continue;   // a newer one is also overdue: pass this one over
        int changes = 0;
        for (int k = 0; k < 2; k++) if (motors >> k & 1 && !s2_haptic_same(&l->m[i][k], &c->now[k])) changes = 1;
        if (!changes) continue;
        c->now[0] = l->m[i][0]; c->now[1] = l->m[i][1]; c->next++;
        return;
    }
}
// Where a controller's slots stand at time now (in the log's clock): its slots run on 5 ms at a time, the last one of a packet ending about lag before now, so every value set
// within a slot is known when it is played. A cursor more than a packet behind or ahead of that (the first packet, or a tick that came late or early) starts again there.
static inline void s2_rumble_resync(s2_rumble_cursor *c, uint64_t now, uint64_t lag) {
    uint64_t want = now > lag + 3 * S2_RUMBLE_SLOT_NS ? now - lag - 3 * S2_RUMBLE_SLOT_NS : 0;   // where the first of three slots starts
    if (c->end + 3 * S2_RUMBLE_SLOT_NS < want || c->end > want + 3 * S2_RUMBLE_SLOT_NS) c->end = want;
}

// A Joy-Con on its own (a Joy-Con style npad, dm_joy_set): its own buttons as NpadButtons, rail buttons included (DM_BTN_LSL..RSR), and its own stick, -32767..32767
static inline uint64_t s2_joy_buttons(uint32_t b, int right) {
    uint64_t m = 0;
    if (!right) {
        if (b & S2_LEFT) m |= DM_BTN_LEFT; if (b & S2_UP) m |= DM_BTN_UP; if (b & S2_RIGHT) m |= DM_BTN_RIGHT; if (b & S2_DOWN) m |= DM_BTN_DOWN;
        if (b & S2_L) m |= DM_BTN_L; if (b & S2_ZL) m |= DM_BTN_ZL; if (b & S2_MINUS) m |= DM_BTN_MINUS; if (b & S2_LSTICK) m |= DM_BTN_LS;
        if (b & S2_SL_L) m |= DM_BTN_LSL; if (b & S2_SR_L) m |= DM_BTN_LSR; if (b & S2_GL) m |= DM_BTN_GL;
    } else {
        if (b & S2_A) m |= DM_BTN_A; if (b & S2_B) m |= DM_BTN_B; if (b & S2_X) m |= DM_BTN_X; if (b & S2_Y) m |= DM_BTN_Y;
        if (b & S2_R) m |= DM_BTN_R; if (b & S2_ZR) m |= DM_BTN_ZR; if (b & S2_PLUS) m |= DM_BTN_PLUS; if (b & S2_RSTICK) m |= DM_BTN_RS;
        if (b & S2_SL_R) m |= DM_BTN_RSL; if (b & S2_SR_R) m |= DM_BTN_RSR; if (b & S2_GR) m |= DM_BTN_GR;
    }
    return m;
}
static inline void s2_joy_stick(const s2_dev *d, int right, int32_t out[2]) {
    float x, y;
    s2_cal_apply_dead(&d->cal[0], right ? d->r.rx : d->r.lx, right ? d->r.ry : d->r.ly,
                      stick_deadzone_for(right, s2_cal_default_dead(&d->cal[0])), &x, &y);
    out[0] = (int32_t)lrintf(x * DM_STICK_MAX); out[1] = (int32_t)lrintf(y * DM_STICK_MAX);
}

// How Joy-Cons play, chosen on the controllers as on a Switch's Change Grip/Order screen, but held for S2_GESTURE_NS so that play cannot do it by accident:
// SL and SR of a Joy-Con that is in a pair: it leaves the pair and plays alone, held sideways (S2_GESTURE_SPLIT); L of a left Joy-Con alone and R of a right one alone, both held:
// the two play as one pair (S2_GESTURE_JOIN, both must have held it for the whole time). The player lights show the new players.
#define S2_GESTURE_NS 3000000000ull
enum { S2_GESTURE_NONE, S2_GESTURE_SPLIT, S2_GESTURE_JOIN };
static inline int s2_gesture(uint32_t b, int right, int paired) {
    uint32_t rails = right ? (S2_SL_R | S2_SR_R) : (S2_SL_L | S2_SR_L);
    if (paired) return (b & rails) == rails ? S2_GESTURE_SPLIT : S2_GESTURE_NONE;
    return (b & (right ? S2_R : S2_L)) && !(b & rails) ? S2_GESTURE_JOIN : S2_GESTURE_NONE;
}
typedef struct { int kind, done; uint64_t since; } s2_hold;   // the gesture held now, since when, and whether it has acted
// Returns 1 while kind has been held S2_GESTURE_NS without a break
static inline int s2_hold_update(s2_hold *h, int kind, uint64_t now) {
    if (kind != h->kind) { h->kind = kind; h->since = now; h->done = 0; }
    return kind != S2_GESTURE_NONE && now - h->since >= S2_GESTURE_NS;
}

// The device whose motion sensor the pad uses: the Pro Controller 2; of two Joy-Cons the right one (want_right) or the left; of one, that one. NULL when none.
static inline const s2_dev *s2_pad_motion_dev(const s2_pad_state *p, int want_right) {
    if (p->pro.have) return &p->pro;
    if (p->left.have && p->right.have) return want_right ? &p->right : &p->left;
    return p->left.have ? &p->left : p->right.have ? &p->right : NULL;
}

// Raw sensor counts to the Switch frame (G, rad/s). map holds six signed channel numbers (1..6 = accel x y z, gyro x y z; negative flips the sign): the output acceleration
// x y z, then the output rotation x y z. The Switch frame is x right, y forward, z up, rotations right-handed about those, and acceleration is the direction of gravity
// (face up and still: 0 0 -1; motion_pro.h). Scales: 1/4096 G per count, and 0.0607 degrees per second per count for the gyro, measured on a left and a right Joy-Con 2:
// 14 tilts from lying on an edge to standing against a wall, 90.2..90.6 degrees by the accelerometer, integrate to 1.153 times as much at the Switch family's nominal
// 0.070 (1.13..1.17 each, both controllers alike), and four 360 degree turns by hand to 1.136 times. The Pro Controller 2 is not measured and takes the same scale.
#define S2_ACCEL_G (1.f / 4096.f)
#define S2_GYRO_DPS 0.0607f
#define S2_GYRO_RAD (S2_GYRO_DPS * 3.14159265358979323846f / 180.f)
// Measured on a right Joy-Con 2 held upright (stick on top, face toward the ceiling): raw x right, y forward, z up, and the gyro channels are right-handed rotations about the same
// axes (tilting the top away: gyro x -83 degrees; turning left: gyro z +115; leaning the right side down: gyro y +104). So the pair's map is the identity for rotation and
// the negated specific force for gravity. A Joy-Con held alone is turned a quarter turn about the up axis: the right one with its top to the player's left (the Pro Controller 1
// map of motion_pro.h), the left one with its top to the right. The Pro Controller 2's raw frame is the pair's (issue #2245, measured on one with Breath of the Wild on a Mac):
// flat and still its accelerometer read -164, -584, 4193 (z up), held in both hands with its top tipped up, -73, 3227, 2597 (+0.79 G on y, forward). That fixes y and z, and so
// x, of a right-handed frame, and the gyro shares the accelerometer's axes (one ICM-42670-P chip), so it takes the pair's map. The Pro Controller 1's map it took before turned
// that tilt into a roll of about 50 degrees.
static const int8_t s2_map_pair[6] = {-1, -2, -3, 4, 5, 6};
static const int8_t s2_map_right_alone[6] = {2, -1, -3, -5, 4, 6};
static const int8_t s2_map_left_alone[6] = {-2, 1, -3, 5, -4, 6};
static const int8_t s2_map_pro[6] = {-1, -2, -3, 4, 5, 6};
static inline const int8_t *s2_pad_map(const s2_pad_state *p, const s2_dev *dev) {
    if (p->pro.have) return s2_map_pro;
    if (p->left.have && p->right.have) return s2_map_pair;
    return dev == &p->left ? s2_map_left_alone : s2_map_right_alone;
}
// Gyro rest offset: a Joy-Con 2 at rest reads about 1.3 degrees per second off. About a second of samples in which the gyro and accelerometer hardly vary is a controller lying or held
// still; its mean is the offset (blended with the one before). An offset past 4 degrees per second is not taken: that is a slow turn, not rest. need is the number of samples in
// that second at the link's report rate (s2_clock_reports; 0: S2_REST_N, a second at 30 ms), read when a window starts.
#define S2_REST_N 33
typedef struct { int n, have, need, want; int32_t sum[3]; int16_t gmin[3], gmax[3], amin[3], amax[3]; float bias[3]; } s2_rest;
static inline void s2_rest_update(s2_rest *r, const int16_t raw[6]) {
    if (!r->n) { r->want = r->need > 0 ? r->need : S2_REST_N; for (int i = 0; i < 3; i++) { r->sum[i] = 0; r->gmin[i] = r->gmax[i] = raw[3 + i]; r->amin[i] = r->amax[i] = raw[i]; } }
    for (int i = 0; i < 3; i++) {
        r->sum[i] += raw[3 + i];
        if (raw[3 + i] < r->gmin[i]) r->gmin[i] = raw[3 + i]; if (raw[3 + i] > r->gmax[i]) r->gmax[i] = raw[3 + i];
        if (raw[i] < r->amin[i]) r->amin[i] = raw[i]; if (raw[i] > r->amax[i]) r->amax[i] = raw[i];
        if (r->gmax[i] - r->gmin[i] > 100 || r->amax[i] - r->amin[i] > 300) { r->n = 0; return; }   // moving: start the second again
    }
    if (++r->n < r->want) return;
    r->n = 0;
    float m[3]; for (int i = 0; i < 3; i++) { m[i] = (float)r->sum[i] / r->want; if (fabsf(m[i]) > 60.f) return; }
    for (int i = 0; i < 3; i++) r->bias[i] = r->have ? 0.5f * r->bias[i] + 0.5f * m[i] : m[i];
    r->have = 1;
}
// The factory gyro offset (16 bytes at S2_ADDR_GYRO_CAL): four little-endian floats, a temperature in degrees Celsius and the offset about x, y and z in radians per second,
// in the report's own axes. Measured on a right Joy-Con 2, it is the offset at rest when radians are turned back into counts at 0.070 degrees per second per count
// (factory 1.5, -18.7, -6.3; at rest 0.6, -18.7, -6.3), so that is the block's own scale, whatever the true one. A left Joy-Con 2's block reads about the opposite of its
// rest offset and is not used (s2_gyro_cal_usable). Returns 1 with the offset in counts; 0 for a short block, a value that is not finite or an offset past 5 degrees per second
#define S2_ADDR_GYRO_CAL 0x00013040u
#define S2_GYRO_CAL_DPS 0.070f
static inline int s2_gyro_cal_parse(const uint8_t *d, size_t n, float off[3]) {
    if (!d || n < 16) return 0;
    float v[4]; memcpy(v, d, sizeof v);
    for (int i = 0; i < 4; i++) if (!isfinite(v[i])) return 0;
    for (int i = 0; i < 3; i++) { float dps = v[1 + i] * 57.29577951308232f; if (fabsf(dps) > 5.f) return 0; off[i] = dps / S2_GYRO_CAL_DPS; }
    return 1;
}
// Whether a product's factory offset is taken as is: the right Joy-Con 2's matches its rest offset; the left one's does not (it reads about the negative) and the Pro
// Controller 2's is not measured, so those wait for the rest offset (or the one remembered for the controller, pad_switch2_apple.m)
static inline int s2_gyro_cal_usable(uint16_t pid) { return pid == 0x2066; }

// Sample times from the controller's own clock (the report's first four bytes: milliseconds, one connection interval a report: +30 on a Mac's default 30 ms interval, +15 on
// the 15 ms one a low-latency connection gets, twice or three times that when a report was lost). Arrival times come in bursts (a few reports of a connection event at once),
// and a lost report leaves a gap that only the clock shows, so a sample's time is its
// controller time plus an anchor: about the smallest offset (arrival - controller time) seen, the reports that came with the least latency. The anchor rises by S2_CLOCK_DECAY
// of the time passed, so the two clocks may drift apart (a controller clock running slow would otherwise put its samples ever further behind their arrival), and falls only on
// S2_CLOCK_LOW_RUN reports in a row that arrived earlier than it predicts, to the later of their offsets: one report with an unusually short latency does not move it (it would
// have set the anchor for a second per millisecond, the rise being 1 ms a second). A time is never later than the arrival (an early report waiting for its run takes its
// arrival) nor more than S2_CLOCK_LAG_NS before it, and keeps at least half a report's step after the last where the arrival allows: a fall clamped against the last time would
// put samples microseconds apart and lose the rotation integrated over them. That still happens to a burst read with a first report's anchor (connecting, the first report
// late): those samples can only take their arrivals. A long silence or a clock that went back starts over at the arrival. *lost is the number of reports the step skipped,
// counted in the link's own interval: the lower quartile of the last S2_CLOCK_WINDOW steps of at least S2_CLOCK_MIN_MS (S2_CLOCK_REPORT_MS until the first step). Taking the
// lower quartile rather than the minimum follows an interval change within a window while ignoring occasional short bursts (host-timed side reports or link transitions) as well
// as lost-report gaps.
#define S2_CLOCK_LAG_NS 60000000ull
#define S2_CLOCK_REPORT_MS 30u
#define S2_CLOCK_MIN_MS 5u
#define S2_CLOCK_WINDOW 16u
#define S2_CLOCK_DECAY 0.001   // the anchor rises 1 ms a second: clocks up to 1000 ppm apart
#define S2_CLOCK_LOW_RUN 2
// dev: the controller's time unwrapped (ns since the first report); anchor: arrival - dev; low: the run's latest offset; iv: the report interval in milliseconds, 0 until the first step
typedef struct {
    int have; uint32_t ms; uint64_t ns, dev; int64_t anchor, low; unsigned low_n;
    uint32_t iv, win[S2_CLOCK_WINDOW]; unsigned win_n, win_i;
} s2_clock;
static inline uint32_t s2_clock_interval(const s2_clock *c) { return c->iv ? c->iv : S2_CLOCK_REPORT_MS; }
static inline void s2_clock_learn(s2_clock *c, uint32_t step) {
    if (step < S2_CLOCK_MIN_MS) return;
    c->win[c->win_i] = step; c->win_i = (c->win_i + 1) % S2_CLOCK_WINDOW;
    if (c->win_n < S2_CLOCK_WINDOW) c->win_n++;
    uint32_t s[S2_CLOCK_WINDOW];
    for (unsigned i = 0; i < c->win_n; i++) {
        uint32_t v = c->win[i]; unsigned j = i;
        while (j > 0 && s[j - 1] > v) { s[j] = s[j - 1]; j--; }
        s[j] = v;
    }
    c->iv = s[c->win_n / 4];
}
static inline uint64_t s2_clock_sample(s2_clock *c, uint32_t ms, uint64_t arrival, unsigned *lost) {
    uint32_t step = ms - c->ms; uint64_t t;
    if (lost) *lost = 0;
    if (!c->have || step > 1000u) { c->dev = 0; c->anchor = (int64_t)arrival; c->low_n = 0; t = arrival; }   // the first report, a second or more of silence, or the clock went back (a huge unsigned step)
    else {
        uint64_t step_ns = (uint64_t)step * 1000000ull; c->dev += step_ns;
        int64_t off = (int64_t)(arrival - c->dev), rise = c->anchor + (int64_t)((double)step_ns * S2_CLOCK_DECAY);
        if (off < c->anchor) {   // earlier than the anchor predicts
            int64_t later = c->low_n && c->low > off ? c->low : off;
            c->low = off;
            if (++c->low_n >= S2_CLOCK_LOW_RUN) { c->anchor = later; c->low_n = 0; }
        } else { c->low_n = 0; c->anchor = off < rise ? off : rise; }
        if ((int64_t)arrival - (c->anchor + (int64_t)c->dev) > (int64_t)S2_CLOCK_LAG_NS) c->anchor = off - (int64_t)S2_CLOCK_LAG_NS;
        t = (uint64_t)(c->anchor + (int64_t)c->dev);
        if (t > arrival) t = arrival;
        uint64_t floor = c->ns + step_ns / 2;   // half a step after the last, where the arrival allows
        if (t < floor) t = floor < arrival ? floor : arrival;
        if (t <= c->ns) t = c->ns + 1000;   // the same millisecond as the last, or a burst: still after it
        s2_clock_learn(c, step);
        uint32_t iv = s2_clock_interval(c);
        if (lost && step > iv + iv / 2) *lost = (step + iv / 2) / iv - 1;
    }
    c->have = 1; c->ms = ms; c->ns = t;
    return t;
}
// The number of reports in a span of ms milliseconds at the link's interval, at least 1
static inline unsigned s2_clock_reports(const s2_clock *c, uint32_t ms) { uint32_t iv = s2_clock_interval(c); return ms / iv ? ms / iv : 1; }
// bias: the gyro offset in counts (s2_rest.bias), NULL for none
static inline void s2_motion(const int16_t raw[6], const int8_t map[6], const float *bias, float gyro_scale, float acc[3], float rot[3]) {
    for (int i = 0; i < 6; i++) {
        int c = map[i] < 0 ? -map[i] : map[i]; float s = map[i] < 0 ? -1.f : 1.f; if (c < 1 || c > 6) { c = 1; s = 0; }
        float v = s * ((float)raw[c - 1] - (c > 3 && bias ? bias[c - 4] : 0.f));
        if (i < 3) acc[i] = v * S2_ACCEL_G; else rot[i - 3] = v * gyro_scale;
    }
}
// "2,-1,-3,-5,4,6" -> map; returns 0 and leaves map alone when the string is not six numbers of 1..6 with signs
static inline int s2_map_parse(const char *s, int8_t map[6]) {
    int8_t m[6]; if (!s) return 0;
    for (int i = 0; i < 6; i++) {
        char *e; long v = strtol(s, &e, 10); if (e == s || v == 0 || v < -6 || v > 6) return 0;
        m[i] = (int8_t)v; s = e; if (i < 5) { if (*s != ',') return 0; s++; }
    }
    if (*s) return 0;
    memcpy(map, m, 6);
    return 1;
}
