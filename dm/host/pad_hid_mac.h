// Mac: raw HID gamepads that GameController does not list (pad_hid.h, GitHub issue #637), read on the main run loop alongside front_mac.m's GameController players.
// Each device takes a player slot at its first button press (front_mac.m hidpad_first_press: a keyboard receiver that declares a GamePad collection never presses one, GitHub
// issue #1657); front_mac.m defines the slot side (hidpad_attach / hidpad_detach / hidpad_read / hidpad_motion).
// Skipped, so no controller is read twice: GameController's synthetic devices, and a device GameController lists itself. +[GCController supportsHIDDevice:] is only a hint for
// that: it answers YES for the 8BitDo Ultimate 2C (2dc8:301b), which GameController then never lists (GitHub issue #965). So a device it says YES for waits HIDPAD_GC_WAIT
// seconds for a GCController of its name; without one it is read as HID, and given back if that GCController connects later. Microsoft's, Sony's and Nintendo's pads
// (hidpad_gc_native) are trusted without the wait only for physical devices: GameController supports them itself, under names that need not be their HID product strings.
// A virtual device can reuse those vendors without GameController publishing it (Steam Link, GitHub issue #2465), so it needs the same usable-controller check and wait.
// Each device is opened and scheduled on its own (kIOHIDManagerOptionIndependentDevices, hidpad_open) only when read or monitored for twins, never globally via
// IOHIDManagerOpen, which fails as a whole when any single matched device is refused (e.g. kIOReturnNotPermitted on a composite keyboard/mouse device without Input
// Monitoring, or kIOReturnExclusiveAccess when another app seized it).
// DM_HID_PADS=0 turns this off.
// Identical pads (GitHub issue #1218): GameController can list fewer pads of one model than IOKit has; two Switch Pro Controllers over USB are listed as one (their USB serial
// numbers match, which may be why; over Bluetooth both are listed). So a device GameController reads is kept, unread, in g_hidpads_gc, to count each model's pads. When IOKit
// has at least two pads of a model and more than GameController lists, after HIDPAD_TWIN_WAIT for a pad not listed yet (pad_dupes_want), every pad of that model is read here,
// a player each, by USB location (twins): a Pro Controller from its report 0x30 (pad_pro.h, pro_motion), with its gyro and its own stick calibration, any other model from
// its HID elements. GameController gives a controller no HID identity, so front_mac.m leaves GameController's controllers of that model unread (hidpad_gc_unread) rather than
// read a pad twice. When GameController lists them all again, they go back to it. A model is matched to GameController's controllers by its name (vendorName is the HID product
// string), a Pro Controller by its product category; the other pads of Microsoft, Sony and Nintendo cannot be matched by name, so they are never read this way.
// Such pads have no player lights, and Home does not quit from them; twin Switch Pro Controllers get HD rumble through output report 0x10 (GitHub issue #4681). DM_PAD_IDENTICAL=0 turns this part off.
// Only entries with a pad behind them are counted (hidpad_live): a Pro Controller's while it sends report 0x30 (pro_live), another model's once it has sent any input
// report. After a long Bluetooth disconnect IOKit kept a second entry of one Pro Controller, at USB location 0, that sends nothing and whose output fails with
// MACH_SEND_INVALID_DEST; counted, it made one pad two and both players (GitHub issue #2237).
// Nintendo's protocol (pad_hid.h, PAD_NIN_PROTOCOL; GitHub PR #989): a pad read here whose report descriptor is Nintendo's (a Pro Controller clone of another vendor, such as a
// PowerA NANO, "Lic Pro Controller", HID vendor and product 0) is asked for its device info; one that answers in report 0x21 gets the console's handshake (jc1_handshake_report:
// full mode, its sensor and vibration on, its stick calibrations) and its player lights, and from its first report 0x30 it is read as a Pro Controller (pad_pro.h, its own
// stick calibration; pad_jc1.h, its calibrated gyro), with rumble (output report 0x10) when its descriptor has that report. Player lights need only the descriptor's subcommand
// channel (0x3F, 0x21 and output 0x01), so a pad that lacks full mode or does not answer device info can still show its player. Until full mode, and for good when it does not answer
// (HIDPAD_NIN_TRIES asks) or stays in its simple report 0x3F, it is read from that report's elements (pad_hid.h's numbering and raw sticks). One that falls back to report 0x3F
// later (a wake) is read from it again and asked again.
// Valve's first Steam Controller (pad_steam.h), which GameController does not support, is read from its vendor interface in gamepad mode, unless Steam holds it (the
// Steam Controller section below).
// Sony's DualShock 3 (pad_ds3.h), which GameController does not support, is put in operational mode over USB and read from its report 0x01 (the DualShock 3 section below).
#pragma once
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>   // IOHIDCheckAccess
#import <GameController/GameController.h>
#import <GameController/GCSyntheticDeviceKeys.h>
#include <os/lock.h>
#include <unistd.h>
#include "pad_hid.h"
#include "pad_steam.h"
#include "pad_ds3.h"
#include "pad_pro.h"
#include "pad_jc1.h"
#include "motion_pro.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct hid_pad {
    IOHIDDeviceRef hid; pad_hid st; char name[64]; int vid, pid, gc_hint; struct hid_pad *next;
    int virtual_auto, virtual_hid, observing, check_pending;   // observe a non-composite virtual HID pad or a physical Switch Pro Controller while GC owns it; virtual_hid: switched here after its unique GC profile stayed silent
    CFTypeRef silent_profile;  // retained while virtual_hid owns the pad: the silent GCController replaced by this HID device
    uint64_t obs_buttons;      // last report 0x30 gameplay buttons while observing a Pro Controller (pad_pro_buttons)
    int opened;            // hidpad_open opened and scheduled it on the main run loop: unscheduled and closed when dropped
    int twin, twin_want;   // twin: read here although GameController lists its model; twin_want: hidpad_twins_eval's choice for it
    uint64_t heard; int streams, shown;   // heard: its last input report; streams: it sends a Pro Controller's 0x30 (hidpad_live); shown: 1 / 2 logged as not counted / counted
    pad_pro pro; uint64_t pro_m; int32_t pro_s[4]; pro_motion motion; uint8_t pro_counter; int pro_logged;   // from its report 0x30 (a twin Pro Controller, or full), not from st
    jc1_unit unit;         // a protocol pad's IMU calibration, rest offset and sample clock (the Pro Controller uses the left Joy-Con's axes)
    int nin;               // its descriptor's Nintendo reports (pad_hid_nin_bit)
    int proto, talks, full, steps, tries;   // proto: driven by Nintendo's protocol here; talks: it answered; full: it sends report 0x30; steps: handshake steps left; tries: this round's asks
    int asks, answered;    // device info asks so far, and the last one answered
    uint64_t asked;        // when the last handshake began
    int lights, rumble_off, sink;   // lights: the pattern last sent (-1 none); rumble_off: silent reports still to send after a buzz; sink: 1 + the player its rumble goes to
    int steam, sc_live, sc_owned, sc_logged;   // a Steam Controller's interface (pad_steam.h); a controller behind it; put in gamepad mode here (lizard mode back at exit); Bluetooth reports logged
    pad_steam sc;          // its joystick, from its state reports into pro_m / pro_s
    int ds3, ds3_lights;   // a DualShock 3 (pad_ds3.h), read from its report 0x01; the player its lights last showed (-2 none sent)
    pad_ds3 ds;            // its buttons and sticks, copied into pro_m / pro_s
    uint8_t report[512];   // its report buffer
} hid_pad;
static IOHIDManagerRef g_hidpad_manager;
static hid_pad *g_hidpads, *g_hidpads_waiting;   // waiting: GameController says it lists the device (gc_hint); read as HID if it has not after HIDPAD_GC_WAIT
static hid_pad *g_hidpads_gc;                    // GameController reads them: kept, unread, to count identical pads
static hid_pad *g_hidpads_steam_idle;            // Steam Controller wireless receiver interfaces with no controller connected yet
// pad_triton_mac.h, when it runs: whether it reads the Steam Controller (2026) this HID device belongs to. Its devices wait HIDPAD_TRITON_WAIT before they are
// considered here, so that one it opens exclusively is never opened here first; one it does not read (Input Monitoring refused, Steam holding it) is then read as before,
// except one Steam Input sends as its virtual pad
static int (*g_hidpad_triton)(IOHIDDeviceRef);
#define HIDPAD_TRITON_WAIT 1.0
#define HIDPAD_GC_WAIT 2.0
#define HIDPAD_TWIN_WAIT 3.0
static int g_hidpad_log, g_hidpad_motion = 1, g_twins_off, g_twins_due, g_twins_waiting;
static NSHashTable<GCController *> *g_virtual_gc_events;   // weak: a profile that has delivered input never switches to HID
static int hidpad_can_compare(GCController *c);   // front_mac.m: is its handler installed with the app focused and reading input?
static void hidpad_compare_virtual(hid_pad *d);
static void hidpad_attach(hid_pad *d);
static void hidpad_detach(hid_pad *d);
static void hidpad_read(hid_pad *d);
static void hidpad_motion(hid_pad *d, const float acc[3], const float rot[3], uint64_t ns);
static void hidpad_models_changed(void);   // the pads of a model changed: front_mac.m runs hidpad_twins_eval / _release / _take again
static int hidpad_player(const hid_pad *d);   // front_mac.m: its player, -1 before it joins
static uint64_t hidpad_entry(IOHIDDeviceRef hid);
static const char *hidpad_transport(const hid_pad *d);
static void hidpad_pro_cal_ask(hid_pad *d, int tries);

static int hidpad_is_pro(const hid_pad *d) { return d->vid == 0x057e && d->pid == 0x2009; }
// A Switch Pro Controller currently read here from its report 0x30: either an identical pad (twin) or one whose GameController profile stayed silent (virtual_hid)
static int hidpad_pro_active(const hid_pad *d) { return (d->twin || d->virtual_hid) && hidpad_is_pro(d); }
// Whether its buttons and sticks come from its reports (pro_m, pro_s) rather than its elements (st): an active Pro Controller, a pad of Nintendo's protocol in full mode
// (report 0x30), a Steam Controller (its state reports), or a DualShock 3 (its report 0x01)
static int hidpad_full(const hid_pad *d) { return hidpad_pro_active(d) || d->full || d->steam || d->ds3; }
enum { HIDPAD_COL_PAD = 1, HIDPAD_COL_OTHER = 2, HIDPAD_COL_CONSUMER = 4 };
// Ancestor collections of an element: GamePad / Joystick / MultiAxisController vs Mouse / Keyboard / Keypad vs Consumer Control.
// Physical Pointer collections are not marked OTHER because standard HID gamepad descriptors group absolute sticks under Usage (Pointer).
static int hidpad_collection_flags(IOHIDElementRef e) {
    int f = 0;
    for (IOHIDElementRef p = IOHIDElementGetParent(e); p; p = IOHIDElementGetParent(p)) {
        uint32_t page = IOHIDElementGetUsagePage(p), usage = IOHIDElementGetUsage(p);
        if (page == kHIDPage_GenericDesktop) {
            if (usage == kHIDUsage_GD_GamePad || usage == kHIDUsage_GD_Joystick || usage == kHIDUsage_GD_MultiAxisController) f |= HIDPAD_COL_PAD;
            else if (usage == kHIDUsage_GD_Mouse || usage == kHIDUsage_GD_Keyboard || usage == kHIDUsage_GD_Keypad) f |= HIDPAD_COL_OTHER;
        } else if (page == kHIDPage_Consumer && usage == kHIDUsage_Csmr_ConsumerControl) f |= HIDPAD_COL_CONSUMER;
    }
    return f;
}
static int hidpad_skip_collection(int col) { return (col & HIDPAD_COL_OTHER) && !(col & HIDPAD_COL_PAD); }
static int hidpad_accept_consumer(int col) { return (col & HIDPAD_COL_PAD) || !(col & HIDPAD_COL_CONSUMER); }
static void hidpad_value(void *ctx, IOReturn result, void *sender, IOHIDValueRef v) {
    (void)sender;
    hid_pad *d = ctx; if (result != kIOReturnSuccess || d->full) return;   // full: report 0x3F's elements are not sent any more
    IOHIDElementRef e = IOHIDValueGetElement(v);
    int col = hidpad_collection_flags(e);
    if (hidpad_skip_collection(col)) return;
    uint32_t page = IOHIDElementGetUsagePage(e), usage = IOHIDElementGetUsage(e);
    CFIndex x = IOHIDValueGetIntegerValue(v), min = IOHIDElementGetLogicalMin(e), max = IOHIDElementGetLogicalMax(e);
    if (page == kHIDPage_Button && usage >= 1 && usage <= 32) {
        uint32_t bit = 1u << (usage - 1), was = d->st.buttons & bit;
        d->st.buttons = x ? d->st.buttons | bit : d->st.buttons & ~bit;
        if (d->observing && x && !was) hidpad_compare_virtual(d);
        if (g_hidpad_log && x && !was) LOG("[hid] %s: button usage %u", d->name, usage);
    } else if (page == kHIDPage_Consumer && usage == kHIDUsage_Csmr_ACBack && hidpad_accept_consumer(col)) {
        uint8_t was = d->st.ac_back;
        d->st.ac_back = x != 0;
        if (g_hidpad_log && x && !was) LOG("[hid] %s: consumer AC Back (0x%x)", d->name, usage);
    } else if (page == kHIDPage_GenericDesktop && usage == kHIDUsage_GD_Hatswitch) {
        d->st.hat = pad_hid_hat(x, min, max);
    } else {
        if (IOHIDElementIsRelative(e)) return;
        int a = pad_hid_axis_of(page, usage); if (a < 0) return;
        a = pad_hid_axis_for(d->st.layout, a);
        float n = pad_hid_norm_bits(x, min, max, IOHIDElementGetReportSize(e));
        d->st.axis[a] = d->st.layout == PAD_HID_NINTENDO ? pad_hid_raw_axis(&d->st, a, n) : n;
    }
    if (!d->observing) hidpad_read(d);
}
static long hidpad_location(const hid_pad *d) { return [(__bridge NSNumber *)IOHIDDeviceGetProperty(d->hid, CFSTR(kIOHIDLocationIDKey)) longValue]; }
// Whether a pad is behind the entry, so that it counts as one of its model (hidpad_model_count)
static int hidpad_live(const hid_pad *d, uint64_t now) { return d->streams ? pro_live(d->heard, now) : d->heard != 0; }
static int g_hidpad_recount;
static void hidpad_recount(void) {   // pads_changed once this report is handled: it registers callbacks on the device the report came from
    if (g_hidpad_recount) return;
    g_hidpad_recount = 1;
    dispatch_async(dispatch_get_main_queue(), ^{ g_hidpad_recount = 0; hidpad_models_changed(); });
}
static void hidpad_heard(hid_pad *d, uint8_t id) {
    uint64_t now = now_ns(); int was = hidpad_live(d, now);
    if (hidpad_is_pro(d) && id == 0x30) d->streams = 1;
    d->heard = now;
    if (was) return;
    hidpad_recount();   // it counts from now on
    if (hidpad_is_pro(d) || d->proto) return;   // a pad of Nintendo's protocol is read from its reports
    IOHIDDeviceRef hid = d->hid;   // another model counts for good after one report: its reports are not needed any more
    dispatch_async(dispatch_get_main_queue(), ^{
        for (int pass = 0; pass < 2; pass++) for (hid_pad *o = pass ? g_hidpads : g_hidpads_gc; o; o = o->next)
            if (o->hid == hid && o->heard) IOHIDDeviceRegisterInputReportCallback(hid, o->report, sizeof o->report, NULL, NULL);
    });
}
static hid_pad *hidpad_read_by(IOHIDDeviceRef hid) { hid_pad *d = g_hidpads; while (d && d->hid != hid) d = d->next; return d; }   // read here, not given back or gone

// ---- Nintendo's protocol (a Pro Controller clone, pad_hid.h's PAD_NIN_PROTOCOL) ----
// Output reports go out in order on a serial queue (hidpad_start), so a Bluetooth write never holds up the run loop; without the queue (the tests), at once
static dispatch_queue_t g_hidpad_out;
#ifndef HIDPAD_NIN_STEP_NS
#define HIDPAD_NIN_STEP_NS 60000000ull     // between handshake steps, as the console's
#endif
#ifndef HIDPAD_NIN_WAIT_NS
#define HIDPAD_NIN_WAIT_NS 1000000000ull   // for the device info reply, and after the handshake for report 0x30
#endif
enum { HIDPAD_NIN_TRIES = 3, HIDPAD_NIN_STEPS = JC1_HANDSHAKE_SUBS + 1, HIDPAD_PRO_USB_LEN = 64 };   // the handshake's subcommands, then the lights; USB Pro output report length
typedef struct { uint8_t b[HIDPAD_PRO_USB_LEN]; char name[64]; } hidpad_out;   // by value into the block
_Static_assert(PAD_DS3_OUT_LEN <= HIDPAD_PRO_USB_LEN, "hidpad_out holds a DualShock 3 output report");
_Static_assert(JC1_REPORT_LEN <= HIDPAD_PRO_USB_LEN, "hidpad_out holds a Nintendo Bluetooth output report");
static size_t hidpad_pro_out_len(const hid_pad *d) { return !strcmp(hidpad_transport(d), "Bluetooth") ? JC1_REPORT_LEN : HIDPAD_PRO_USB_LEN; }
static void hidpad_write(hid_pad *d, const uint8_t *out, size_t n) {
    IOHIDDeviceRef hid = d->hid; hidpad_out o = {{0}, {0}};
    if (n > sizeof o.b) n = sizeof o.b;
    memcpy(o.b, out, n); memcpy(o.name, d->name, sizeof o.name);
    if (!g_hidpad_out) { IOReturn e = IOHIDDeviceSetReport(hid, kIOHIDReportTypeOutput, o.b[0], o.b, (CFIndex)n); if (e != kIOReturnSuccess && g_hidpad_log) LOG("[hid] '%s': output report 0x%02x failed (0x%x)", o.name, o.b[0], e); return; }
    int log = g_hidpad_log; CFRetain(hid);
    dispatch_async(g_hidpad_out, ^{
        IOReturn e = IOHIDDeviceSetReport(hid, kIOHIDReportTypeOutput, o.b[0], o.b, (CFIndex)n);
        if (e != kIOReturnSuccess && log) LOG("[hid] '%s': output report 0x%02x failed (0x%x)", o.name, o.b[0], e);
        CFRelease(hid);
    });
}
static void hidpad_send(hid_pad *d, uint8_t sub, const uint8_t *arg, size_t n) { uint8_t out[JC1_REPORT_LEN]; jc1_output_report(out, d->pro_counter++, sub, arg, n); hidpad_write(d, out, sizeof out); }
// Its player on its four lights (jc1_led_pattern: the console's patterns, all four flashing before it joins), sent when that changes: from hidpad_read and the handshake's end
static void hidpad_ds3_lights(hid_pad *d, int p);
static void hidpad_lights(hid_pad *d, int p) {
    if (d->ds3) { hidpad_ds3_lights(d, p); return; }
    if (d->twin || hidpad_pro_active(d) || !pad_hid_nin_lights(d->nin) || d->steps) return;   // twins and silent Pro Controllers do not drive player lights
    uint8_t pat = jc1_led_pattern(p); if (d->lights == pat) return;
    d->lights = pat; hidpad_send(d, JC1_SUB_LEDS, &pat, 1);
}
// Rumble: the game's two motors per player, sent every 15 ms to each pad of Nintendo's protocol with report 0x10 and each active Switch Pro Controller (twins and silent
// profiles, hidpad_pro_active; GitHub issue #4681) via jc1_rumble_encode (HD rumble: left motor on the left actuator, right on the right); a buzz goes out every tick while
// it lasts, then three reports of silence, then nothing (as pad_jc1_mac.h). Padded to 49 bytes over Bluetooth and 64 bytes over USB for Switch Pro Controllers (as haptics_apple.m).
#define HIDPAD_RUMBLE_TICK_NS 15000000ull
static jc1_rumble_hold g_hidpad_rv[DM_PLAYERS];
static os_unfair_lock g_hidpad_rv_lock = OS_UNFAIR_LOCK_INIT;
static dispatch_source_t g_hidpad_rumble_timer; static int g_hidpad_ticking, g_hidpad_rumble_exit_registered;
static int hidpad_rumbles(const hid_pad *d) { return (d->proto && d->talks && (d->nin & PAD_NIN_RUMBLE)) || hidpad_pro_active(d); }
static size_t hidpad_rumble_len(const hid_pad *d) { return hidpad_is_pro(d) ? hidpad_pro_out_len(d) : JC1_REPORT_LEN; }
static void hidpad_rumble_neutral(hid_pad *d) {
    uint8_t out[HIDPAD_PRO_USB_LEN] = {0};
    jc1_rumble_report(out, d->pro_counter++, jc1_neutral_rumble, jc1_neutral_rumble);
    hidpad_write(d, out, hidpad_rumble_len(d));
}
static void hidpad_rumble_exit(void) {
    void (^silence)(void) = ^{
        for (hid_pad *d = g_hidpads; d; d = d->next) if (d->opened && d->rumble_off > 0 && hidpad_rumbles(d)) {
            uint8_t out[HIDPAD_PRO_USB_LEN] = {0};
            jc1_rumble_report(out, d->pro_counter++, jc1_neutral_rumble, jc1_neutral_rumble);
            (void)IOHIDDeviceSetReport(d->hid, kIOHIDReportTypeOutput, out[0], out, (CFIndex)hidpad_rumble_len(d));
            d->rumble_off = 0;
        }
    };
    if (g_hidpad_out) dispatch_sync(g_hidpad_out, silence); else silence();
}
// The sink for a player whose pad rumbles (front_mac.m, dm_haptics_apple_set_sink); called on the haptics queue
static void dm_hidpad_rumble(const dm_haptic_state *st) {
    if (!st || st->player < 0 || st->player >= DM_PLAYERS) return;
    os_unfair_lock_lock(&g_hidpad_rv_lock); jc1_rumble_set(&g_hidpad_rv[st->player], st->motor); os_unfair_lock_unlock(&g_hidpad_rv_lock);
}
static void hidpad_rumble_clear_all(void) {
    os_unfair_lock_lock(&g_hidpad_rv_lock); memset(g_hidpad_rv, 0, sizeof g_hidpad_rv); os_unfair_lock_unlock(&g_hidpad_rv_lock);
}
static void hidpad_rumble_tick(void) {
    dm_vibration m[DM_PLAYERS][2]; uint32_t taken = 0;
    for (hid_pad *d = g_hidpads; d; d = d->next) {
        if (!hidpad_rumbles(d) || d->steps) continue;   // a handshake in progress: its subcommands first
        int p = hidpad_player(d), active = p >= 0 && p < DM_PLAYERS;
        if (active && !(taken >> p & 1)) { taken |= 1u << p; os_unfair_lock_lock(&g_hidpad_rv_lock); jc1_rumble_take(&g_hidpad_rv[p], m[p]); os_unfair_lock_unlock(&g_hidpad_rv_lock); }
        dm_vibration v[2] = {{0}, {0}};
        if (active) { v[0] = m[p][0]; v[1] = m[p][1]; }
        if (jc1_vibration_on(&v[0]) || jc1_vibration_on(&v[1])) d->rumble_off = 3;
        else if (d->rumble_off > 0) d->rumble_off--;
        else continue;
        uint8_t l[4], r[4], out[HIDPAD_PRO_USB_LEN] = {0};
        if (jc1_vibration_on(&v[0])) jc1_rumble_encode(&v[0], l); else memcpy(l, jc1_neutral_rumble, 4);
        if (jc1_vibration_on(&v[1])) jc1_rumble_encode(&v[1], r); else memcpy(r, jc1_neutral_rumble, 4);
        jc1_rumble_report(out, d->pro_counter++, l, r);
        hidpad_write(d, out, hidpad_rumble_len(d));
    }
}
static void hidpad_rumble_sync(void) {   // the timer runs while a pad rumbles
    if (!g_hidpad_rumble_timer) return;
    int any = 0; for (hid_pad *d = g_hidpads; d; d = d->next) any |= hidpad_rumbles(d);
    if (any && !g_hidpad_rumble_exit_registered) { g_hidpad_rumble_exit_registered = 1; atexit(hidpad_rumble_exit); }
    if (any == g_hidpad_ticking) return;
    g_hidpad_ticking = any;
    if (any) dispatch_resume(g_hidpad_rumble_timer); else dispatch_suspend(g_hidpad_rumble_timer);
}
static void hidpad_nin_step(IOHIDDeviceRef hid) {
    hid_pad *d = hidpad_read_by(hid); if (!d || !d->proto || !d->steps) return;
    uint8_t out[JC1_REPORT_LEN], sub = jc1_handshake_report(HIDPAD_NIN_STEPS - d->steps--, d->pro_counter++, out);
    if (sub) hidpad_write(d, out, sizeof out); else { d->lights = -1; hidpad_lights(d, hidpad_player(d)); }
    if (d->steps) { dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_NIN_STEP_NS), dispatch_get_main_queue(), ^{ hidpad_nin_step(hid); }); return; }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_NIN_WAIT_NS), dispatch_get_main_queue(), ^{
        hid_pad *h = hidpad_read_by(hid);
        if (h && h->proto && !h->full && !h->steps) LOG("controller '%s' (HID): answers Nintendo's subcommands but sends no report 0x30 after the handshake: read from its report 0x3F (lights set; no motion)", h->name);
    });
}
// The handshake: device info first, which a pad of the protocol answers in report 0x21 (hidpad_nin_reply goes on from there); asked HIDPAD_NIN_TRIES times, a second apart
static void hidpad_nin_ask(hid_pad *d) {
    d->tries++; d->asked = now_ns(); d->steps = 0; int ask = ++d->asks;
    uint8_t out[JC1_REPORT_LEN]; jc1_handshake_report(0, d->pro_counter++, out); hidpad_write(d, out, sizeof out);
    IOHIDDeviceRef hid = d->hid;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_NIN_WAIT_NS), dispatch_get_main_queue(), ^{
        hid_pad *h = hidpad_read_by(hid); if (!h || !h->proto || h->answered >= ask || h->asks != ask) return;   // answered, or asked again since
        if (h->tries < HIDPAD_NIN_TRIES) { hidpad_nin_ask(h); return; }
        hidpad_lights(h, hidpad_player(h));   // lights can work even when device info or full mode does not
        if (!h->talks) LOG("controller '%s' (HID): its descriptor is Nintendo's but it does not answer the device info subcommand: read from its report 0x3F (player lights sent; no motion or rumble)", h->name);
        else LOG("controller '%s' (HID): no answer to the device info subcommand since it fell back to report 0x3F: read from that report", h->name);
    });
}
static void hidpad_nin_reply(hid_pad *d, const uint8_t *r, size_t n) {
    if (jc1_reply_sub(r, n) == JC1_SUB_DEVICE_INFO) d->answered = d->asks;
    if (jc1_reply_sub(r, n) == JC1_SUB_DEVICE_INFO && !d->steps && (!d->talks || !d->full)) {   // the rest of the handshake (again, after a fall back to report 0x3F)
        if (!d->talks) LOG("controller '%s' (HID): answers Nintendo's subcommands: asking for full mode, its sensor, vibration and stick calibrations", d->name);
        d->talks = 1; d->steps = HIDPAD_NIN_STEPS - 1; d->rumble_off = 0; hidpad_rumble_sync();
        IOHIDDeviceRef hid = d->hid;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_NIN_STEP_NS), dispatch_get_main_queue(), ^{ hidpad_nin_step(hid); });
        return;
    }
    if (jc1_unit_cal(&d->unit, r, n)) { LOG("[hid] '%s': IMU factory calibration received", d->name); return; }
    int set = pad_pro_spi_reply(&d->pro, r, n);
    for (int k = 0; k < 2; k++) if (set >> k & 1)
        LOG("[hid] '%s': %s stick, %s calibration: rest %d %d, reach %d-%d %d-%d", d->name, k ? "right" : "left", d->pro.cal[k] == 2 ? "user" : "factory",
            d->pro.rest[2 * k], d->pro.rest[2 * k + 1], d->pro.reach[2 * k][0], d->pro.reach[2 * k][1], d->pro.reach[2 * k + 1][0], d->pro.reach[2 * k + 1][1]);
}
// A report 0x30: buttons, sticks and gyro, as a Pro Controller's
static void hidpad_full_report(hid_pad *d, const uint8_t *r, size_t n) {
    if (!pad_pro_decode(&d->pro, r, n, &d->pro_m, d->pro_s)) return;
    if (d->proto) d->pro_m = pad_hid_nin_buttons(&d->st, d->pro_m, r[4]);
    if (!d->pro_logged) { d->pro_logged = 1; LOG("[hid] '%s' at USB location 0x%lx: first report 0x30, sticks at rest %d %d, %d %d", d->name, hidpad_location(d), d->pro.rest[0], d->pro.rest[1], d->pro.rest[2], d->pro.rest[3]); }
    hidpad_read(d);
    if (!g_hidpad_motion) return;
    if (d->proto) {
        jc1_sample s[JC1_IMU_SAMPLES]; int k = jc1_input(&d->unit, r, n, 1, now_ns(), s);
        for (int i = 0; i < k; i++) hidpad_motion(d, s[i].acc, s[i].rot, s[i].ns);
    } else {
        pro_motion_sample s[3]; int k = pro_motion_decode(&d->motion, r, n, now_ns(), s);
        for (int i = 0; i < k; i++) hidpad_motion(d, s[i].acc, s[i].rot, s[i].ns);
    }
}
// Its input reports: each stamps heard (hidpad_listen). A twin Pro Controller's are read: 0x30 its buttons, sticks and gyro, 0x21 the answer to its stick calibration read
// (hidpad_pro_cal_ask). A pad of Nintendo's protocol's: 0x21 its subcommand replies, 0x30 as a Pro Controller's, 0x3F (read from its elements) while it is not in full mode
static void hidpad_report(void *ctx, IOReturn result, void *sender, IOHIDReportType type, uint32_t report_id, uint8_t *r, CFIndex len) {
    (void)sender; (void)report_id;
    hid_pad *d = ctx;
    if (result != kIOReturnSuccess || type != kIOHIDReportTypeInput || len < 1) return;
    hidpad_heard(d, r[0]);
    size_t n = (size_t)len;
    // A physical Switch Pro Controller whose GameController profile stays silent: compare only on gameplay buttons from report 0x30
    // (pad_pro_buttons excludes Home, Capture and the USB charging-grip bit, none of which fire extendedGamepad.valueChangedHandler).
    if (d->observing && hidpad_is_pro(d) && r[0] == 0x30 && n >= 12) {
        uint64_t b = pad_pro_buttons(r);
        if (b & ~d->obs_buttons) hidpad_compare_virtual(d);
        d->obs_buttons = b;
    }
    if (d->proto) {
        if (r[0] == 0x21) { hidpad_nin_reply(d, r, n); return; }
        if (r[0] == PAD_HID_NIN_REPORT && d->full) {   // back in its simple report (a wake resets it): read from it, and the handshake again
            d->full = 0; d->pro_logged = 0; LOG("controller '%s' (HID): back in report 0x3F: read from it, and asked for full mode again", d->name);
            if (!d->steps) { d->tries = 0; hidpad_nin_ask(d); }
            return;
        }
        if (r[0] == 0x30 && !d->full && n >= JC1_REPORT_LEN) {
            d->full = 1;   // d->pro keeps the calibration it answered, else measures itself from this report on (pad_pro_decode)
            LOG("controller '%s' (HID): in full mode: read from its report 0x30 (buttons, sticks by its %s, motion%s)", d->name,
                d->pro.cal[0] || d->pro.cal[1] ? "calibration" : "own reach", d->nin & PAD_NIN_RUMBLE ? ", rumble" : "");
        }
        if (d->full) hidpad_full_report(d, r, n);
        return;
    }
    if (!hidpad_pro_active(d)) return;
    if (r[0] == 0x21) {
        int set = pad_pro_spi_reply(&d->pro, r, n);
        for (int k = 0; k < 2; k++) if (set >> k & 1)
            LOG("[hid] Pro Controller at USB location 0x%lx: %s stick, %s calibration: rest %d %d, reach %d-%d %d-%d", hidpad_location(d), k ? "right" : "left", d->pro.cal[k] == 2 ? "user" : "factory",
                d->pro.rest[2 * k], d->pro.rest[2 * k + 1], d->pro.reach[2 * k][0], d->pro.reach[2 * k][1], d->pro.reach[2 * k + 1][0], d->pro.reach[2 * k + 1][1]);
        return;
    }
    hidpad_full_report(d, r, n);
}
static hid_pad *hidpad_unlink(hid_pad **list, IOHIDDeviceRef hid) {
    while (*list && (*list)->hid != hid) list = &(*list)->next;
    hid_pad *d = *list; if (d) *list = d->next; return d;
}
// Whether GameController lists a controller of this name with the profile front_mac.m reads (vendorName is the HID product string). A second pad of the same model counts as listed with the first
static int hidpad_gc_listed(const char *name) { for (GCController *c in GCController.controllers) if (c.extendedGamepad && c.vendorName && !strcmp(c.vendorName.UTF8String, name)) return 1; return 0; }
// The vendors whose pads GameController supports itself (Xbox, PlayStation, Switch controllers). The name match cannot vouch for them: a DualShock 4's HID product string is
// "Wireless Controller", and combined Joy-Cons are one GCController for two HID devices, so each would also be read as HID after the wait and take a player of its own
static int hidpad_gc_native(int vid) { return vid == 0x045e || vid == 0x054c || vid == 0x057e; }
static int hidpad_twin_able(const hid_pad *d) { return !d->steam && (hidpad_is_pro(d) || !hidpad_gc_native(d->vid)); }
// Its reading stops: no callback is left with it
static void hidpad_stop(hid_pad *d) {
    IOHIDDeviceRegisterInputValueCallback(d->hid, NULL, NULL);
    IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, NULL, NULL);
}
// Opens and schedules one device nonexclusively (GameController and other apps keep it; output reports serve twin Pro calibration reads and Nintendo's protocol).
// A refusal costs this device only. kIOReturnNotPermitted (0xe00002e2): macOS gates keyboard/mouse-class HID devices behind Input Monitoring (IOHIDDeviceOpen requests
// access itself on the first refusal and lists the app under Input Monitoring, off; an ad hoc signed app is authorized by cdhash, so a rebuild must be removed and re-allowed).
static int hidpad_open(hid_pad *d) {
    if (d->opened) return 1;
    IOReturn r = IOHIDDeviceOpen(d->hid, kIOHIDOptionsTypeNone);
    if (r == kIOReturnSuccess) {
        IOHIDDeviceScheduleWithRunLoop(d->hid, CFRunLoopGetMain(), kCFRunLoopCommonModes);
        return d->opened = 1;
    }
    if (r != kIOReturnNotPermitted) {
        LOG("[RED] controller '%s' (HID, %04x:%04x): not read: cannot open it (0x%x); other controllers still work", d->name, d->vid, d->pid, r);
        return 0;
    }
    IOHIDAccessType a = IOHIDCheckAccess(kIOHIDRequestTypeListenEvent);
    LOG("[RED] controller '%s' (HID, %04x:%04x): not read: macOS requires Input Monitoring for this device (%s; it may also declare a keyboard or mouse). "
        "Other controllers still work; to use this device, allow this game in System Settings > Privacy & Security > Input Monitoring and start it again "
        "(if it is already allowed there, remove it with (-), start it and allow it again)%s",
        d->name, d->vid, d->pid,
        a == kIOHIDAccessTypeGranted ? "on for this game, yet refused" : a == kIOHIDAccessTypeDenied ? "off for this game" : "macOS asks for it now",
        pad_steam_is(d->vid, d->pid) ? ". By its cable or its wireless receiver the controller needs no permission" : "");
    return 0;
}
// Its reports stamp heard while it may still be counted as one of its model: always for a Pro Controller (its 0x30 says it is there), another model until its first
static void hidpad_listen(hid_pad *d) {
    if (g_twins_off || !hidpad_twin_able(d) || (!hidpad_is_pro(d) && d->heard)) return;
    if (!hidpad_open(d)) return;
    IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_report, d);
}
static void hidpad_observe_virtual(hid_pad *d);
static void hidpad_drop(hid_pad *d) {
    if (d->opened) {
        hidpad_stop(d);
        if (g_hidpad_out) dispatch_sync(g_hidpad_out, ^{});   // drain queued output reports before closing the device (as pad_jc1_mac.h)
        IOHIDDeviceUnscheduleFromRunLoop(d->hid, CFRunLoopGetMain(), kCFRunLoopCommonModes);
        IOHIDDeviceClose(d->hid, kIOHIDOptionsTypeNone);
        d->opened = 0;
    }
    if (d->silent_profile) CFRelease(d->silent_profile);
    CFRelease(d->hid); free(d);
}
static void hidpad_keep_gc(hid_pad *d) {
    if (d->opened) {
        if (d->rumble_off > 0 && hidpad_rumbles(d)) { hidpad_rumble_neutral(d); d->rumble_off = 0; }
        hidpad_stop(d);
    }
    if (d->silent_profile) { CFRelease(d->silent_profile); d->silent_profile = NULL; }
    d->virtual_hid = d->observing = d->check_pending = 0; d->obs_buttons = 0;
    d->twin = d->twin_want = 0; d->proto = d->talks = d->full = d->steps = 0; d->next = g_hidpads_gc; g_hidpads_gc = d; hidpad_listen(d);
    hidpad_observe_virtual(d);
    hidpad_rumble_sync();
}
static void hidpad_use(hid_pad *d) {
    if (!hidpad_open(d)) { hidpad_drop(d); return; }
    d->next = g_hidpads; g_hidpads = d;
    IOHIDDeviceRegisterInputValueCallback(d->hid, hidpad_value, d);
    d->proto = pad_hid_nin_protocol(d->nin); d->lights = -1;
    jc1_unit_init(&d->unit);
    if (d->proto) {   // its reports, from now on: the device info reply first
        LOG("controller '%s' (HID, %04x:%04x): Nintendo's report descriptor (input 0x3F, 0x21, 0x30; output 0x01%s): asking for its device info", d->name, d->vid, d->pid,
            d->nin & PAD_NIN_RUMBLE ? ", 0x10" : "");
        IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_report, d);
    }
    hidpad_attach(d);
    if (d->proto) hidpad_nin_ask(d);
    else hidpad_lights(d, hidpad_player(d));
    // HID has no standard button numbering: the default map is 8BitDo's, so another vendor's pad may have its buttons in other places
    if (d->st.layout == PAD_HID_NINTENDO) {
        if (!d->proto) LOG("controller '%s' (HID, %04x:%04x): buttons in Nintendo's report 0x3F: read with its numbering", d->name, d->vid, d->pid);
    } else if (d->st.layout == PAD_HID_X360)
        LOG("controller '%s' (HID, %04x:%04x): Xbox 360 layout (Z / Rz triggers, Rx / Ry right stick)", d->name, d->vid, d->pid);
    else if (d->st.layout == PAD_HID_SWITCH_WIRED)
        LOG("controller '%s' (HID, %04x:%04x): Switch wired HID layout (1 Y, 2 B, 3 A, 4 X)", d->name, d->vid, d->pid);
    else if (d->vid != PAD_HID_DEFAULT_VENDOR && !getenv("DM_HID_MAP"))
        LOG("controller '%s' (HID, %04x:%04x): buttons use 8BitDo's numbering; if they are in the wrong places, DM_HID_LOG=1 logs each button's number for a DM_HID_MAP", d->name, d->vid, d->pid);
}
// Start reading an active Switch Pro Controller (twin or silent GameController profile) from report 0x30 with HD rumble and SPI stick calibration.
// Sends subcommand 0x48 (enable vibration) first and spaces SPI calibration reads by HIDPAD_NIN_STEP_NS so back-to-back subcommands are not dropped.
static void hidpad_pro_begin(hid_pad *d) {
    d->pro = (pad_pro){0}; d->pro_m = 0; memset(d->pro_s, 0, sizeof d->pro_s); d->motion = (pro_motion){0}; d->pro_logged = 0; d->rumble_off = 0;
    IOHIDDeviceRegisterInputValueCallback(d->hid, NULL, NULL);
    IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_report, d);
    uint8_t out[HIDPAD_PRO_USB_LEN] = {0}, on = 1;
    jc1_output_report(out, d->pro_counter++, JC1_SUB_VIBRATION, &on, 1);
    hidpad_write(d, out, hidpad_pro_out_len(d));
    hidpad_rumble_sync();
    hidpad_attach(d);
    id device = (__bridge id)d->hid;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_NIN_STEP_NS), dispatch_get_main_queue(), ^{
        hid_pad *h = hidpad_read_by((__bridge IOHIDDeviceRef)device);
        if (h && hidpad_pro_active(h) && !h->pro.cal[0] && !h->pro.cal[1]) hidpad_pro_cal_ask(h, 3);
    });
}
// Switch a silent physical Switch Pro Controller onto report 0x30 (buttons, calibrated sticks, gyro, HD rumble), matching the twin Pro path without setting d->twin.
static void hidpad_use_pro(hid_pad *d) {
    if (!hidpad_open(d)) { hidpad_drop(d); return; }
    d->next = g_hidpads; g_hidpads = d;
    hidpad_pro_begin(d);
}
static int hidpad_gc_matches(GCController *c, const hid_pad *d) {
    if (!c.extendedGamepad) return 0;
    if (hidpad_is_pro(d)) return [c.productCategory isEqualToString:@"Switch Pro Controller"];
    return c.vendorName && !strcmp(c.vendorName.UTF8String, d->name);
}
// A HID event and the corresponding GC callback can arrive in either order. Only compare a real button press,
// with exactly one matching device and one profile. Idle reports, focus loss and duplicate controllers prove nothing.
static GCController *hidpad_unique_profile(hid_pad *d) {
    int pro = hidpad_is_pro(d);
    uint64_t now = pro ? now_ns() : 0;
    for (int pass = 0; pass < 3; pass++)
        for (hid_pad *o = pass == 0 ? g_hidpads_gc : pass == 1 ? g_hidpads : g_hidpads_waiting; o; o = o->next)
            if (o != d && (pro ? hidpad_is_pro(o) && hidpad_live(o, now) : !strcmp(o->name, d->name))) return nil;
    GCController *match = nil;
    for (GCController *c in GCController.controllers) if (hidpad_gc_matches(c, d)) {
        if (match) return nil;
        match = c;
    }
    return match;
}
static void hidpad_unobserve(hid_pad *d) {
    if (!d->observing) return;
    d->observing = 0;
    d->check_pending = 0;
    d->obs_buttons = 0;
    IOHIDDeviceRegisterInputValueCallback(d->hid, NULL, NULL);
    // Keep the device open if hidpad_listen is watching its reports for twin counting.
    if (d->opened && (g_twins_off || !hidpad_twin_able(d) || (!hidpad_is_pro(d) && d->heard))) {
        IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, NULL, NULL);
        if (g_hidpad_out) dispatch_sync(g_hidpad_out, ^{});   // drain any queued output reports before closing
        IOHIDDeviceUnscheduleFromRunLoop(d->hid, CFRunLoopGetMain(), kCFRunLoopCommonModes);
        IOHIDDeviceClose(d->hid, kIOHIDOptionsTypeNone);
        d->opened = 0;
    }
}
static void hidpad_observe_virtual(hid_pad *d) {
    if (!d->virtual_auto || d->observing) return;
    GCController *c = hidpad_unique_profile(d);
    if (c && g_virtual_gc_events && [g_virtual_gc_events containsObject:c]) return;
    if (!hidpad_open(d)) return;
    d->observing = 1;
    d->obs_buttons = 0;
    if (hidpad_is_pro(d)) IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_report, d);
    else IOHIDDeviceRegisterInputValueCallback(d->hid, hidpad_value, d);
}
static void hidpad_gc_event(GCController *c) {
    if (!c) return;
    if (!g_virtual_gc_events) g_virtual_gc_events = [NSHashTable weakObjectsHashTable];
    if ([g_virtual_gc_events containsObject:c]) return;
    [g_virtual_gc_events addObject:c];
    for (hid_pad *d = g_hidpads_gc; d; d = d->next)
        if (d->observing && hidpad_unique_profile(d) == c) hidpad_unobserve(d);
}
static void hidpad_gc_disconnected(GCController *c) {
    if (c && g_virtual_gc_events) [g_virtual_gc_events removeObject:c];
}
static void hidpad_compare_virtual(hid_pad *d) {
    if (d->check_pending) return;
    GCController *c = hidpad_unique_profile(d);
    if (!c) return;
    if (g_virtual_gc_events && [g_virtual_gc_events containsObject:c]) { hidpad_unobserve(d); return; }
    if (!hidpad_can_compare(c)) return;
    d->check_pending = 1;
    id device = (__bridge id)d->hid;   // retain the device and look it up again after a possible disconnect
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        hid_pad *w = g_hidpads_gc;
        while (w && w->hid != (__bridge IOHIDDeviceRef)device) w = w->next;
        if (!w || !w->check_pending) return;
        w->check_pending = 0;
        if (hidpad_unique_profile(w) != c || !hidpad_can_compare(c)) return;
        if (g_virtual_gc_events && [g_virtual_gc_events containsObject:c]) { hidpad_unobserve(w); return; }
        w->silent_profile = CFBridgingRetain(c);
        w->observing = 0;
        w->obs_buttons = 0;
        w->virtual_hid = 1;
        if (hidpad_is_pro(w)) {
            LOG("[hid] '%s' (%04x:%04x) at USB location 0x%lx, %s, registry entry 0x%llx: raw report 0x30 button input while GameController was silent; switching to report 0x30",
                w->name, w->vid, w->pid, hidpad_location(w), hidpad_transport(w), (unsigned long long)hidpad_entry(w->hid));
            hidpad_models_changed();   // release the GC player slot before HID takes it
            if (hidpad_unlink(&g_hidpads_gc, w->hid)) hidpad_use_pro(w);
            return;
        }
        LOG("[hid] '%s': button input on virtual HID while GameController was silent; switching readers", w->name);
        hidpad_models_changed();   // release the GC player slot before HID takes it and publishes the current state
        if (hidpad_unlink(&g_hidpads_gc, w->hid)) hidpad_use(w);
    });
}
// ---- Valve's first Steam Controller (pad_steam.h) ----
// Read from its vendor interface (usage page 0xFF00; a wireless receiver has one per controller it pairs; over Bluetooth LE the vendor collection of its one device, whose
// reports and commands are segments, pad_steam_ble_*) in gamepad mode: the firmware's keys and mouse are off while the
// game runs and back on at exit (atexit: a quit, ⌘Q or the window closed; not after SIGTERM or a crash, after which it stays a gamepad until it is turned off or plugged in
// again). A receiver's interface counts as a controller from its connect event (asked for with PAD_STEAM_CMD_WIRELESS_STATE) or its first state report until its
// disconnect event. Like any raw HID pad it becomes a player at its first button press.
// Left alone while Steam holds it: Steam (steam_osx) opens every Steam Controller while it runs and drives it itself. A game started in Steam with Steam Input gets it as
// Steam's virtual pad (GamePad-N, 045e:028e, hidpad_found's virtual path), and Steam lists the controller in SDL_GAMECONTROLLER_IGNORE_DEVICES; in a game started on its
// own, Steam's desktop configuration turns it into keys and a mouse (by default the joystick types the arrow keys, A Return, B Space: the d-pad, + and a shake here), which
// reading it here as well would only add to. So the log says to start the game from Steam or quit Steam first. DM_STEAM_PAD=0 leaves the controller alone.
static int g_steam_pad = 1, g_steam_exit_registered;
#ifndef HIDPAD_STEAM_HELD
#define HIDPAD_STEAM_HELD hidpad_steam_held
#endif
// Whether Steam holds the device: one of its user clients was opened by steam_osx (IOUserClientCreator "pid N, steam_osx")
static int hidpad_steam_held(IOHIDDeviceRef hid) {
    io_iterator_t it; int held = 0;
    if (IORegistryEntryGetChildIterator(IOHIDDeviceGetService(hid), kIOServicePlane, &it) != KERN_SUCCESS) return 0;
    for (io_object_t c; !held && (c = IOIteratorNext(it)); IOObjectRelease(c)) {
        CFTypeRef who = IORegistryEntryCreateCFProperty(c, CFSTR("IOUserClientCreator"), kCFAllocatorDefault, 0); char s[128];
        if (who && CFGetTypeID(who) == CFStringGetTypeID() && CFStringGetCString(who, s, sizeof s, kCFStringEncodingUTF8)) held = pad_steam_creator(s);
        if (who) CFRelease(who);
    }
    IOObjectRelease(it);
    return held;
}
// A command, in order with the other output on the output queue, tried again for a while (Linux's hid-steam: a receiver's controller can refuse one at first); at once
// without the queue (the tests) or when now is set (exit). Over USB one feature report, report ID 0; over Bluetooth its segments, feature report 3
typedef struct { uint8_t b[PAD_STEAM_LEN]; } hidpad_steam_cmd;   // by value into the block
static int hidpad_steam_gone(IOReturn e) { return e == kIOReturnNotAttached || e == kIOReturnNoDevice || e == MACH_SEND_INVALID_DEST; }
static IOReturn hidpad_steam_set(IOHIDDeviceRef hid, int ble, const uint8_t *cmd) {
    if (!ble) return IOHIDDeviceSetReport(hid, kIOHIDReportTypeFeature, 0, cmd, PAD_STEAM_LEN);
    uint8_t seg[4][PAD_STEAM_BLE_LEN]; int n = pad_steam_ble_cmd(cmd, seg); IOReturn e = kIOReturnSuccess;
    for (int i = 0; i < n && e == kIOReturnSuccess; i++) e = IOHIDDeviceSetReport(hid, kIOHIDReportTypeFeature, PAD_STEAM_BLE_REPORT, seg[i], PAD_STEAM_BLE_LEN);
    return e;
}
static void hidpad_steam_send(const hid_pad *d, const uint8_t *cmd, int now) {
    hidpad_steam_cmd c; memcpy(c.b, cmd, sizeof c.b);
    IOHIDDeviceRef hid = d->hid; int ble = d->pid == PAD_STEAM_PID_BLE;
    if (now || !g_hidpad_out) { IOReturn e = hidpad_steam_set(hid, ble, c.b); if (e != kIOReturnSuccess) LOG("[RED] Steam Controller: command 0x%02x failed (0x%x)", c.b[0], e); return; }
    CFRetain(hid);
    dispatch_async(g_hidpad_out, ^{
        IOReturn e = kIOReturnError;
        for (int i = 0; i < 10 && (e = hidpad_steam_set(hid, ble, c.b)) != kIOReturnSuccess && !hidpad_steam_gone(e); i++) usleep(20000);
        if (e != kIOReturnSuccess && !hidpad_steam_gone(e)) LOG("[RED] Steam Controller: command 0x%02x failed (0x%x)", c.b[0], e);
        CFRelease(hid);
    });
}
// Lizard mode back for every controller put in gamepad mode here, after the commands still queued (atexit, registered only once a controller enters gamepad mode)
static void hidpad_steam_exit(void) {
    void (^restore)(void) = ^{
        for (hid_pad *d = g_hidpads; d; d = d->next) if (d->steam && d->sc_owned) {
            uint8_t cmd[PAD_STEAM_LEN];
            pad_steam_cmd(cmd, PAD_STEAM_CMD_DEFAULT_MAPPINGS); hidpad_steam_send(d, cmd, 1);
            pad_steam_cmd(cmd, PAD_STEAM_CMD_DEFAULT_SETTINGS); hidpad_steam_send(d, cmd, 1);
            pad_steam_lizard_settings(cmd); hidpad_steam_send(d, cmd, 1);
            d->sc_owned = 0;
        }
    };
    if (g_hidpad_out) dispatch_sync(g_hidpad_out, restore); else restore();
}
static void hidpad_steam_gamepad(hid_pad *d) {   // its firmware's keys and mouse off
    if (!g_steam_exit_registered) { g_steam_exit_registered = 1; atexit(hidpad_steam_exit); }
    uint8_t cmd[PAD_STEAM_LEN];
    pad_steam_cmd(cmd, PAD_STEAM_CMD_CLEAR_MAPPINGS); hidpad_steam_send(d, cmd, 0);
    pad_steam_gamepad_settings(cmd); hidpad_steam_send(d, cmd, 0);
    d->sc_owned = 1;
}
// A controller came (moved onto g_hidpads, gamepad mode, then a player at its first press) or went (released, moved off g_hidpads before hidpad_detach, its player freed)
static void hidpad_steam_live(hid_pad *d, int live) {
    if (live == d->sc_live) return;
    d->sc_live = live;
    if (live) {
        hidpad_unlink(&g_hidpads_steam_idle, d->hid);
        d->next = g_hidpads; g_hidpads = d;
        hidpad_steam_gamepad(d);
        LOG("controller '%s' (HID, %04x:%04x): read from its own reports, in gamepad mode (its keys and mouse are back when the game quits)", d->name, d->vid, d->pid);
        hidpad_attach(d);
        return;
    }
    d->sc_owned = 0; d->sc = (pad_steam){{0}}; d->pro_m = 0; memset(d->pro_s, 0, sizeof d->pro_s);
    hidpad_read(d);   // nothing stays pressed even when merged beside another controller
    hidpad_unlink(&g_hidpads, d->hid);
    d->next = g_hidpads_steam_idle; g_hidpads_steam_idle = d;
    hidpad_detach(d);
}
static void hidpad_steam_report(void *ctx, IOReturn result, void *sender, IOHIDReportType type, uint32_t report_id, uint8_t *r, CFIndex len) {
    (void)sender; (void)report_id;
    hid_pad *d = ctx;
    if (result != kIOReturnSuccess || type != kIOHIDReportTypeInput || len < 1) return;
    int ble = d->pid == PAD_STEAM_PID_BLE, ev = ble ? 0 : pad_steam_wireless(r, (size_t)len);
    if (ev) { hidpad_steam_live(d, ev > 0); return; }
    if (g_hidpad_log && ble && len >= PAD_STEAM_BLE_LEN && r[0] == PAD_STEAM_BLE_REPORT && d->sc_logged < 16 && !(!(r[1] & 7) && (r[2] & 0x0F) == PAD_STEAM_BLE_STATUS)) {
        char hex[3 * PAD_STEAM_BLE_LEN + 1]; for (int i = 0; i < PAD_STEAM_BLE_LEN; i++) snprintf(hex + 3 * i, 4, " %02x", r[i]);   // DM_HID_LOG: its first segments but the status
        LOG("[hid] %s: Bluetooth report%s", d->name, hex); d->sc_logged++;
    }
    uint32_t was = d->sc.bits;
    // the battery, once a second; over Bluetooth also a segment of a longer packet, and its mouse and keyboard reports (report IDs 1 and 2) while lizard mode lasts
    if (!(ble ? pad_steam_ble_state : pad_steam_state)(&d->sc, r, (size_t)len, &d->pro_m, d->pro_s)) return;
    if (g_hidpad_log && d->sc.bits != was)   // DM_HID_LOG: each change of its button bits (PAD_STEAM_*) and the Switch buttons they press (DM_BTN_*)
        LOG("[hid] %s: button bits 0x%06x, left pad at (%d, %d): Switch buttons 0x%llx", d->name, d->sc.bits, d->sc.lpad[0], d->sc.lpad[1], (unsigned long long)d->pro_m);
    if (!d->sc_live) hidpad_steam_live(d, 1);   // a receiver's controller that sends before its connect event arrives
    hidpad_read(d);
}
static void hidpad_steam_found(hid_pad *d) {
    d->steam = 1; snprintf(d->name, sizeof d->name, "Steam Controller");
    if (pad_steam_listed(getenv("SDL_GAMECONTROLLER_IGNORE_DEVICES"), d->vid, d->pid)) {
        LOG("controller '%s' (HID, %04x:%04x): Steam started this game with Steam Input, which sends this controller as Steam's virtual pad (SDL_GAMECONTROLLER_IGNORE_DEVICES): "
            "read through that pad, not here", d->name, d->vid, d->pid);
        hidpad_drop(d); return;
    }
    if (HIDPAD_STEAM_HELD(d->hid)) {
        LOG("controller '%s' (HID, %04x:%04x): Steam is running and reads it itself, so it is not read here. Start the game from Steam (Steam Input sends it as Steam's "
            "virtual pad), or quit Steam before starting the game", d->name, d->vid, d->pid);
        hidpad_drop(d); return;
    }
    if (!hidpad_open(d)) { hidpad_drop(d); return; }   // after the checks above: one left to Steam is not opened, so over Bluetooth it needs no Input Monitoring
    d->next = g_hidpads_steam_idle; g_hidpads_steam_idle = d;
    IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_steam_report, d);
    if (d->pid != PAD_STEAM_PID_RECEIVER) { hidpad_steam_live(d, 1); return; }
    uint8_t cmd[PAD_STEAM_LEN]; pad_steam_cmd(cmd, PAD_STEAM_CMD_WIRELESS_STATE); hidpad_steam_send(d, cmd, 0);   // answered with a connect or disconnect event
}

// ---- Sony's DualShock 3 (pad_ds3.h) ----
// GameController does not support it and macOS has no driver for it, so over USB it stays a HID joystick that sends nothing (its lights blink) until it is put in
// operational mode here (GET feature report 0xF2, then 0xF5). Then it is read from its report 0x01, and its lights show its player (output report 0x01).
// Bluetooth is not supported here (pairing on macOS requires writing the host Bluetooth address over USB first). DM_DS3=0 leaves it alone.
static int g_ds3_pad = 1;
static void hidpad_ds3_lights(hid_pad *d, int p) {
    if (d->ds3_lights == p) return;
    d->ds3_lights = p;
    uint8_t out[PAD_DS3_OUT_LEN]; size_t n = pad_ds3_output(out, p, 0, 0);
    hidpad_write(d, out, n);
}
static void hidpad_ds3_report(void *ctx, IOReturn result, void *sender, IOHIDReportType type, uint32_t report_id, uint8_t *r, CFIndex len) {
    (void)sender; (void)report_id;
    hid_pad *d = ctx;
    if (result != kIOReturnSuccess || type != kIOHIDReportTypeInput || len < 1) return;
    if (!pad_ds3_decode(&d->ds, r, (size_t)len)) return;
    if (!d->heard) LOG("controller '%s' (HID, %04x:%04x): DualShock 3 operational: read from its report 0x01", d->name, d->vid, d->pid);
    d->heard = now_ns();
    if (g_hidpad_log) LOG("[hid] %s: Switch buttons 0x%llx, L2 %u R2 %u, sticks %d %d %d %d", d->name, (unsigned long long)d->ds.buttons, d->ds.l2, d->ds.r2, d->ds.s[0], d->ds.s[1], d->ds.s[2], d->ds.s[3]);
    d->pro_m = d->ds.buttons; memcpy(d->pro_s, d->ds.s, sizeof d->pro_s);
    hidpad_read(d);
}
static void hidpad_ds3_found(hid_pad *d) {
    d->ds3 = 1; d->ds3_lights = -2;
    const char *t = hidpad_transport(d);
    if (!strcmp(t, "Bluetooth")) {
        LOG("controller '%s' (HID, %04x:%04x, Bluetooth): DualShock 3 over Bluetooth is not supported; plug it in by USB", d->name, d->vid, d->pid);
        hidpad_drop(d); return;
    }
    if (!hidpad_open(d)) { hidpad_drop(d); return; }
    IOHIDDeviceRegisterInputReportCallback(d->hid, d->report, sizeof d->report, hidpad_ds3_report, d);
    uint8_t f2[64] = {0}; CFIndex n = sizeof f2;
    IOReturn e = IOHIDDeviceGetReport(d->hid, kIOHIDReportTypeFeature, 0xF2, f2, &n);
    if (e == kIOReturnSuccess) {
        uint8_t f5[64] = {0}; CFIndex n5 = sizeof f5;
        (void)IOHIDDeviceGetReport(d->hid, kIOHIDReportTypeFeature, 0xF5, f5, &n5);
    }
    if (e != kIOReturnSuccess) {
        LOG("[RED] controller '%s' (HID, %04x:%04x, %s): DualShock 3: cannot put it in operational mode (0x%x): not read", d->name, d->vid, d->pid, t, e);
        hidpad_drop(d); return;
    }
    LOG("controller '%s' (HID, %04x:%04x, %s): DualShock 3 put in operational mode", d->name, d->vid, d->pid, t);
    d->next = g_hidpads; g_hidpads = d;
    hidpad_attach(d);
    hidpad_ds3_lights(d, hidpad_player(d));   // steady lights: before it joins, all off
}

// The device's I/O Registry entry: IOHIDManager hands one device over once per matching dictionary it meets (a Pro Controller meets both the GamePad usage
// and its vendor / product one), each time as a new IOHIDDeviceRef, so a pad is known by its entry, not by its reference
static uint64_t hidpad_entry(IOHIDDeviceRef hid) { uint64_t id = 0; IORegistryEntryGetRegistryEntryID(IOHIDDeviceGetService(hid), &id); return id; }
static int hidpad_known(const hid_pad *list, IOHIDDeviceRef hid, uint64_t entry) {
    for (const hid_pad *d = list; d; d = d->next) if (d->hid == hid || (entry && hidpad_entry(d->hid) == entry)) return 1;
    return 0;
}
static void hidpad_found(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef hid) {
    (void)ctx; (void)sender;
    if (result != kIOReturnSuccess || IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue) return;
    if (g_hidpad_triton) {
        int vid = [(__bridge NSNumber *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDVendorIDKey)) intValue], pid = [(__bridge NSNumber *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDProductIDKey)) intValue];
        if (vid == 0x28DE && pid >= 0x1302 && pid <= 0x1305) {
            if (!ctx) {   // once more after the wait, while the device is still there
                CFRetain(hid);
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(HIDPAD_TRITON_WAIT * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                    if (IORegistryEntryInPlane(IOHIDDeviceGetService(hid), kIOServicePlane)) hidpad_found((void *)1, kIOReturnSuccess, NULL, hid);
                    CFRelease(hid);
                });
                return;
            }
            if (g_hidpad_triton(hid)) return;
        }
    }
    uint64_t entry = hidpad_entry(hid);
    if (hidpad_known(g_hidpads, hid, entry) || hidpad_known(g_hidpads_waiting, hid, entry) || hidpad_known(g_hidpads_gc, hid, entry) || hidpad_known(g_hidpads_steam_idle, hid, entry)) return;
    hid_pad *d = calloc(1, sizeof *d); if (!d) { LOG("[RED] HID gamepad: cannot allocate device state"); return; }
    NSString *name = (__bridge NSString *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDProductKey));
    snprintf(d->name, sizeof d->name, "%s", name.UTF8String ?: "HID gamepad");
    d->vid = [(__bridge NSNumber *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDVendorIDKey)) intValue];
    d->pid = [(__bridge NSNumber *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDProductIDKey)) intValue];
    if (pad_steam_is(d->vid, d->pid)) {   // its vendor interface: hidpad_start matches only that one
        if (!g_steam_pad) { free(d); return; }
        d->hid = (IOHIDDeviceRef)CFRetain(hid); hidpad_steam_found(d); return;
    }
    if (pad_ds3_is(d->vid, d->pid)) {   // before hidpad_gc_native, which trusts every Sony pad to GameController
        if (!g_ds3_pad) { free(d); return; }
        d->hid = (IOHIDDeviceRef)CFRetain(hid); hidpad_ds3_found(d); return;
    }
    NSArray *els = CFBridgingRelease(IOHIDDeviceCopyMatchingElements(hid, NULL, kIOHIDOptionsTypeNone));
    uint8_t has[PH_AXES] = {0};
    int has_other_col = 0;
    for (id o in els) {
        IOHIDElementRef e = (__bridge IOHIDElementRef)o;
        int col = hidpad_collection_flags(e);
        if (hidpad_skip_collection(col)) { has_other_col = 1; continue; }
        uint32_t page = IOHIDElementGetUsagePage(e);
        if (!IOHIDElementIsRelative(e)) {
            int a = pad_hid_axis_of(page, IOHIDElementGetUsage(e)); if (a >= 0) has[a] = 1;
        }
        d->nin |= pad_hid_nin_bit(IOHIDElementGetType(e) == kIOHIDElementTypeOutput, IOHIDElementGetReportID(e), page);
    }
    enum pad_hid_layout layout = pad_hid_layout_for(d->nin, d->vid, d->pid, has);
    pad_hid_init(&d->st, getenv("DM_HID_MAP"), layout);
    for (int a = 0; a < PH_AXES; a++) if (has[a]) d->st.has[pad_hid_axis_for(layout, a)] = 1;
    d->hid = (IOHIDDeviceRef)CFRetain(hid);
    // A virtual HID gamepad (e.g. Steam Remote Play) or a third-party physical Switch Pro Controller (057e:2009, issue #4203)
    // can have an extendedGamepad that connects but delivers no input. Observe non-composite virtual pads and physical Pro
    // Controllers while GameController owns them so silent profiles fall back to HID automatically without prompting Input
    // Monitoring for devices that also declare keyboard or mouse collections.
    NSNumber *virt = (__bridge NSNumber *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDVirtualHIDevice));
    d->virtual_auto = (virt.boolValue && !has_other_col) || (!virt.boolValue && hidpad_is_pro(d));
    d->gc_hint = [GCController supportsHIDDevice:hid];   // once per device: the call is not cheap
    if (!d->gc_hint) { hidpad_use(d); return; }
    if ((!virt.intValue && hidpad_gc_native(d->vid)) || hidpad_gc_listed(d->name)) { hidpad_keep_gc(d); hidpad_models_changed(); return; }   // front_mac.m reads it through its GCController
    d->next = g_hidpads_waiting; g_hidpads_waiting = d;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(HIDPAD_GC_WAIT * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        hid_pad *w = hidpad_unlink(&g_hidpads_waiting, hid); if (!w) return;   // removed meanwhile
        if (hidpad_gc_listed(w->name)) { hidpad_keep_gc(w); hidpad_models_changed(); return; }
        if (!hidpad_open(w)) { hidpad_drop(w); return; }
        LOG("controller '%s' (HID, %04x:%04x): GameController says it lists it but has not after %g s, so it is read as HID", w->name, w->vid, w->pid, HIDPAD_GC_WAIT);
        hidpad_use(w);
    });
}
static void hidpad_removed(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef hid) {
    (void)ctx; (void)result; (void)sender;
    hid_pad *d = hidpad_unlink(&g_hidpads, hid); int counted = d && (d->twin || d->virtual_hid);
    if (d) hidpad_detach(d); else d = hidpad_unlink(&g_hidpads_waiting, hid);
    if (!d) d = hidpad_unlink(&g_hidpads_steam_idle, hid);
    if (!d && (d = hidpad_unlink(&g_hidpads_gc, hid))) counted = 1;
    if (d) { hidpad_drop(d); hidpad_rumble_sync(); }
    if (counted) hidpad_models_changed();   // one pad fewer of its model
}
// A GCController connected (front_mac.m, before its pads_changed): a HID pad of its name that GameController had only promised is read through it from now on.
// ponytail: matched by name, so two pads of one model that both fell back to HID are both given back when GameController lists one; a per-device link would need an API
// GameController does not give. Twins stay: hidpad_twins_eval decides for them
static void hidpad_gc_connected(GCController *c) {
    if (!c.extendedGamepad) return;   // front_mac.m cannot read this controller yet
    for (hid_pad **link = &g_hidpads; *link;) {
        hid_pad *d = *link;
        if (d->virtual_hid && d->silent_profile && [GCController.controllers containsObject:(__bridge id)d->silent_profile]) { link = &d->next; continue; }
        if (!d->gc_hint || d->twin || !hidpad_gc_matches(c, d)) { link = &d->next; continue; }
        *link = d->next; LOG("controller '%s' (HID) is now a GameController controller: read through it", d->name); hidpad_detach(d); hidpad_keep_gc(d);
    }
    for (hid_pad *d = g_hidpads_gc; d; d = d->next)
        if (d->virtual_auto && hidpad_gc_matches(c, d)) hidpad_observe_virtual(d);
}

// Identical pads (twins), from front_mac.m's pads_changed: hidpad_twins_eval, then hidpad_twins_release before GameController's controllers take their slots (leaving out
// those hidpad_gc_unread names), then hidpad_twins_take. gone: the controller just removed, not counted
static int hidpad_same_model(const hid_pad *a, const hid_pad *b) { return a->vid == b->vid && a->pid == b->pid; }
static int hidpad_gc_is_model(GCController *c, const hid_pad *d) {
    if (!c.extendedGamepad) return 0;
    if (hidpad_is_pro(d)) return [c.productCategory isEqualToString:@"Switch Pro Controller"];
    return !hidpad_gc_native(d->vid) && c.vendorName && !strcmp(c.vendorName.UTF8String, d->name);
}
static int hidpad_gc_count(const hid_pad *d, GCController *gone) { int n = 0; for (GCController *c in GCController.controllers) if (c != gone && hidpad_gc_is_model(c, d)) n++; return n; }
// IOKit's pads of its model, the entries with a pad behind them (hidpad_live); read: how many of them are twins already; all: every entry of the model
static int hidpad_model_count(const hid_pad *d, uint64_t now, int *read, int *all) {
    int n = 0; *read = 0; if (all) *all = 0;
    for (int pass = 0; pass < 2; pass++) for (hid_pad *o = pass ? g_hidpads : g_hidpads_gc; o; o = o->next) if ((!pass || o->twin || o->virtual_hid) && hidpad_same_model(o, d)) {
        if (all) (*all)++;
        if (hidpad_live(o, now)) { n++; if (pass && o->twin) (*read)++; }
    }
    return n;
}
static const char *hidpad_transport(const hid_pad *d) { NSString *t = (__bridge NSString *)IOHIDDeviceGetProperty(d->hid, CFSTR(kIOHIDTransportKey)); return t.UTF8String ?: "no transport"; }
// One line when an entry of a model with others starts or stops counting, naming the entry, so a report shows which entries a pad has
static void hidpad_show(hid_pad *d, int live, int all, uint64_t now) {
    if (all < 2 || d->shown == 1 + live || (live && !d->shown)) { if (live) d->shown = 2; return; }
    d->shown = 1 + live;
    char why[64];
    if (live) snprintf(why, sizeof why, "sends reports: counted");
    else if (!d->heard) snprintf(why, sizeof why, "has sent no input report: not counted");
    else snprintf(why, sizeof why, "no report 0x30 for %.1f s: not counted", (double)(now - d->heard) / 1e9);
    LOG("[hid] '%s' (%04x:%04x) at USB location 0x%lx, %s, registry entry 0x%llx: %s as a pad of its model", d->name, d->vid, d->pid, hidpad_location(d), hidpad_transport(d),
        (unsigned long long)hidpad_entry(d->hid), why);
}
static void hidpad_twins_wait(void) {   // a pad connected a moment ago may simply not be listed yet
    if (g_twins_waiting) return;
    g_twins_waiting = 1;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(HIDPAD_TWIN_WAIT * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ g_twins_waiting = 0; g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0; });
}
static void hidpad_twins_eval(GCController *gone) {
    int wait = 0; uint64_t now = now_ns();
    for (int pass = 0; pass < 2; pass++) for (hid_pad *d = pass ? g_hidpads : g_hidpads_gc; d; d = d->next) {
        if (pass && !d->twin) continue;
        if (g_twins_off || !hidpad_twin_able(d)) { d->twin_want = 0; continue; }
        int read, all, n = hidpad_model_count(d, now, &read, &all), live = hidpad_live(d, now);
        hidpad_show(d, live, all, now);
        int want = !live ? 0 : pad_dupes_want(n, hidpad_gc_count(d, gone), read > 0, g_twins_due);
        if (want < 0) { want = 0; wait = 1; }
        d->twin_want = want;
    }
    if (wait) hidpad_twins_wait();
}
// Whether front_mac.m leaves a GameController controller unread, the pads of its model (or its silent virtual peer) being read here
static int hidpad_virtual_gc(GCController *c) {
    for (int pass = 0; c && pass < 2; pass++) for (hid_pad *d = pass ? g_hidpads_gc : g_hidpads; d; d = d->next)
        if (d->virtual_hid && d->silent_profile == (__bridge CFTypeRef)c) return 1;
    return 0;
}
static int hidpad_gc_unread(GCController *c) {
    if (hidpad_virtual_gc(c)) return 1;
    for (int pass = 0; pass < 2; pass++) for (hid_pad *d = pass ? g_hidpads : g_hidpads_gc; d; d = d->next)
        if (d->twin_want && (!pass || d->twin) && hidpad_gc_is_model(c, d)) return 1;
    return 0;
}
// The twins of a model GameController lists them all of again go back to it
static void hidpad_twins_release(void) {
    for (hid_pad **link = &g_hidpads; *link;) {
        hid_pad *d = *link; if (!d->twin || d->twin_want) { link = &d->next; continue; }
        *link = d->next; LOG("[hid] '%s': GameController lists every pad of this model again: read through it", d->name);
        hidpad_detach(d); hidpad_keep_gc(d);
    }
}
// A Pro Controller's stick calibration, from SPI flash (pad_pro.h): asked when it becomes a twin, and again a second later while it has not answered, tries times in all
static void hidpad_pro_cal_ask(hid_pad *d, int tries) {
    uint8_t out[16]; size_t n = pad_pro_spi_read(out, d->pro_counter++, PAD_PRO_SPI_FACTORY, PAD_PRO_SPI_FACTORY_LEN);
    IOReturn e = IOHIDDeviceSetReport(d->hid, kIOHIDReportTypeOutput, out[0], out, (CFIndex)n);
    n = pad_pro_spi_read(out, d->pro_counter++, PAD_PRO_SPI_USER, PAD_PRO_SPI_USER_LEN);
    if (e == kIOReturnSuccess) e = IOHIDDeviceSetReport(d->hid, kIOHIDReportTypeOutput, out[0], out, (CFIndex)n);
    if (e != kIOReturnSuccess) { LOG("[hid] Pro Controller '%s': cannot ask its stick calibration (IOReturn 0x%x): its sticks measure themselves", d->name, e); return; }
    IOHIDDeviceRef hid = d->hid;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        hid_pad *h = g_hidpads; while (h && h->hid != hid) h = h->next;
        if (!h || !hidpad_pro_active(h) || h->pro.cal[0] || h->pro.cal[1]) return;   // gone, given back, or answered
        if (tries > 1) hidpad_pro_cal_ask(h, tries - 1);
        else LOG("[hid] Pro Controller '%s': no stick calibration answer: its sticks measure themselves", h->name);
    });
}
// The pads of a model GameController lists fewer of are read here, by USB location, so the same ports give the same players at the next start
static void hidpad_twins_take(GCController *gone) {
    for (;;) {
        hid_pad **at = NULL; long loc = 0;
        for (hid_pad **link = &g_hidpads_gc; *link; link = &(*link)->next) if ((*link)->twin_want) {
            long l = hidpad_location(*link);
            if (!at || l < loc) { at = link; loc = l; }
        }
        if (!at) return;
        hid_pad *d = *at; *at = d->next;
        if (!hidpad_open(d)) { hidpad_drop(d); continue; }
        int read, n = hidpad_model_count(d, now_ns(), &read, NULL);
        int pro = hidpad_is_pro(d);
        LOG("[hid] '%s' (%04x:%04x) at USB location 0x%lx, %s, registry entry 0x%llx: GameController lists %d of %d pads of this model: read here, from its %s", d->name, d->vid, d->pid, loc,
            hidpad_transport(d), (unsigned long long)hidpad_entry(d->hid), hidpad_gc_count(d, gone), n + 1, pro ? "report 0x30" : "HID elements");
        d->observing = d->check_pending = 0; d->obs_buttons = 0;
        d->twin = 1; d->next = g_hidpads; g_hidpads = d;
        if (pro) {
            hidpad_pro_begin(d);
            continue;
        }
        uint8_t has[PH_AXES]; memcpy(has, d->st.has, sizeof has);   // the axes hidpad_found saw
        pad_hid_init(&d->st, getenv("DM_HID_MAP"), d->st.layout); memcpy(d->st.has, has, sizeof has);   // nothing held from an earlier turn
        IOHIDDeviceRegisterInputValueCallback(d->hid, hidpad_value, d);
        hidpad_attach(d);
    }
}
static void hidpad_start(void) {
    const char *e = getenv("DM_HID_PADS"); if (e && !atoi(e)) return;
    e = getenv("DM_HID_LOG"); g_hidpad_log = e && atoi(e);
    e = getenv("DM_PAD_IDENTICAL"); g_twins_off = e && !atoi(e);
    e = getenv("DM_MOTION"); const char *h = getenv("DM_MOTION_HID"); g_hidpad_motion = !(e && !atoi(e)) && !(h && !atoi(h));   // a twin's gyro is HID motion, as motion_pro_mac.h's
    e = getenv("DM_STEAM_PAD"); g_steam_pad = !(e && !atoi(e));
    e = getenv("DM_DS3"); g_ds3_pad = !(e && !atoi(e));
    g_hidpad_manager = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDManagerOptionIndependentDevices); if (!g_hidpad_manager) return;
    g_hidpad_out = dispatch_queue_create("dm.hidpad.out", DISPATCH_QUEUE_SERIAL);   // Nintendo's protocol's output reports, in order
    g_hidpad_rumble_timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());   // resumed while a pad rumbles (hidpad_rumble_sync)
    dispatch_source_set_timer(g_hidpad_rumble_timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)HIDPAD_RUMBLE_TICK_NS), HIDPAD_RUMBLE_TICK_NS, 1000000);
    dispatch_source_set_event_handler(g_hidpad_rumble_timer, ^{ hidpad_rumble_tick(); });
    // Exclude synthetic duplicates from broad gamepad/joystick discovery: AppleSyntheticGameController's plug-in can stall in IOServiceOpen before hidpad_found runs.
    IOHIDManagerSetDeviceMatchingMultiple(g_hidpad_manager, (__bridge CFArrayRef)@[
        @{@kIOHIDGCSyntheticDeviceKey: @NO, @kIOHIDDeviceUsagePageKey: @(kHIDPage_GenericDesktop), @kIOHIDDeviceUsageKey: @(kHIDUsage_GD_GamePad)},
        @{@kIOHIDGCSyntheticDeviceKey: @NO, @kIOHIDDeviceUsagePageKey: @(kHIDPage_GenericDesktop), @kIOHIDDeviceUsageKey: @(kHIDUsage_GD_Joystick)},
        @{@kIOHIDVendorIDKey: @0x057E, @kIOHIDProductIDKey: @0x2009},   // the Pro Controller, whatever usage it declares, so that identical ones are counted
        @{@kIOHIDVendorIDKey: @PAD_DS3_VID, @kIOHIDProductIDKey: @PAD_DS3_PID},   // the DualShock 3, whatever usage it declares
        // a Steam Controller's vendor interface: over USB not its keyboard and mouse interfaces, which would need Input Monitoring; over Bluetooth LE they are one
        // device, which does (hidpad_open)
        @{@kIOHIDVendorIDKey: @PAD_STEAM_VID, @kIOHIDProductIDKey: @PAD_STEAM_PID_WIRED, @kIOHIDDeviceUsagePageKey: @PAD_STEAM_PAGE},
        @{@kIOHIDVendorIDKey: @PAD_STEAM_VID, @kIOHIDProductIDKey: @PAD_STEAM_PID_RECEIVER, @kIOHIDDeviceUsagePageKey: @PAD_STEAM_PAGE},
        @{@kIOHIDVendorIDKey: @PAD_STEAM_VID, @kIOHIDProductIDKey: @PAD_STEAM_PID_BLE, @kIOHIDDeviceUsagePageKey: @PAD_STEAM_PAGE}]);
    IOHIDManagerRegisterDeviceMatchingCallback(g_hidpad_manager, hidpad_found, NULL);
    IOHIDManagerRegisterDeviceRemovalCallback(g_hidpad_manager, hidpad_removed, NULL);
    IOHIDManagerScheduleWithRunLoop(g_hidpad_manager, CFRunLoopGetMain(), kCFRunLoopCommonModes);   // independent devices: hidpad_open opens and schedules each device on its own
}
