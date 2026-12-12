// The controllers as the settings window sees them (Launcher.swift PadInputs: the Controller mapping sheet's device menu, press-to-bind and its controller test): the
// connected controllers, every one or one kind, read as the host reads them (pad_apple.h dm_pad_state), buttons ORed and each stick axis the most deflected. Linked beside launcher.c by pack_app.py
#import <GameController/GameController.h>
#include <stdlib.h>
#include "pad_apple.h"
#include "input_map.h"

// The connected controllers by kind (a controller map's key, input_map.h km_pad_key, of its name): key NULL or "" every one. dm_launcher_pad_name: the i-th connected
// controller's name, NULL past the last
static int lp_of(GCController *c, const char *key) {
    char k[KM_PAD_NAME]; return c.extendedGamepad && (!key || !*key || !strcmp(km_pad_key(c.vendorName.UTF8String, k, sizeof k), key));
}
void dm_launcher_pads_of(const char *key, uint64_t *buttons, int32_t *axes) {
    *buttons = 0; for (int i = 0; i < 4; i++) axes[i] = 0;
    for (GCController *c in GCController.controllers) {
        if (!lp_of(c, key)) continue;
        int32_t st[4]; *buttons |= dm_pad_state(c.extendedGamepad, st);
        for (int i = 0; i < 4; i++) if (abs(st[i]) > abs(axes[i])) axes[i] = st[i];
    }
}
// The window's Buttons by letter choice (Launcher.swift PadInputs.letters) before each read: the window puts its choices in the environment only at Play, so without it
// a pad would be read by position here and by its letters in the game (dm_input.h dm_pad_letters), and a press-to-bind would take the other face button
void dm_launcher_pad_letters(int on) {
    if (on == dm_pad_letters()) return;
    setenv("DM_PAD_LETTERS", on ? "1" : "0", 1); dm_pad_letters_reset();
}
uint32_t dm_launcher_pad_sources_of(const char *key) { uint64_t b; int32_t a[4]; dm_launcher_pads_of(key, &b, a); return pm_sources(b, a); }   // the pad sources held (pad_map.h), a stick past half
const char *dm_launcher_pad_name(int i) {
    for (GCController *c in GCController.controllers) if (c.extendedGamepad && !i--) return c.vendorName.UTF8String ?: "Controller";
    return NULL;
}

// The controllers' motion for the controller test (ControllerTest.swift): each controller turned into an orientation as the host does (hle_hid.c motion_set_to,
// motion_fusion.h), from GameController's GCMotion (motion_apple.h: its liveness check, its rest offset learned and taken off, Apple's axes as the default DM_MOTION_AXES) and
// from the reports of the pads whose GCMotion stays zero on the Mac (motion_pro.h g_pro_models: a Switch Pro Controller and the pads that present themselves as one, a
// DualShock 4, an 8BitDo Ultimate 2 Wireless; read as motion_pro_mac.h reads them, GameController's synthetic devices left out). No pad is a player before the game starts, so
// the test shows the stream that turned last. Read on the main run loop.
#import <IOKit/hid/IOHIDManager.h>
#import <GameController/GCSyntheticDeviceKeys.h>
#include <time.h>
#include "motion_pro.h"

enum { LM_STREAMS = 16 };
#define LM_STALE_NS 300000000ull   // as hle_hid.c MOTION_STALE_NS
#define LM_TURNING 0.5f            // rad/s: a stream turning this fast is the one shown
typedef struct {
    const void *key;               // its GCController or IOHIDDevice (not retained: a stream whose source went is only stale)
    motion_state st; motion_rest rest; pro_motion pro; int model;   // model: g_pro_models' row for a report stream, -1 for GameController's
    uint64_t last, received, turned;   // the newest sample's time, when it came, when it last turned (ns)
    int live, primed; float first[3];  // GameController's liveness check (motion_apple.h)
    double heading, yaw;           // the forward axis' heading (unwrapped into yaw: radians turned since the stream began, right negative)
} lm_stream;
static lm_stream g_lm[LM_STREAMS];
static IOHIDManagerRef g_lm_hid;
static uint8_t g_lm_report[LM_STREAMS][128];   // a report buffer per device read
static int g_lm_report_used[LM_STREAMS];
static int g_lm_on;

static uint64_t lm_now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static lm_stream *lm_stream_of(const void *key, int model) {
    lm_stream *free_one = NULL;
    for (int i = 0; i < LM_STREAMS; i++) {
        if (g_lm[i].key == key) return &g_lm[i];
        if (!free_one && (!g_lm[i].key || lm_now() - g_lm[i].received > 10 * LM_STALE_NS)) free_one = &g_lm[i];
    }
    if (!free_one) return NULL;
    memset(free_one, 0, sizeof *free_one); free_one->key = key; free_one->model = model; motion_reset(&free_one->st);
    return free_one;
}
// One sample (acc: the gravity direction in G, rot: rad/s; in Apple's frame for GameController's, the Switch frame for a report's, which the default axes make the same)
static void lm_sample(lm_stream *s, const float acc[3], const float rot[3], uint64_t t) {
    static const motion_map identity = {{0, 1, 2}, {1, 1, 1}, 1, 1};
    uint64_t now = lm_now();
    if (!t || t > now || now - t > LM_STALE_NS) return;
    if (!s->last || now - s->received > LM_STALE_NS) { motion_reset(&s->st); motion_rest_reset(&s->rest); s->last = 0; s->yaw = 0; }
    if (s->last && t <= s->last) return;
    float dt = s->last ? (float)((double)(t - s->last) / 1e9) : 0, rc[3];
    if (s->model < 0) { motion_rest_update(&s->rest, acc, rot, (double)t / 1e9); motion_rest_apply(&s->rest, rot, (double)t / 1e9, rc); rot = rc; }   // a report's comes corrected
    int primed = s->st.primed;
    motion_update(&s->st, &identity, acc, rot, dt, 0.5f);   // hle_hid.c's default DM_MOTION_GAIN
    double h = atan2(-s->st.R[0][1], s->st.R[1][1]);       // the controller's forward axis (y) in the world: its heading, right negative
    if (primed) { double d = h - s->heading; while (d > M_PI) d -= 2 * M_PI; while (d < -M_PI) d += 2 * M_PI; s->yaw += d; }
    s->heading = h;
    if (sqrtf(rot[0] * rot[0] + rot[1] * rot[1] + rot[2] * rot[2]) > LM_TURNING) s->turned = now;
    s->last = t; s->received = now;
}

static void lm_gc_attach(GCController *c) {
    GCMotion *mo = c.motion;
    if (!mo || !mo.hasRotationRate || mo.valueChangedHandler) return;
    if (mo.sensorsRequireManualActivation) mo.sensorsActive = YES;
    const void *key = (__bridge const void *)c;
    mo.valueChangedHandler = ^(GCMotion *m) {
        if (!g_lm_on) return;
        lm_stream *s = lm_stream_of(key, -1); if (!s) return;
        float acc[3], rot[3] = {(float)m.rotationRate.x, (float)m.rotationRate.y, (float)m.rotationRate.z};
        if (m.hasGravityAndUserAcceleration) { acc[0] = (float)(m.gravity.x + m.userAcceleration.x); acc[1] = (float)(m.gravity.y + m.userAcceleration.y); acc[2] = (float)(m.gravity.z + m.userAcceleration.z); }
        else { acc[0] = (float)m.acceleration.x; acc[1] = (float)m.acceleration.y; acc[2] = (float)m.acceleration.z; }
        if (!s->live) {   // motion_apple.h: live once the rotation differs from the first report (a pad whose GCMotion stays zero never is)
            if (!s->primed) { s->primed = 1; memcpy(s->first, rot, sizeof rot); return; }
            if (!memcmp(s->first, rot, sizeof rot)) return;
            s->live = 1;
        }
        lm_sample(s, acc, rot, lm_now());
    };
}
static void lm_gc_detach(GCController *c) {
    GCMotion *mo = c.motion;
    if (mo && mo.valueChangedHandler) { mo.valueChangedHandler = nil; if (mo.sensorsRequireManualActivation) mo.sensorsActive = NO; }
}

static void lm_report(void *ctx, IOReturn result, void *sender, IOHIDReportType type, uint32_t id, uint8_t *r, CFIndex len) {
    (void)sender;
    if (!g_lm_on || result != kIOReturnSuccess || type != kIOHIDReportTypeInput) return;
    IOHIDDeviceRef dev = ctx; int vendor = 0, product = 0; CFTypeRef v;
    if ((v = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDVendorIDKey))) && CFGetTypeID(v) == CFNumberGetTypeID()) CFNumberGetValue(v, kCFNumberIntType, &vendor);
    if ((v = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDProductIDKey))) && CFGetTypeID(v) == CFNumberGetTypeID()) CFNumberGetValue(v, kCFNumberIntType, &product);
    int m = pro_model_of(vendor, product);
    if (m < 0 || id != g_pro_models[m].report || len < (CFIndex)g_pro_models[m].min_len || r[0] != g_pro_models[m].report) return;
    lm_stream *s = lm_stream_of(dev, m); if (!s) return;
    pro_motion_sample out[3];
    int n = g_pro_models[m].decode(&s->pro, r, (size_t)len, lm_now(), out);
    for (int i = 0; i < n; i++) lm_sample(s, out[i].acc, out[i].rot, out[i].ns);
}
static void lm_hid_matched(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef dev) {
    (void)ctx; (void)sender;
    if (result != kIOReturnSuccess || IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue) return;
    for (int i = 0; i < LM_STREAMS; i++) if (!g_lm_report_used[i]) {
        g_lm_report_used[i] = 1;
        IOHIDDeviceRegisterInputReportCallback(dev, g_lm_report[i], sizeof g_lm_report[i], lm_report, dev);
        return;
    }
}

void dm_launcher_motion_start(void) {
    if (g_lm_on) return;
    g_lm_on = 1; memset(g_lm, 0, sizeof g_lm); memset(g_lm_report_used, 0, sizeof g_lm_report_used);
    for (GCController *c in GCController.controllers) lm_gc_attach(c);
    g_lm_hid = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
    if (!g_lm_hid) return;
    NSMutableArray *match = [NSMutableArray array];
    for (int m = 0; m < PRO_MODELS; m++) for (int i = 0; i < 2 && g_pro_models[m].product[i]; i++) {
        NSDictionary *d = @{@kIOHIDVendorIDKey: @(g_pro_models[m].vendor), @kIOHIDProductIDKey: @(g_pro_models[m].product[i])};
        if (g_pro_models[m].gamepad_only) {
            NSMutableDictionary *pad = d.mutableCopy, *stick = d.mutableCopy;
            pad[@kIOHIDDeviceUsagePageKey] = stick[@kIOHIDDeviceUsagePageKey] = @(kHIDPage_GenericDesktop);
            pad[@kIOHIDDeviceUsageKey] = @(kHIDUsage_GD_GamePad); stick[@kIOHIDDeviceUsageKey] = @(kHIDUsage_GD_Joystick);
            [match addObject:pad]; [match addObject:stick];
        } else [match addObject:d];
    }
    IOHIDManagerSetDeviceMatchingMultiple(g_lm_hid, (__bridge CFArrayRef)match);
    IOHIDManagerRegisterDeviceMatchingCallback(g_lm_hid, lm_hid_matched, NULL);
    IOHIDManagerScheduleWithRunLoop(g_lm_hid, CFRunLoopGetMain(), kCFRunLoopDefaultMode);
    IOHIDManagerOpen(g_lm_hid, kIOHIDOptionsTypeNone);   // nonexclusive, input only: GameController keeps the pads
}
void dm_launcher_motion_stop(void) {
    if (!g_lm_on) return;
    g_lm_on = 0;
    for (GCController *c in GCController.controllers) lm_gc_detach(c);
    if (g_lm_hid) { IOHIDManagerUnscheduleFromRunLoop(g_lm_hid, CFRunLoopGetMain(), kCFRunLoopDefaultMode); IOHIDManagerClose(g_lm_hid, kIOHIDOptionsTypeNone); CFRelease(g_lm_hid); g_lm_hid = NULL; }
}
// 1 while a controller's motion is live: the stream that turned last (or, none having turned, the newest), its tilt (radians, up positive: its forward axis above the level),
// its turn (radians since it began, right negative), as the drawing's dials show the mouse's (input_map.h km_mouse_step), and how long since it last turned (seconds; 1e9: never)
int dm_launcher_motion(double *tilt, double *yaw, double *idle) {
    if (!g_lm_on) return 0;
    for (GCController *c in GCController.controllers) lm_gc_attach(c);   // a controller connected since the test opened
    uint64_t now = lm_now(); lm_stream *best = NULL;
    for (int i = 0; i < LM_STREAMS; i++) {
        lm_stream *s = &g_lm[i];
        if (!s->key || !s->last || now - s->received > LM_STALE_NS) continue;
        if (!best || s->turned > best->turned || (s->turned == best->turned && s->received > best->received)) best = s;
    }
    if (!best) return 0;
    double f = best->st.R[2][1]; if (f > 1) f = 1; if (f < -1) f = -1;
    *tilt = asin(f); *yaw = best->yaw; *idle = best->turned ? (double)(now - best->turned) / 1e9 : 1e9;
    return 1;
}
