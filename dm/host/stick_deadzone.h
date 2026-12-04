// Radial stick deadzone for physical controllers, applied at each controller backend's decoding boundary so every backend
// (GameController on Mac/iOS, raw HID / GIP / XUSB, Switch 1 Pro / Joy-Con, Switch 2 BLE) uses a single deadzone pass
// without compounding, Joy-Con per-device sticks (dm_joy_set) are covered, and keyboard / touch / DM_KEYS / DM_CTL stay untouched.
// DM_STICK_DEADZONE_L and DM_STICK_DEADZONE_R take a whole percent 0..50:
//   - 0 disables the host deadzone (0%);
//   - 1..50 replaces the backend's built-in deadzone with a radial deadzone of that percent;
//   - unset, empty, "default", or invalid keeps each backend's default (10% for GameController, 12% for raw HID / GIP / XUSB,
//     10% for the Steam Controller (2026), 7% for Switch 1 Pro / Joy-Con, and SPI-calibrated / 10% for Switch 2 controllers).
#pragma once
#include <math.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "dm_input.h"

#define STICK_DEADZONE_MAX 50
#define STICK_DEADZONE_GC_DEFAULT 0.10f   // matches Nintendo's Pro Controller deadzone (S2_DEAD_SHARE in switch2_proto.h)

// Parsed override percent: 0..STICK_DEADZONE_MAX when explicitly set, or -1 to keep the backend's default.
static inline int stick_deadzone_percent(const char *text) {
    if (!text || !*text || !strcmp(text, "default")) return -1;
    if (text[0] < '0' || text[0] > '9') return -1;
    char *end;
    long v = strtol(text, &end, 10);
    return end != text && !*end && v >= 0 && v <= STICK_DEADZONE_MAX ? (int)v : -1;
}

// Thread-safe cached environment lookup per stick (0 left, 1 right): 0 uncached, 1 default (-1), 2..52 explicit 0..50.
static inline _Atomic int *stick_deadzone_cache_(void) {
    static _Atomic int cached[2];
    return cached;
}
static inline int stick_deadzone_env(int right) {
    int side = right != 0;
    _Atomic int *cached = stick_deadzone_cache_();
    int raw = atomic_load_explicit(&cached[side], memory_order_relaxed);
    if (!raw) {
        raw = stick_deadzone_percent(getenv(side ? "DM_STICK_DEADZONE_R" : "DM_STICK_DEADZONE_L")) + 2;
        atomic_store_explicit(&cached[side], raw, memory_order_relaxed);
    }
    return raw - 2;
}
static inline void stick_deadzone_env_reset(void) {
    _Atomic int *cached = stick_deadzone_cache_();
    atomic_store_explicit(&cached[0], 0, memory_order_relaxed);
    atomic_store_explicit(&cached[1], 0, memory_order_relaxed);
}
static inline float stick_deadzone_for(int right, float fallback) {
    int pct = stick_deadzone_env(right);
    return pct >= 0 ? pct / 100.0f : fallback;
}

// Radial deadzone on normalized axes: inside dz reads centered; outside dz the remaining travel is rescaled to start at 0
// while preserving angle, and each axis is clamped to -1..1 so square-gated corners still reach full travel before stick_circle.
static inline void stick_deadzone_apply_f(float x, float y, float dz, float *ox, float *oy) {
    if (dz <= 0.f) {
        *ox = fmaxf(-1.f, fminf(1.f, x));
        *oy = fmaxf(-1.f, fminf(1.f, y));
        return;
    }
    if (dz >= 1.f) { *ox = *oy = 0.f; return; }
    float r = hypotf(x, y);
    if (r <= dz) { *ox = *oy = 0.f; return; }
    float k = (r - dz) / ((1.f - dz) * r);
    *ox = fmaxf(-1.f, fminf(1.f, x * k));
    *oy = fmaxf(-1.f, fminf(1.f, y * k));
}

// Normalized axes (-1..1) -> Switch stick range (-DM_STICK_MAX..DM_STICK_MAX) with radial deadzone dz (0..1).
static inline void stick_deadzone_stick_f(float x, float y, float dz, int32_t *ox, int32_t *oy) {
    float rx, ry;
    stick_deadzone_apply_f(x, y, dz, &rx, &ry);
    *ox = (int32_t)lrintf(rx * DM_STICK_MAX);
    *oy = (int32_t)lrintf(ry * DM_STICK_MAX);
}
