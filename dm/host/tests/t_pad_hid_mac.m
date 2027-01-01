// Identical pads (pad_hid_mac.h) with fake IOKit entries and fake GameController controllers: only an entry that sends reports counts as a pad of its model, so one
// Pro Controller with a second, silent entry stays with GameController (GitHub issue #2237), while two that both stream are read as twins (GitHub issue #1218). A pad with
// Nintendo's report descriptor that GameController does not list (a PowerA NANO, PR #989) is asked for its device info, gets the handshake once it answers, is read from its
// report 0x30, and falls back to its report 0x3F when it does not answer or leaves full mode. Virtual devices must actually appear as usable GameController controllers,
// regardless of their vendor, or be read as HID after the wait (Steam Link, issue #2465). A physical Switch Pro Controller whose GameController profile stays silent
// (third-party Switch Pro-compatible pads on macOS 27.3, issue #4203) switches to report 0x30 on its first raw gameplay button press.
#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>
#import <GameController/GameController.h>
#import <GameController/GCSyntheticDeviceKeys.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "../dm_input.h"
#include "../pad_steam.h"

@interface TestDev : NSObject
@property int vid, pid; @property long loc; @property uint64_t entry; @property NSString *transport;
@property uint8_t *buffer; @property IOHIDReportCallback callback; @property void *context;
@property NSNumber *virtualDevice; @property BOOL synthetic;
@property IOHIDValueCallback valueCallback; @property void *valueContext;
@property NSString *name; @property NSArray *elements;
@property IOReturn refuse, refuseGetReport; @property int opened, scheduled;   // refuse: IOHIDDeviceOpen return (0: opens); opened/scheduled: balanced open/close and schedule/unschedule counts
@property int slot;   // >= 0 overrides global `player` in hidpad_player (0 = use global `player`, slot 1..8 -> player 0..7)
@end
@implementation TestDev
@end
@interface TestElem : NSObject
@property uint32_t page, usage, report, reportSize; @property int output;
@property CFIndex min, max; @property BOOL relative; @property TestElem *parent;
@end
@implementation TestElem
@end
static TestElem *elem(int output, uint32_t report, uint32_t page, uint32_t usage) {
    TestElem *e = [TestElem new]; e.output = output; e.report = report; e.page = page; e.usage = usage; e.max = 1; return e;
}
@interface TestValue : NSObject
@property TestElem *element; @property CFIndex value;
@end
@implementation TestValue
@end
@interface TestGC : NSObject
@property NSString *productCategory, *vendorName; @property id extendedGamepad;
@end
@implementation TestGC
static NSMutableArray *g_gc; static BOOL g_supports = YES;
+ (NSArray *)controllers { return g_gc; }
+ (BOOL)supportsHIDDevice:(IOHIDDeviceRef)d { (void)d; return g_supports; }
@end

static CFTypeRef test_property(IOHIDDeviceRef device, CFStringRef key) {
    TestDev *d = (__bridge id)device;
    if (CFEqual(key, CFSTR(kIOHIDVirtualHIDevice))) return (__bridge CFTypeRef)d.virtualDevice;
    if (CFEqual(key, CFSTR(kIOHIDGCSyntheticDeviceKey))) return d.synthetic ? kCFBooleanTrue : NULL;
    if (CFEqual(key, CFSTR(kIOHIDProductKey))) return (__bridge CFTypeRef)(d.name ?: @"Pro Controller");
    if (CFEqual(key, CFSTR(kIOHIDVendorIDKey))) return (__bridge CFTypeRef)@(d.vid);
    if (CFEqual(key, CFSTR(kIOHIDProductIDKey))) return (__bridge CFTypeRef)@(d.pid);
    if (CFEqual(key, CFSTR(kIOHIDLocationIDKey))) return (__bridge CFTypeRef)@(d.loc);
    if (CFEqual(key, CFSTR(kIOHIDTransportKey))) return (__bridge CFTypeRef)d.transport;
    return NULL;
}
static void test_report_cb(IOHIDDeviceRef device, uint8_t *buffer, CFIndex len, IOHIDReportCallback callback, void *ctx) {
    TestDev *d = (__bridge id)device; assert(len >= 49);
    d.buffer = buffer; d.callback = callback; d.context = ctx;
}
static void test_value_cb(IOHIDDeviceRef device, IOHIDValueCallback callback, void *ctx) { TestDev *d = (__bridge id)device; d.valueCallback = callback; d.valueContext = ctx; }
static IOHIDElementRef test_val_element(IOHIDValueRef v) { return (__bridge IOHIDElementRef)((__bridge TestValue *)v).element; }
static CFIndex test_val_int(IOHIDValueRef v) { return ((__bridge TestValue *)v).value; }
static CFIndex test_el_min(IOHIDElementRef e) { return ((__bridge TestElem *)e).min; }
static CFIndex test_el_max(IOHIDElementRef e) { return ((__bridge TestElem *)e).max; }
static CFArrayRef test_elements(IOHIDDeviceRef device, CFDictionaryRef match, IOOptionBits o) { (void)match; (void)o; return CFBridgingRetain(((__bridge TestDev *)device).elements ?: @[]); }
static uint32_t test_el_page(IOHIDElementRef e) { return ((__bridge TestElem *)e).page; }
static uint32_t test_el_usage(IOHIDElementRef e) { return ((__bridge TestElem *)e).usage; }
static uint32_t test_el_report(IOHIDElementRef e) { return ((__bridge TestElem *)e).report; }
static uint32_t test_el_report_size(IOHIDElementRef e) { return ((__bridge TestElem *)e).reportSize; }
static Boolean test_el_relative(IOHIDElementRef e) { return ((__bridge TestElem *)e).relative ? true : false; }
static IOHIDElementRef test_el_parent(IOHIDElementRef e) { return (__bridge IOHIDElementRef)((__bridge TestElem *)e).parent; }
static IOHIDElementType test_el_type(IOHIDElementRef e) { return ((__bridge TestElem *)e).output ? kIOHIDElementTypeOutput : kIOHIDElementTypeInput_Button; }
static io_service_t test_service(IOHIDDeviceRef device) { return (io_service_t)((__bridge TestDev *)device).entry; }
static kern_return_t test_entry_id(io_registry_entry_t e, uint64_t *id) { *id = e; return KERN_SUCCESS; }
static uint8_t outs[128][3], out_bytes[128][64]; static CFIndex out_len[128]; static IOHIDDeviceRef out_dev[128]; static int nouts;   // each output report: id/sub/arg0, full bytes, length, device
static int set_report_delay_us;
static uint8_t feats[64][PAD_STEAM_LEN]; static int nfeats;   // each feature report (a Steam Controller's commands)
static CFIndex feat_gets[64]; static int ngets;               // each feature report ID read via IOHIDDeviceGetReport
static IOReturn test_get_report(IOHIDDeviceRef device, IOHIDReportType t, CFIndex rid, uint8_t *r, CFIndex *n) {
    TestDev *d = (__bridge TestDev *)device;
    assert(d.opened == 1 && t == kIOHIDReportTypeFeature && r && n && *n > 0 && ngets < 64);
    feat_gets[ngets++] = rid;
    if (d.refuseGetReport) return d.refuseGetReport;
    memset(r, 0, (size_t)*n); r[0] = (uint8_t)rid;
    return kIOReturnSuccess;
}
static IOReturn test_set_report(IOHIDDeviceRef device, IOHIDReportType t, CFIndex rid, const uint8_t *r, CFIndex n) {
    TestDev *d = (__bridge TestDev *)device;
    if (set_report_delay_us) usleep((useconds_t)set_report_delay_us);
    assert(d.opened == 1);   // must never race with IOHIDDeviceClose
    if (t == kIOHIDReportTypeFeature && rid == PAD_STEAM_BLE_REPORT) {   // over Bluetooth: a command in one segment (all of ours fit), kept as its bytes
        assert(n == PAD_STEAM_BLE_LEN && r[0] == PAD_STEAM_BLE_REPORT && r[1] == (PAD_STEAM_BLE_DATA | PAD_STEAM_BLE_LAST) && nfeats < 64);
        memset(feats[nfeats], 0, PAD_STEAM_LEN); memcpy(feats[nfeats++], r + 2, PAD_STEAM_BLE_SEG); return kIOReturnSuccess;
    }
    if (t == kIOHIDReportTypeFeature) { assert(rid == 0 && n == PAD_STEAM_LEN && nfeats < 64); memcpy(feats[nfeats++], r, PAD_STEAM_LEN); return kIOReturnSuccess; }
    assert(t == kIOHIDReportTypeOutput && rid == r[0] && n >= 12 && n <= 64 && nouts < 128);
    outs[nouts][0] = r[0]; outs[nouts][1] = r[10]; outs[nouts][2] = r[11];
    out_len[nouts] = n; out_dev[nouts] = device;
    memset(out_bytes[nouts], 0, 64); memcpy(out_bytes[nouts], r, (size_t)n);
    nouts++; return kIOReturnSuccess;
}
static int opens;   // every IOHIDDeviceOpen call, refused or not
static IOHIDAccessType g_test_access = kIOHIDAccessTypeDenied;
static IOReturn test_open(IOHIDDeviceRef device, IOOptionBits o) {
    TestDev *d = (__bridge id)device; assert(o == kIOHIDOptionsTypeNone); opens++;   // nonexclusive
    if (d.refuse) return d.refuse;
    assert(!d.opened && !d.scheduled); d.opened++; return kIOReturnSuccess;
}
static IOReturn test_close(IOHIDDeviceRef device, IOOptionBits o) {
    TestDev *d = (__bridge id)device; assert(o == kIOHIDOptionsTypeNone && d.opened == 1 && d.scheduled == 0);
    d.opened--; return kIOReturnSuccess;
}
static void test_schedule(IOHIDDeviceRef device, CFRunLoopRef rl, CFStringRef mode) {
    TestDev *d = (__bridge id)device; assert(rl == CFRunLoopGetMain() && CFEqual(mode, kCFRunLoopCommonModes));
    assert(d.opened == 1 && d.scheduled == 0); d.scheduled++;
}
static void test_unschedule(IOHIDDeviceRef device, CFRunLoopRef rl, CFStringRef mode) {
    TestDev *d = (__bridge id)device; assert(rl == CFRunLoopGetMain() && CFEqual(mode, kCFRunLoopCommonModes));
    assert(d.opened == 1 && d.scheduled == 1); d.scheduled--;
}
static IOHIDAccessType test_access(IOHIDRequestType t) { assert(t == kIOHIDRequestTypeListenEvent); return g_test_access; }

static uint64_t tick = 1000000000;
uint64_t now_ns(void) { return tick; }
// The device and clock are synthetic; drive its one-shot timers by deadline too.
// Real dispatch timers can run late under CI load, so seven handshake steps did
// not reliably finish in the test's 100 ms wall-clock window.
static dispatch_time_t timer_now = 1, timer_due[128];
static __strong dispatch_block_t timer_block[128]; static int ntimers;
static dispatch_time_t test_dispatch_time(dispatch_time_t when, int64_t delta) {
    assert(when == DISPATCH_TIME_NOW && delta >= 0); return timer_now + (uint64_t)delta;
}
static void test_dispatch_after(dispatch_time_t when, dispatch_queue_t queue, dispatch_block_t block) {
    assert(queue == dispatch_get_main_queue() && ntimers < 128);
    timer_due[ntimers] = when; timer_block[ntimers++] = [block copy];
}
static void advance_timers(uint64_t ns) {
    dispatch_time_t end = timer_now + ns;
    for (;;) {
        int first = -1;
        for (int i = 0; i < ntimers; i++) if (timer_due[i] <= end && (first < 0 || timer_due[i] < timer_due[first])) first = i;
        if (first < 0) break;
        tick += timer_due[first] - timer_now; timer_now = timer_due[first];
        dispatch_block_t block = timer_block[first];
        for (int i = first; i + 1 < ntimers; i++) { timer_due[i] = timer_due[i + 1]; timer_block[i] = timer_block[i + 1]; }
        timer_block[--ntimers] = nil;
        block();
    }
    tick += end - timer_now; timer_now = end;
}
#define LOG(...) (printf(__VA_ARGS__), putchar('\n'))
#define IOHIDDeviceGetProperty test_property
#define IOHIDDeviceRegisterInputReportCallback test_report_cb
#define IOHIDDeviceRegisterInputValueCallback test_value_cb
#define IOHIDValueGetElement test_val_element
#define IOHIDValueGetIntegerValue test_val_int
#define IOHIDElementGetLogicalMin test_el_min
#define IOHIDElementGetLogicalMax test_el_max
#define IOHIDDeviceCopyMatchingElements test_elements
#define IOHIDDeviceGetService test_service
#define IORegistryEntryGetRegistryEntryID test_entry_id
#define IOHIDDeviceSetReport test_set_report
#define IOHIDDeviceGetReport test_get_report
#define IOHIDDeviceOpen test_open
#define IOHIDDeviceClose test_close
#define IOHIDDeviceScheduleWithRunLoop test_schedule
#define IOHIDDeviceUnscheduleFromRunLoop test_unschedule
#define IOHIDCheckAccess test_access
#define IOHIDElementGetUsagePage test_el_page
#define IOHIDElementGetUsage test_el_usage
#define IOHIDElementGetReportID test_el_report
#define IOHIDElementGetReportSize test_el_report_size
#define IOHIDElementIsRelative test_el_relative
#define IOHIDElementGetParent test_el_parent
#define IOHIDElementGetType test_el_type
#define GCController TestGC
#define dispatch_time test_dispatch_time
#define dispatch_after test_dispatch_after
#define HIDPAD_NIN_STEP_NS 2000000ull
#define HIDPAD_NIN_WAIT_NS 200000000ull
static int steam_running;   // Steam holds every Steam Controller (pad_hid_mac.h hidpad_steam_held, from the I/O Registry)
static int test_steam_held(IOHIDDeviceRef d) { (void)d; return steam_running; }
#define HIDPAD_STEAM_HELD test_steam_held
#include "../pad_hid_mac.h"
#undef dispatch_time
#undef dispatch_after

static int attached, changes, can_compare = 1;
static int hidpad_can_compare(TestGC *c) { return c && can_compare; }
static void hidpad_attach(hid_pad *d) { (void)d; attached++; }
static void hidpad_detach(hid_pad *d) { assert(!hidpad_read_by(d->hid)); attached--; }
static int reads;
static uint64_t buttons;
static int32_t sticks[4];
static void hidpad_read(hid_pad *d) {
    reads++;
    if (!hidpad_full(d)) { buttons = pad_hid_buttons(&d->st); return; }
    buttons = d->pro_m; memcpy(sticks, d->pro_s, sizeof sticks);   // hidpad_full: from its reports
}
static int motion_samples;
static float motion_acc[3], motion_rot[3];
static uint64_t motion_ns;
static void hidpad_motion(hid_pad *d, const float acc[3], const float rot[3], uint64_t ns) {
    (void)d; assert(ns > motion_ns); motion_ns = ns; motion_samples++;
    memcpy(motion_acc, acc, sizeof motion_acc); memcpy(motion_rot, rot, sizeof motion_rot);
}
static int player = -1;
static int hidpad_player(const hid_pad *d) { int s = ((__bridge TestDev *)d->hid).slot; return s > 0 ? s - 1 : player; }
static void hidpad_models_changed(void) { changes++; hidpad_twins_eval(nil); hidpad_twins_release(); hidpad_twins_take(nil); }   // front_mac.m's pads_changed, without its slots

static IOHIDDeviceRef ref(TestDev *d) { return (__bridge IOHIDDeviceRef)d; }
static TestDev *pro(long loc, uint64_t entry, NSString *transport) { TestDev *d = [TestDev new]; d.vid = 0x057e; d.pid = 0x2009; d.loc = loc; d.entry = entry; d.transport = transport; return d; }
static void drain(void) { CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.01, false); }   // the dispatch_async'd recounts
static void report(TestDev *d) {
    assert(d.callback && d.buffer); memset(d.buffer, 0, 49); d.buffer[0] = 0x30;
    d.callback(d.context, kIOReturnSuccess, ref(d), kIOHIDReportTypeInput, 0x30, d.buffer, 49);
    tick += 15000000; drain();
}
static void push_report(TestDev *d, const uint8_t *r, size_t n) {
    assert(d.callback && d.buffer); memcpy(d.buffer, r, n);
    d.callback(d.context, kIOReturnSuccess, ref(d), kIOHIDReportTypeInput, r[0], d.buffer, (CFIndex)n);
    tick += 15000000; drain();
}
static void wait_ms(int ms) { advance_timers((uint64_t)ms * NSEC_PER_MSEC); drain(); }
static void put16(uint8_t *p, int v) { p[0] = (uint8_t)v; p[1] = (uint8_t)((uint16_t)v >> 8); }
static int twins(void) { int n = 0; for (hid_pad *d = g_hidpads; d; d = d->next) n += d->twin; return n; }
static hid_pad *find(TestDev *t) { for (int pass = 0; pass < 2; pass++) for (hid_pad *d = pass ? g_hidpads : g_hidpads_gc; d; d = d->next) if (d->hid == ref(t)) return d; return NULL; }

static TestDev *virtual_pad(NSString *name, int vid, uint64_t entry) {
    TestDev *d = [TestDev new]; d.name = name; d.vid = vid; d.pid = 0x028e; d.virtualDevice = @YES; d.entry = entry;
    d.elements = @[elem(0, 1, kHIDPage_Button, 1)]; return d;
}
static TestGC *controller(NSString *name, int usable) {
    TestGC *c = [TestGC new]; c.vendorName = name; c.extendedGamepad = usable ? @1 : nil; [g_gc addObject:c]; return c;
}
static void push_value(TestDev *d, TestElem *element, CFIndex value) {
    assert(d.valueCallback);
    TestValue *v = [TestValue new]; v.element = element; v.value = value;
    int before = reads; d.valueCallback(d.valueContext, kIOReturnSuccess, ref(d), (__bridge IOHIDValueRef)v);
    assert(reads == before + 1);
}
static void button(TestDev *d, int down) {
    push_value(d, d.elements[0], down);
    assert(buttons == (down ? DM_BTN_B : 0));
}
static void gc_fallback(void) {
    // No GameController delivery: all virtual vendors use the existing wait, even the trusted physical-controller vendors. No Steam name or product gate.
    NSArray *virtuals = @[virtual_pad(@"GamePad-1", 0x045e, 100), virtual_pad(@"Virtual Sony", 0x054c, 101),
        virtual_pad(@"Virtual Nintendo", 0x057e, 102), virtual_pad(@"Other virtual pad", 0x1234, 103)];
    for (TestDev *d in virtuals) hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
    // Missing and false virtual flags both retain physical-controller trust, including a HID name that differs from GameController's.
    NSArray *physical = @[pro(0x41, 104, @"Bluetooth"), virtual_pad(@"Wireless Controller", 0x054c, 105), virtual_pad(@"Xbox pad", 0x045e, 106)];
    for (TestDev *d in physical) {
        d.virtualDevice = d.vid == 0x054c ? @NO : nil;
        hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
        assert(find(d) && !d.valueCallback);
        // Only twin-able devices (Switch Pro) are opened for report listening; physical Xbox/Sony pads are never opened.
        if (d.vid == 0x057e) assert(d.opened == 1 && d.scheduled == 1);
        else assert(d.opened == 0 && d.scheduled == 0);
    }
    // Apple's synthetic devices stay excluded; a device removed during the wait must never acquire a reader or be opened.
    TestDev *synthetic = virtual_pad(@"Synthetic pad", 0x045e, 107); synthetic.synthetic = YES;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(synthetic)); assert(!find(synthetic) && !synthetic.opened && !synthetic.scheduled);
    TestDev *removed = virtual_pad(@"Removed pad", 0x045e, 108);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(removed)); hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(removed));
    assert(attached == 0 && !removed.opened && !removed.scheduled);
    wait_ms(2200);
    assert(attached == 4 && !g_hidpads_waiting && !removed.valueCallback && !synthetic.valueCallback);
    for (TestDev *d in virtuals) {
        assert(find(d) && !find(d)->twin && d.opened == 1 && d.scheduled == 1); button(d, 1); button(d, 0);
        hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d)); assert(!d.valueCallback && !d.opened && !d.scheduled);
    }
    for (TestDev *d in physical) { assert(!d.valueCallback); hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d)); assert(!d.opened && !d.scheduled); }
    assert(attached == 0 && !g_hidpads && !g_hidpads_gc);

    // An already usable controller and one published during the wait stay with GameController (observing until GC delivers an event). An unusable matching controller or an unrelated usable one cannot vouch.
    TestDev *listed = virtual_pad(@"Listed pad", 0x045e, 109), *before = virtual_pad(@"Before timeout", 0x045e, 110);
    TestDev *unusable = virtual_pad(@"Unusable pad", 0x045e, 111), *after = virtual_pad(@"After timeout", 0x045e, 112);
    TestGC *listed_gc = controller(@"Listed pad", 1); TestGC *no_profile = controller(@"Unusable pad", 0);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(listed)); assert(find(listed) && find(listed)->observing && !g_hidpads_waiting);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(before));
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(unusable)); hidpad_found(NULL, kIOReturnSuccess, NULL, ref(after));
    TestGC *early = controller(@"Before timeout", 1); hidpad_gc_connected(early);
    wait_ms(2200);
    assert(attached == 2 && !g_hidpads_waiting && find(listed)->observing && find(before)->observing && !hidpad_read_by(ref(listed)) && !hidpad_read_by(ref(before)));
    // Once a working GameController delivers an event, HID observation stops and closes the device.
    hidpad_gc_event(listed_gc); assert(!find(listed)->observing && !listed.valueCallback && !listed.opened && !listed.scheduled);
    hidpad_gc_event(early); assert(!find(before)->observing && !before.valueCallback && !before.opened && !before.scheduled);
    button(unusable, 1); button(after, 1);
    // A late notification without the profile front_mac.m reads must not remove the working HID reader.
    hidpad_gc_connected(no_profile); assert(attached == 2 && unusable.valueCallback && !find(unusable)->observing); button(unusable, 0);
    no_profile.extendedGamepad = @1; hidpad_gc_connected(no_profile);
    assert(attached == 1 && !hidpad_read_by(ref(unusable)) && find(unusable) && find(unusable)->observing);
    TestGC *late = controller(@"After timeout", 1); hidpad_gc_connected(late);
    assert(attached == 0 && !hidpad_read_by(ref(after)) && find(after) && find(after)->observing);
    for (TestDev *d in @[listed, before, unusable, after]) { hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d)); assert(!d.opened && !d.scheduled); }
    for (TestGC *c in @[listed_gc, early, no_profile, late]) hidpad_gc_disconnected(c);
    [g_gc removeAllObjects];
    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle);
    puts("t_pad_hid_mac: virtual fallback and GameController handoff passed");
}

static TestDev *virtual_xbox(void) {
    TestDev *d = virtual_pad(@"Remote controller", 0x045e, 171);
    NSMutableArray *elements = [d.elements mutableCopy];
    for (int axis = 0x30; axis <= 0x35; axis++) [elements addObject:elem(0, 1, 1, axis)];
    d.elements = elements;
    return d;
}
static void observe_button(TestDev *d, int down) {
    TestValue *v = [TestValue new]; v.element = d.elements[0]; v.value = down;
    int before = reads;
    d.valueCallback(d.valueContext, kIOReturnSuccess, ref(d), (__bridge IOHIDValueRef)v);
    assert(reads == before);   // no HID input published while GC owns the device
}
static void virtual_auto_fallback(void) {
    enum { Silent, SilentQuickTap, GCFirst, GCInFlight, LostFocus, Unplugged, Ambiguous };
    for (int scenario = Silent; scenario <= Ambiguous; scenario++) {
        TestDev *d = virtual_xbox();
        TestGC *c = controller(d.name, 1);
        if (scenario == GCFirst) hidpad_gc_event(c);   // a working profile can predate HID discovery
        if (scenario == Ambiguous) controller(d.name, 1);
        hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
        if (scenario == GCFirst) {
            assert(!d.opened && !d.valueCallback && !find(d)->observing && !attached);
        } else {
            assert(d.opened == 1 && d.valueCallback && find(d)->observing && !attached);
            observe_button(d, 0); wait_ms(250); assert(!attached);
            observe_button(d, 1);
            if (scenario == SilentQuickTap) observe_button(d, 0);   // released before the 200 ms comparison completes
            if (scenario == GCInFlight) {
                hidpad_gc_event(c);
                assert(!find(d)->observing && !d.valueCallback && !d.opened && !d.scheduled);
            }
            if (scenario == LostFocus) can_compare = 0;
            if (scenario == Unplugged) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d));
            wait_ms(250);
        }
        int want_hid = scenario == Silent || scenario == SilentQuickTap;
        assert(attached == want_hid && hidpad_gc_unread(c) == want_hid);
        if (want_hid) {
            assert(find(d)->virtual_hid && !find(d)->observing);
            assert(pad_hid_buttons(&find(d)->st) == (scenario == Silent ? DM_BTN_B : 0));
            if (scenario == Silent) button(d, 0);   // the release goes to the new reader
            else { button(d, 1); button(d, 0); }    // subsequent input works after a quick-tap handoff
            TestGC *other = controller(d.name, 1);
            hidpad_gc_connected(other);
            assert(hidpad_gc_unread(c) && !hidpad_gc_unread(other) && attached == 1);
            hidpad_gc_disconnected(c); [g_gc removeObject:c];
            hidpad_gc_connected(other);   // a replacement profile gets a chance to deliver input
            assert(!hidpad_gc_unread(other) && !attached && find(d)->observing);
        }
        if (scenario != Unplugged) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d));
        assert(!attached && !d.valueCallback && !d.opened && !d.scheduled);
        for (TestGC *gc in [g_gc copy]) hidpad_gc_disconnected(gc);
        [g_gc removeAllObjects]; can_compare = 1;
    }

    // Any non-composite virtual HID gamepad (not only Xbox 360) gets automatic silent-profile fallback, and a twin-able
    // virtual pad keeps its report listener intact when a live GCController stops value observation.
    TestDev *other_virt = virtual_pad(@"Virtual Generic Pad", 0x1234, 172);
    TestGC *other_gc = controller(other_virt.name, 1);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(other_virt));
    assert(find(other_virt)->observing && other_virt.valueCallback && other_virt.callback && other_virt.opened == 1);
    observe_button(other_virt, 1); wait_ms(250);
    assert(attached == 1 && find(other_virt)->virtual_hid && hidpad_gc_unread(other_gc));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(other_virt));
    hidpad_gc_disconnected(other_gc); [g_gc removeAllObjects];

    TestDev *live_twin_virt = virtual_pad(@"Virtual Twin Pad", 0x1234, 173);
    TestGC *live_twin_gc = controller(live_twin_virt.name, 1);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(live_twin_virt));
    assert(find(live_twin_virt)->observing && live_twin_virt.valueCallback && live_twin_virt.callback && live_twin_virt.opened == 1);
    hidpad_gc_event(live_twin_gc);
    assert(!find(live_twin_virt)->observing && !live_twin_virt.valueCallback && live_twin_virt.callback && live_twin_virt.opened == 1);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(live_twin_virt));
    assert(!live_twin_virt.opened && !live_twin_virt.scheduled);
    hidpad_gc_disconnected(live_twin_gc); [g_gc removeAllObjects];

    // A composite virtual device that also declares a mouse/keyboard collection is not opened for observation while GC owns it,
    // avoiding Input Monitoring prompts, and a physical device with a virtual-looking name/transport is not observed either.
    TestDev *comp_virt = virtual_xbox(); comp_virt.entry = 174;
    TestElem *col_mouse = elem(0, 0, kHIDPage_GenericDesktop, kHIDUsage_GD_Mouse);
    TestElem *mbtn = elem(0, 2, kHIDPage_Button, 1); mbtn.parent = col_mouse;
    comp_virt.elements = [comp_virt.elements arrayByAddingObject:mbtn];
    TestGC *comp_gc = controller(comp_virt.name, 1);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(comp_virt));
    assert(find(comp_virt) && !find(comp_virt)->observing && !comp_virt.opened && !comp_virt.valueCallback && !attached);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(comp_virt));
    hidpad_gc_disconnected(comp_gc); [g_gc removeAllObjects];

    TestDev *phys = virtual_xbox(); phys.entry = 175; phys.name = @"GamePad-1"; phys.transport = @"Virtual"; phys.virtualDevice = @NO;
    TestGC *phys_gc = controller(phys.name, 1);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(phys));
    assert(find(phys) && !find(phys)->observing && !phys.opened && !phys.valueCallback && !attached);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(phys));
    hidpad_gc_disconnected(phys_gc); [g_gc removeAllObjects];

    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle && !attached);
    puts("t_pad_hid_mac: silent virtual GameController fallback passed");
}

static void silent_pro_controller(void) {
    int a0 = attached, out0 = nouts;
    // Mismatched HID product string vs GameController vendorName: Switch Pro matching uses productCategory.
    TestDev *p = pro(0x01100000, 401, @"USB"); p.name = @"IINE Pro Controller";
    TestGC *c = controller(@"Pro Controller", 1); c.productCategory = @"Switch Pro Controller";
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(p));
    hid_pad *hp = find(p);
    assert(hp && hp->observing && p.opened == 1 && p.scheduled == 1 && p.callback && !p.valueCallback);
    assert(attached == a0 && !hp->twin && !hp->virtual_hid && !hidpad_gc_unread(c));
    // Non-gameplay bits (USB charging-grip 0x80, Home 0x10, Capture 0x20) and stick motion alone must never trigger takeover.
    uint8_t r[49] = {0}; r[0] = 0x30; r[4] = 0x80;
    push_report(p, r, 49); wait_ms(250);
    assert(attached == a0 && hp->observing && !hp->check_pending && !hp->virtual_hid);
    r[4] = 0x80 | 0x10 | 0x20;
    push_report(p, r, 49); wait_ms(250);
    assert(attached == a0 && hp->observing && !hp->check_pending && !hp->virtual_hid);
    r[4] = 0x80; r[6] = 0xff; r[7] = 0x0f; r[8] = 0xff;   // deflected left stick only
    push_report(p, r, 49); wait_ms(250);
    assert(attached == a0 && hp->observing && !hp->check_pending && !hp->virtual_hid);
    // A gameplay button (A: byte 3 0x08) while GameController stays silent switches to report 0x30 without setting d->twin.
    r[3] = 0x08; push_report(p, r, 49);
    wait_ms(250);
    assert(attached == a0 + 1 && !hp->twin && hp->virtual_hid && hidpad_pro_active(hp) && hidpad_full(hp) && hidpad_rumbles(hp));
    assert(hp->silent_profile == (__bridge CFTypeRef)c && hidpad_gc_unread(c) && !hp->observing && p.callback && !p.valueCallback);
    // Vibration enable (0x48 0x01, 64 bytes over USB) goes first, followed after HIDPAD_NIN_STEP_NS by factory + user SPI stick calibration reads.
    assert(nouts == out0 + 3 && outs[out0][0] == 0x01 && outs[out0][1] == JC1_SUB_VIBRATION && outs[out0][2] == 1 && out_len[out0] == 64 && out_dev[out0] == ref(p));
    assert(outs[out0 + 1][0] == 0x01 && outs[out0 + 1][1] == JC1_SUB_SPI_READ && outs[out0 + 2][0] == 0x01 && outs[out0 + 2][1] == JC1_SUB_SPI_READ);
    // HD rumble reaches the active silent Pro Controller over USB (64-byte report 0x10) and stops cleanly with canonical neutral bytes.
    player = 0; dm_haptic_state sp_vib = {0, 1, {{0.7f, 160, 0.4f, 320}, {0}}}; dm_hidpad_rumble(&sp_vib);
    int ro0 = nouts; hidpad_rumble_tick();
    assert(nouts == ro0 + 1 && outs[ro0][0] == 0x10 && out_len[ro0] == 64 && out_dev[ro0] == ref(p));
    assert(memcmp(out_bytes[ro0] + 2, jc1_neutral_rumble, 4) != 0 && !memcmp(out_bytes[ro0] + 6, jc1_neutral_rumble, 4));
    sp_vib.motor[0] = (dm_vibration){0}; dm_hidpad_rumble(&sp_vib);
    for (int i = 0; i < 5; i++) hidpad_rumble_tick();
    assert(nouts == ro0 + 5 && !memcmp(out_bytes[ro0 + 4] + 2, jc1_neutral_rumble, 8));
    player = -1; hidpad_rumble_clear_all();
    int out1 = nouts; hp->nin = PAD_NIN_PROTOCOL; hidpad_lights(hp, 0); assert(nouts == out1);   // silent Pro does not send LED subcommands
    push_report(p, r, 49);
    assert(hp->pro_m == DM_BTN_A);
    // SPI stick calibration reply (0x21) and IMU samples from report 0x30 reach the active silent Pro Controller.
    uint8_t cal_rep[49] = {0x21}; cal_rep[13] = 0x90; cal_rep[14] = 0x10; cal_rep[15] = 0x3d; cal_rep[16] = 0x60; cal_rep[19] = 18;
    // Left stick factory cal (above=1600, center=2048, below=1600 for both axes): 3x 3 bytes.
    uint8_t stick_cal[9] = {0x40, 0x06, 0x64, 0x00, 0x08, 0x80, 0x40, 0x06, 0x64};
    memcpy(cal_rep + 20, stick_cal, 9);
    push_report(p, cal_rep, 49);
    assert(hp->pro.cal[0] == 1 && hp->pro.rest[0] == 2048 && hp->pro.reach[0][0] == 1600);
    motion_samples = 0; motion_ns = 0;
    r[1] = 1; put16(r + 17, 4096); put16(r + 29, 4096); put16(r + 41, 4096);
    push_report(p, r, 49);
    assert(motion_samples == 3);
    // While the silent profile is still listed, a second Pro Controller profile stays readable and does not steal the silent pad.
    TestGC *c2 = controller(@"Pro Controller", 1); c2.productCategory = @"Switch Pro Controller";
    hidpad_gc_connected(c2);
    assert(attached == a0 + 1 && hp->virtual_hid && hidpad_gc_unread(c) && !hidpad_gc_unread(c2));
    // Once the silent profile disconnects, the replacement profile gets a chance to deliver input; if silent too, it falls back again.
    hidpad_gc_disconnected(c); [g_gc removeObject:c];
    hidpad_gc_connected(c2);
    assert(attached == a0 && !hp->twin && !hp->virtual_hid && hp->observing && !p.valueCallback && p.callback && p.opened == 1);
    assert(!hidpad_gc_unread(c2));
    r[3] = 0x00; push_report(p, r, 49); r[3] = 0x08; push_report(p, r, 49); wait_ms(250);
    assert(attached == a0 + 1 && !hp->twin && hp->virtual_hid && hp->silent_profile == (__bridge CFTypeRef)c2 && hidpad_gc_unread(c2));
    // A second USB Pro Controller while the first is on virtual_hid (GameController still listing 1 of 2) counts both and takes over as a twin.
    TestDev *p2 = pro(0x01200000, 405, @"USB");
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(p2));
    report(p2);
    g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;
    assert(attached == a0 + 2 && twins() == 1 && find(p2)->twin && !hp->twin && hp->virtual_hid);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(p2));
    assert(attached == a0 + 1 && twins() == 0 && hp->virtual_hid);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(p));
    assert(attached == a0 && !find(p) && !p.opened && !p.scheduled && !p.callback && !p.valueCallback);
    hidpad_gc_disconnected(c2); [g_gc removeAllObjects];

    // A stale/silent second Bluetooth 057e:2009 entry (#2237) does not block silent-profile fallback for the live pad, which uses 49-byte Bluetooth reports.
    TestDev *live = pro(0x69aabbcc, 406, @"Bluetooth"), *ghost = pro(0, 407, @"Bluetooth");
    TestGC *gc_bt = controller(@"Pro Controller", 1); gc_bt.productCategory = @"Switch Pro Controller";
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(live));
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(ghost));
    int bt_out0 = nouts;
    r[3] = 0x08; push_report(live, r, 49); wait_ms(250);
    assert(attached == a0 + 1 && find(live)->virtual_hid && hidpad_rumbles(find(live)) && hidpad_gc_unread(gc_bt) && !find(ghost)->virtual_hid);
    assert(outs[bt_out0][0] == 0x01 && outs[bt_out0][1] == JC1_SUB_VIBRATION && outs[bt_out0][2] == 1 && out_len[bt_out0] == JC1_REPORT_LEN && out_dev[bt_out0] == ref(live));
    player = 0; dm_haptic_state bt_vib = {0, 1, {{0.6f, 160, 0, 320}, {0}}}; dm_hidpad_rumble(&bt_vib);
    int bt_r0 = nouts; hidpad_rumble_tick();
    assert(nouts == bt_r0 + 1 && outs[bt_r0][0] == 0x10 && out_len[bt_r0] == JC1_REPORT_LEN && out_dev[bt_r0] == ref(live));
    // Exit handler silences any actively buzzing pad immediately.
    hidpad_rumble_exit();
    assert(nouts == bt_r0 + 2 && outs[bt_r0 + 1][0] == 0x10 && out_len[bt_r0 + 1] == JC1_REPORT_LEN && !memcmp(out_bytes[bt_r0 + 1] + 2, jc1_neutral_rumble, 8));
    assert(find(live)->rumble_off == 0);
    hidpad_rumble_exit(); assert(nouts == bt_r0 + 2);   // already silent: no extra report
    player = -1; hidpad_rumble_clear_all();
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(live));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(ghost));
    hidpad_gc_disconnected(gc_bt); [g_gc removeAllObjects];

    // Two live Pro Controllers with two GameController profiles stay ambiguous and do not switch via silent-profile fallback.
    TestDev *d1 = pro(0x01300000, 408, @"Bluetooth"), *d2 = pro(0x01400000, 409, @"Bluetooth");
    TestGC *g1 = controller(@"Pro Controller", 1); g1.productCategory = @"Switch Pro Controller";
    TestGC *g2 = controller(@"Pro Controller", 1); g2.productCategory = @"Switch Pro Controller";
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d1));
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d2));
    report(d1); report(d2);
    r[3] = 0x08; push_report(d1, r, 49); wait_ms(250);
    assert(attached == a0 && !find(d1)->virtual_hid && !hidpad_gc_unread(g1) && !hidpad_gc_unread(g2));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d1));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d2));
    hidpad_gc_disconnected(g1); hidpad_gc_disconnected(g2); [g_gc removeAllObjects];

    // A working GameController Pro Controller stops observation on its first GC event; report listening stays with twins on and closes with DM_PAD_IDENTICAL=0.
    for (int twins_off = 0; twins_off < 2; twins_off++) {
        g_twins_off = twins_off;
        TestDev *w = pro(0x01500000, 410ull + (uint64_t)twins_off, @"USB");
        TestGC *wc = controller(@"Pro Controller", 1); wc.productCategory = @"Switch Pro Controller";
        hidpad_found(NULL, kIOReturnSuccess, NULL, ref(w));
        hid_pad *wp = find(w);
        assert(wp && wp->observing && !w.valueCallback && w.callback && w.opened == 1 && attached == a0);
        // Focus loss cancels an in-flight comparison; a GC event mid-comparison cancels and stops observation.
        r[3] = 0x08; push_report(w, r, 49); assert(wp->check_pending);
        can_compare = 0; wait_ms(250); can_compare = 1;
        assert(attached == a0 && wp->observing && !wp->virtual_hid && !hidpad_gc_unread(wc));
        r[3] = 0x00; push_report(w, r, 49); r[3] = 0x08; push_report(w, r, 49); assert(wp->check_pending);
        hidpad_gc_event(wc);
        assert(!wp->observing && !wp->check_pending && !w.valueCallback && attached == a0);
        wait_ms(250);
        if (twins_off) assert(!w.callback && !w.opened && !w.scheduled);
        else assert(w.callback && w.opened == 1 && w.scheduled == 1);
        if (w.callback) { r[3] = 0x00; push_report(w, r, 49); r[3] = 0x08; push_report(w, r, 49); wait_ms(250); }
        assert(attached == a0 && !wp->twin && !wp->virtual_hid && !hidpad_gc_unread(wc));
        hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(w));
        assert(!w.opened && !w.scheduled && !w.callback);
        hidpad_gc_disconnected(wc); [g_gc removeAllObjects];
    }
    g_twins_off = 0;
    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle && attached == a0);
    puts("t_pad_hid_mac: silent physical Switch Pro Controller fallback passed");
}

static void hid_layouts(void) {
    TestElem *x = elem(0, 1, 1, 0x30), *y = elem(0, 1, 1, 0x31);
    TestElem *z = elem(0, 1, 1, 0x32), *rz = elem(0, 1, 1, 0x35);
    TestElem *rx = elem(0, 1, 1, 0x33), *ry = elem(0, 1, 1, 0x34);
    TestElem *face = elem(0, 1, 9, 3), *simple = elem(0, 0x3F, 9, 3);
    TestElem *brake = elem(0, 1, 2, 0xC5), *accel = elem(0, 1, 2, 0xC4);
    TestDev *steam = virtual_pad(@"Remote controller", 0x045e, 113);
    TestDev *other = virtual_pad(@"Xbox ID with dedicated triggers", 0x045e, 114);
    TestDev *nin = virtual_pad(@"Xbox ID with Nintendo report", 0x045e, 115);
    steam.elements = @[x, y, z, rz, rx, ry, face];
    other.elements = @[x, y, rx, ry, brake, accel, face];
    nin.elements = @[x, y, z, rz, rx, ry, simple];   // report 0x3F discovered after the axes
    for (TestDev *d in @[steam, other, nin]) hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
    wait_ms(2200);

    int32_t s[4];
    push_value(steam, face, 1); assert(buttons == DM_BTN_Y);
    push_value(steam, face, 0); assert(buttons == 0);
    push_value(steam, rx, 1);
    push_value(steam, z, 1); assert(buttons == DM_BTN_ZL);
    push_value(steam, rz, 1); assert(buttons == (DM_BTN_ZL | DM_BTN_ZR));
    pad_hid_sticks(&find(steam)->st, s); assert(s[2] == DM_STICK_MAX && s[3] == 0);
    push_value(steam, z, 0); assert(buttons == DM_BTN_ZR);
    push_value(steam, rz, 0); assert(buttons == 0);

    push_value(other, face, 1); assert(buttons == 0);   // the default map has no usage 3
    push_value(other, brake, 1); assert(buttons == DM_BTN_ZL);
    push_value(other, accel, 1); assert(buttons == (DM_BTN_ZL | DM_BTN_ZR));
    push_value(other, brake, 0); push_value(other, accel, 0); assert(buttons == 0);

    push_value(nin, simple, 1); assert(buttons == DM_BTN_Y);
    push_value(nin, z, 1); push_value(nin, rz, 1); assert(buttons == DM_BTN_Y);
    pad_hid_sticks(&find(nin)->st, s); assert(s[2] == DM_STICK_MAX && s[3] == -DM_STICK_MAX);
    for (TestDev *d in @[steam, other, nin]) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d));
    assert(!attached && !g_hidpads && !g_hidpads_gc && !g_hidpads_waiting);

    // The PS4-mode Fighting Stick Alpha (0f0d:011c) also declares button usages 1–14, in input report 1. See PR #3061 and docs/reference/services.md.
    NSMutableArray *taiko_buttons = [NSMutableArray array], *ps4_buttons = [NSMutableArray array];
    for (uint32_t u = 1; u <= 14; u++) {
        [taiko_buttons addObject:elem(0, 0, kHIDPage_Button, u)];
        [ps4_buttons addObject:elem(0, 1, kHIDPage_Button, u)];
    }
    TestDev *drum = virtual_pad(@"Taiko Controller", 0x0f0d, 116), *stick = virtual_pad(@"Fighting Stick Alpha (PS4 mode)", 0x0f0d, 117);
    drum.pid = 0x00f0; stick.pid = 0x011c; drum.virtualDevice = stick.virtualDevice = nil;
    drum.elements = [@[elem(0, 0, 1, 0x30), elem(0, 0, 1, 0x31), elem(0, 0, 1, 0x32), elem(0, 0, 1, 0x35), elem(0, 0, 1, 0x39)]
        arrayByAddingObjectsFromArray:taiko_buttons];
    stick.elements = [@[x, y, z, rz, elem(0, 1, 1, 0x39), rx, ry] arrayByAddingObjectsFromArray:ps4_buttons];
    for (TestDev *d in @[drum, stick]) hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
    wait_ms(2200);
    push_value(drum, taiko_buttons[2], 1); assert(buttons == DM_BTN_A);
    push_value(drum, taiko_buttons[2], 0); assert(buttons == 0);
    push_value(drum, taiko_buttons[9], 1); assert(buttons == DM_BTN_PLUS);
    push_value(drum, taiko_buttons[9], 0); assert(buttons == 0);
    push_value(stick, ps4_buttons[2], 1); assert(buttons == 0);   // the default map has no usage 3
    push_value(stick, ps4_buttons[0], 1); assert(buttons == DM_BTN_B);
    push_value(stick, ps4_buttons[0], 0); assert(buttons == 0);
    for (TestDev *d in @[drum, stick]) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d));
    assert(!attached && !g_hidpads && !g_hidpads_gc && !g_hidpads_waiting);

    // Hekate / Nyx USB gamepad mode (11ec:a7e1, PR #4793): report-0x3F button order (1 B, 2 A, 3 Y, 4 X) with calibrated 8-bit 0..255 axes (no report 0x3F raw-axis rescaling).
    NSMutableArray *hekate_buttons = [NSMutableArray array];
    for (uint32_t u = 1; u <= 12; u++) [hekate_buttons addObject:elem(0, 0, kHIDPage_Button, u)];
    TestElem *hx = elem(0, 0, 1, 0x30), *hy = elem(0, 0, 1, 0x31), *hz = elem(0, 0, 1, 0x32), *hrz = elem(0, 0, 1, 0x35), *hhat = elem(0, 0, 1, 0x39);
    for (TestElem *a in @[hx, hy, hz, hrz]) { a.min = 0; a.max = 255; a.reportSize = 8; }
    hhat.min = 0; hhat.max = 7; hhat.reportSize = 4;
    TestDev *hekate = virtual_pad(@"Nyx Joy-Con", 0x11ec, 118);
    hekate.pid = 0xa7e1; hekate.virtualDevice = nil;
    hekate.elements = [@[hx, hy, hz, hrz, hhat] arrayByAddingObjectsFromArray:hekate_buttons];
    // Report 0x3F simple pad keeps raw-axis rescaling (rest + 0.7 initial reach).
    TestElem *rx3f = elem(0, 0x3F, 1, 0x30); rx3f.min = 0; rx3f.max = 255; rx3f.reportSize = 8;
    TestDev *raw3f = virtual_pad(@"Report 3F Pad", 0x0000, 119);
    raw3f.pid = 0x0000; raw3f.virtualDevice = nil;
    raw3f.elements = @[rx3f, elem(0, 0x3F, 9, 1)];
    for (TestDev *d in @[hekate, raw3f]) hidpad_found(NULL, kIOReturnSuccess, NULL, ref(d));
    wait_ms(2200);
    hid_pad *hp = find(hekate), *rp = find(raw3f);
    assert(hp && hp->st.layout == PAD_HID_NINTENDO && !(hp->nin & PAD_NIN_SIMPLE) && !hp->proto);
    assert(rp && rp->st.layout == PAD_HID_NINTENDO && (rp->nin & PAD_NIN_SIMPLE) && !rp->proto);
    { static const uint64_t want[12] = {DM_BTN_B, DM_BTN_A, DM_BTN_Y, DM_BTN_X, DM_BTN_L, DM_BTN_R, DM_BTN_ZL, DM_BTN_ZR, DM_BTN_MINUS, DM_BTN_PLUS, DM_BTN_LS, DM_BTN_RS};
      for (unsigned i = 0; i < 12; i++) {
          push_value(hekate, hekate_buttons[i], 1); assert(buttons == want[i]);
          push_value(hekate, hekate_buttons[i], 0); assert(buttons == 0);
      } }
    push_value(hekate, hhat, 2); assert(buttons == DM_BTN_RIGHT);
    push_value(hekate, hhat, 15); assert(buttons == 0);
    // Calibrated 8-bit axis: an initial offset of ~+0.20 (153/255) is NOT latched as rest, and +0.50 (191/255) is NOT inflated by 1/0.7.
    push_value(hekate, hx, 153); assert(fabsf(hp->st.axis[PH_X] - pad_hid_norm(153, 0, 255)) < 1e-5f);
    push_value(hekate, hx, 191); assert(fabsf(hp->st.axis[PH_X] - pad_hid_norm(191, 0, 255)) < 1e-5f);
    push_value(hekate, hx, 127); assert(fabsf(hp->st.axis[PH_X] - pad_hid_norm(127, 0, 255)) < 1e-5f);
    // Report 0x3F still rescales via pad_hid_raw_axis (rest latched at 153 -> 0; 191 scaled over initial 0.7 reach).
    push_value(raw3f, rx3f, 153); assert(fabsf(rp->st.axis[PH_X]) < 1e-5f);
    push_value(raw3f, rx3f, 191); assert(fabsf(rp->st.axis[PH_X] - (pad_hid_norm(191, 0, 255) - pad_hid_norm(153, 0, 255)) / PAD_HID_RAW_REACH) < 1e-5f);
    for (TestDev *d in @[hekate, raw3f]) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(d));
    assert(!attached && !g_hidpads && !g_hidpads_gc && !g_hidpads_waiting);
    puts("t_pad_hid_mac: Xbox axis matching, Nintendo report precedence, Taiko Drum and Hekate layouts passed");
}

static void push_ignored_value(TestDev *d, TestElem *element, CFIndex value) {
    assert(d.valueCallback);
    TestValue *v = [TestValue new]; v.element = element; v.value = value;
    int before = reads; d.valueCallback(d.valueContext, kIOReturnSuccess, ref(d), (__bridge IOHIDValueRef)v);
    assert(reads == before);
}
static void hid_composite_and_wrapped(void) {
    // Composite gamepad (modeled on SHIELD 2015, tested with an unrelated VID:PID to prove no device gate):
    // report 1 GamePad collection (with sticks under a standard Physical Pointer collection), wrapped -1..0 16-bit axes,
    // Consumer AC Back inside GamePad, sibling Mouse collection (relative X/Y + mouse click), and sibling standalone Consumer Control collection.
    TestElem *col_pad = elem(0, 0, kHIDPage_GenericDesktop, kHIDUsage_GD_GamePad);
    TestElem *col_ptr = elem(0, 0, kHIDPage_GenericDesktop, kHIDUsage_GD_Pointer); col_ptr.parent = col_pad;
    TestElem *col_mouse = elem(0, 0, kHIDPage_GenericDesktop, kHIDUsage_GD_Mouse);
    TestElem *col_csmr = elem(0, 0, kHIDPage_Consumer, kHIDUsage_Csmr_ConsumerControl);
    TestElem *lx = elem(0, 1, 1, 0x30), *ly = elem(0, 1, 1, 0x31), *rx = elem(0, 1, 1, 0x32), *ry = elem(0, 1, 1, 0x35);
    TestElem *lt = elem(0, 1, 2, 0xC5), *rt = elem(0, 1, 2, 0xC4);
    lx.parent = ly.parent = col_ptr; rx.parent = ry.parent = lt.parent = rt.parent = col_pad;
    for (TestElem *a in @[lx, ly, rx, ry, lt, rt]) { a.min = -1; a.max = 0; a.reportSize = 16; }
    TestElem *start = elem(0, 1, kHIDPage_Button, 12); start.parent = col_pad;
    TestElem *ac_back = elem(0, 1, kHIDPage_Consumer, kHIDUsage_Csmr_ACBack); ac_back.parent = col_pad;
    TestElem *ac_home = elem(0, 1, kHIDPage_Consumer, 0x223); ac_home.parent = col_pad;
    TestElem *rel_in_pad = elem(0, 1, 1, 0x30); rel_in_pad.parent = col_pad; rel_in_pad.relative = YES; rel_in_pad.min = -127; rel_in_pad.max = 127;
    TestElem *mx = elem(0, 2, 1, 0x30), *my = elem(0, 2, 1, 0x31), *mbtn = elem(0, 2, kHIDPage_Button, 1);
    mx.parent = my.parent = mbtn.parent = col_mouse; mx.relative = my.relative = YES; mx.min = my.min = -127; mx.max = my.max = 127;
    TestElem *media_back = elem(0, 3, kHIDPage_Consumer, kHIDUsage_Csmr_ACBack); media_back.parent = col_csmr;

    TestDev *pad = [TestDev new]; pad.name = @"Composite HID Pad"; pad.vid = 0x1234; pad.pid = 0x5678; pad.entry = 120;
    pad.elements = @[lx, ly, rx, ry, lt, rt, start, ac_back, ac_home, rel_in_pad, mx, my, mbtn, media_back];
    BOOL saved_supports = g_supports; g_supports = NO;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(pad));
    hid_pad *hp = find(pad);
    assert(hp && hp->st.has[PH_X] && hp->st.has[PH_Y] && hp->st.has[PH_Z] && hp->st.has[PH_RZ] && hp->st.has[PH_BRAKE] && hp->st.has[PH_ACCEL]);

    int32_t s[4];
    push_value(pad, lx, 0x7fff); push_value(pad, ly, -32768); push_value(pad, rx, 0x7fff); push_value(pad, ry, 0x7fff);
    pad_hid_sticks(&hp->st, s); assert(s[0] == 0 && s[1] == 0 && s[2] == 0 && s[3] == 0);
    push_value(pad, lx, -1); push_value(pad, ly, 0);
    pad_hid_sticks(&hp->st, s); assert(s[0] == DM_STICK_MAX && s[1] == DM_STICK_MAX);
    // Relative mouse X/Y, mouse click, relative axis inside GamePad, AC Home and standalone Consumer Control AC Back are all ignored.
    push_ignored_value(pad, mx, -127); push_ignored_value(pad, my, 127); push_ignored_value(pad, mbtn, 1);
    push_ignored_value(pad, rel_in_pad, -127); push_ignored_value(pad, ac_home, 1); push_ignored_value(pad, media_back, 1);
    pad_hid_sticks(&hp->st, s); assert(s[0] == DM_STICK_MAX && s[1] == DM_STICK_MAX && buttons == 0);
    // Measured trigger sweep on wrapped 16-bit Brake/Accel.
    static const long sweep[] = {0, 5305, 16397, 26314, 44624, 65535, 20445, 0};
    for (unsigned i = 0; i < sizeof sweep / sizeof *sweep; i++) {
        push_value(pad, lt, sweep[i]); assert(!!(buttons & DM_BTN_ZL) == (sweep[i] > 32767));
        push_value(pad, rt, sweep[i]); assert(!!(buttons & DM_BTN_ZR) == (sweep[i] > 32767));
    }
    push_value(pad, ac_back, 1); assert(buttons == DM_BTN_MINUS);
    push_value(pad, start, 1); assert(buttons == (DM_BTN_PLUS | DM_BTN_MINUS));
    push_value(pad, ac_back, 0); assert(buttons == DM_BTN_PLUS);
    push_value(pad, start, 0); assert(buttons == 0);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(pad));

    // A device whose only X/Y are relative (Mouse collection) does not mark left-stick axes present.
    TestDev *rel_only = [TestDev new]; rel_only.name = @"Relative-only axes"; rel_only.vid = 0x1234; rel_only.pid = 0x5679; rel_only.entry = 121;
    rel_only.elements = @[mx, my, rel_in_pad];
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(rel_only));
    hp = find(rel_only); assert(hp && !hp->st.has[PH_X] && !hp->st.has[PH_Y]);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(rel_only));
    g_supports = saved_supports;
    assert(!attached && !g_hidpads && !g_hidpads_gc && !g_hidpads_waiting);
    puts("t_pad_hid_mac: composite mouse filtering, wrapped unsigned axes and Consumer AC Back passed");
}

// Per-device open isolation: a keyboard/mouse-class device refused for Input Monitoring (kIOReturnNotPermitted) or seized by another app
// (kIOReturnExclusiveAccess) costs only that device; an ordinary raw HID pad discovered alongside it still opens, schedules and delivers input.
static void refused_open(void) {
    int a0 = attached, o0 = opens; BOOL supports = g_supports; g_supports = NO;
    TestDev *kbd = [TestDev new]; kbd.vid = 0x3434; kbd.pid = 0xd030; kbd.name = @"Keyboard receiver"; kbd.entry = 300; kbd.refuse = kIOReturnNotPermitted;
    TestDev *seized = [TestDev new]; seized.vid = 0x2dc8; seized.pid = 0x3010; seized.name = @"Seized pad"; seized.entry = 301; seized.refuse = kIOReturnExclusiveAccess;
    g_test_access = kIOHIDAccessTypeDenied;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(kbd));
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(seized));
    for (TestDev *t in @[kbd, seized]) assert(!find(t) && !t.callback && !t.valueCallback && !t.opened && !t.scheduled);
    assert(opens == o0 + 2 && attached == a0 && !g_hidpads_waiting);

    // A second ordinary raw HID pad with real button and axis elements works normally alongside the denied devices.
    TestElem *btn = elem(0, 1, kHIDPage_Button, 1);
    TestElem *lx = elem(0, 1, kHIDPage_GenericDesktop, 0x30); lx.min = 0; lx.max = 255; lx.reportSize = 8;
    TestElem *ly = elem(0, 1, kHIDPage_GenericDesktop, 0x31); ly.min = 0; ly.max = 255; ly.reportSize = 8;
    TestDev *pad = [TestDev new]; pad.vid = 0x2dc8; pad.pid = 0x3011; pad.name = @"8BitDo Raw Pad"; pad.entry = 302;
    pad.elements = @[btn, lx, ly];
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(pad));
    hid_pad *hp = find(pad);
    assert(hp && pad.opened == 1 && pad.scheduled == 1 && pad.valueCallback && attached == a0 + 1);
    push_value(pad, btn, 1); assert(buttons == DM_BTN_B);
    push_value(pad, btn, 0); assert(buttons == 0);
    push_value(pad, lx, 255); push_value(pad, ly, 0);
    int32_t s[4]; pad_hid_sticks(&hp->st, s); assert(s[0] == DM_STICK_MAX && s[1] == DM_STICK_MAX);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(pad));
    assert(!find(pad) && !pad.valueCallback && !pad.opened && !pad.scheduled && attached == a0);
    for (TestDev *t in @[kbd, seized]) hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(t));

    // A denied device that GameController initially claimed (gc_hint=YES) fails cleanly after the wait without attaching.
    g_supports = YES; g_test_access = kIOHIDAccessTypeUnknown;
    TestDev *delayed = [TestDev new]; delayed.vid = 0x3434; delayed.pid = 0xd031; delayed.name = @"Delayed denied pad"; delayed.entry = 303; delayed.refuse = kIOReturnNotPermitted;
    int o1 = opens;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(delayed));
    assert(opens == o1 && !delayed.opened && !delayed.scheduled);   // not opened while waiting on GameController
    wait_ms(2200);
    assert(opens == o1 + 1 && !find(delayed) && !delayed.opened && !delayed.scheduled && !delayed.valueCallback && attached == a0 && !g_hidpads_waiting);

    // A GameController-listed twin-able device refused during hidpad_listen stays unopened in g_hidpads_gc and never counts as live.
    g_test_access = kIOHIDAccessTypeGranted;
    controller(@"Composite GC Pad", 1);
    TestDev *gc_denied = [TestDev new]; gc_denied.vid = 0x2dc8; gc_denied.pid = 0x3012; gc_denied.name = @"Composite GC Pad"; gc_denied.entry = 304; gc_denied.refuse = kIOReturnNotPermitted;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(gc_denied));
    assert(find(gc_denied) && !gc_denied.opened && !gc_denied.scheduled && !gc_denied.callback && !hidpad_live(find(gc_denied), now_ns()));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(gc_denied));
    [g_gc removeAllObjects];

    // Closing a device with an async output report queued on g_hidpad_out drains the queue before IOHIDDeviceClose runs.
    g_supports = NO;
    g_hidpad_out = dispatch_queue_create("dm.hidpad.test.out", DISPATCH_QUEUE_SERIAL);
    set_report_delay_us = 20000;
    TestDev *led = [TestDev new]; led.vid = 0x0000; led.pid = 0x0000; led.name = @"Async out pad"; led.entry = 305;
    led.elements = @[elem(0, 0x3F, 9, 1), elem(0, 0x21, 0xFF00, 1), elem(1, 0x01, 0xFF00, 1)];
    int b0 = nouts;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(led));   // enqueues LED output report on g_hidpad_out
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(led)); // must drain g_hidpad_out before closing
    assert(nouts == b0 + 1 && !led.opened && !led.scheduled);
    set_report_delay_us = 0;
    g_hidpad_out = NULL;

    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle);
    g_supports = supports; g_test_access = kIOHIDAccessTypeDenied;
    puts("t_pad_hid_mac: per-device open isolation and async close drain passed");
}

// Valve's first Steam Controller (pad_steam.h): read from its reports in gamepad mode unless Steam holds it or started the game with Steam Input; a receiver's controller
// from its connect event to its disconnect event; one over Bluetooth LE; lizard mode given back at exit, once
static TestDev *steam_dev(int pid, uint64_t entry) { TestDev *d = [TestDev new]; d.vid = PAD_STEAM_VID; d.pid = pid; d.name = @"Wired Controller"; d.entry = entry; return d; }
static void steam_report(TestDev *d, const uint8_t *r) { push_report(d, r, PAD_STEAM_LEN); }
static void steam_controller(void) {
    uint8_t st[PAD_STEAM_LEN] = {1, 0, PAD_STEAM_MSG_STATE, 0x3c};
    int f0 = nfeats, a0 = attached;
    assert(!g_steam_exit_registered);
    assert(hidpad_steam_gone(kIOReturnNotAttached) && hidpad_steam_gone(kIOReturnNoDevice) && hidpad_steam_gone(MACH_SEND_INVALID_DEST) && !hidpad_steam_gone(kIOReturnError));
    TestDev *wired = steam_dev(PAD_STEAM_PID_WIRED, 200);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(wired)); hid_pad *d = find(wired);
    assert(d && d->steam && d->sc_live && d->sc_owned && g_steam_exit_registered && !strcmp(d->name, "Steam Controller") && attached == a0 + 1 && wired.callback && !wired.valueCallback && wired.opened == 1 && wired.scheduled == 1);
    assert(nfeats == f0 + 2 && feats[f0][0] == PAD_STEAM_CMD_CLEAR_MAPPINGS && feats[f0 + 1][0] == PAD_STEAM_CMD_SETTINGS && feats[f0 + 1][1] == 12);
    st[8] = (uint8_t)PAD_STEAM_B; steam_report(wired, st); assert(buttons == DM_BTN_A);
    st[8] = 0; st[10] = PAD_STEAM_RPAD_TOUCH >> 16; st[20] = 0xff; st[21] = 0x7f;
    steam_report(wired, st); assert(buttons == 0 && sticks[2] == DM_STICK_MAX && sticks[3] == 0);
    int r0 = reads; uint8_t battery[PAD_STEAM_LEN] = {1, 0, PAD_STEAM_MSG_STATUS, 0x0b}; steam_report(wired, battery); assert(reads == r0);
    assert(!hidpad_twin_able(d) && !hidpad_gc_unread(nil));
    // at exit: lizard mode back (the default mappings, the default settings, the right pad as the mouse), once
    f0 = nfeats; hidpad_steam_exit();
    assert(nfeats == f0 + 3 && feats[f0][0] == PAD_STEAM_CMD_DEFAULT_MAPPINGS && feats[f0 + 1][0] == PAD_STEAM_CMD_DEFAULT_SETTINGS);
    assert(feats[f0 + 2][0] == PAD_STEAM_CMD_SETTINGS && feats[f0 + 2][1] == 3 && feats[f0 + 2][2] == PAD_STEAM_SET_RPAD_MODE && !d->sc_owned);
    f0 = nfeats; hidpad_steam_exit(); assert(nfeats == f0);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(wired)); assert(!find(wired) && attached == a0 && !wired.opened && !wired.scheduled);

    // Steam holds it: left alone, nothing sent, not even opened; a game Steam started with Steam Input reads Steam's virtual pad instead
    steam_running = 1; f0 = nfeats; int o0 = opens;
    TestDev *held = steam_dev(PAD_STEAM_PID_WIRED, 201);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(held)); assert(!find(held) && !held.callback && nfeats == f0 && attached == a0);
    steam_running = 0;
    setenv("SDL_GAMECONTROLLER_IGNORE_DEVICES", "0x045e/0x028e,0x28de/0x1102", 1);
    TestDev *listed = steam_dev(PAD_STEAM_PID_WIRED, 202);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(listed)); assert(!find(listed) && !listed.callback && nfeats == f0 && attached == a0);
    unsetenv("SDL_GAMECONTROLLER_IGNORE_DEVICES");
    g_steam_pad = 0;   // DM_STEAM_PAD=0
    TestDev *off = steam_dev(PAD_STEAM_PID_WIRED, 203);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(off)); assert(!find(off) && nfeats == f0);
    g_steam_pad = 1;
    assert(opens == o0);

    // a receiver's interface: asked whether a controller is connected; idle off g_hidpads until its connect event, back off g_hidpads on disconnect; unplugging while idle does not detach
    TestDev *rx_idle = steam_dev(PAD_STEAM_PID_RECEIVER, 207);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(rx_idle));
    assert(!find(rx_idle) && g_hidpads_steam_idle && g_hidpads_steam_idle->hid == ref(rx_idle) && attached == a0 && nfeats == f0 + 1 && feats[f0][0] == PAD_STEAM_CMD_WIRELESS_STATE);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(rx_idle));
    assert(!find(rx_idle) && !g_hidpads_steam_idle && attached == a0 && !rx_idle.opened && !rx_idle.scheduled);

    f0 = nfeats;
    TestDev *rx = steam_dev(PAD_STEAM_PID_RECEIVER, 204);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(rx)); d = g_hidpads_steam_idle;
    assert(!find(rx) && d && d->hid == ref(rx) && !d->sc_live && !d->sc_owned && attached == a0 && nfeats == f0 + 1 && feats[f0][0] == PAD_STEAM_CMD_WIRELESS_STATE);
    uint8_t ev[PAD_STEAM_LEN] = {1, 0, PAD_STEAM_MSG_WIRELESS, 1, 2};
    steam_report(rx, ev); assert(find(rx) == d && !g_hidpads_steam_idle && d->sc_live && d->sc_owned && attached == a0 + 1 && nfeats == f0 + 3);
    steam_report(rx, ev); assert(attached == a0 + 1 && nfeats == f0 + 3);   // once
    memset(st + 8, 0, 16); st[8] = (uint8_t)PAD_STEAM_A; steam_report(rx, st); assert(buttons == DM_BTN_B);
    ev[4] = 1; steam_report(rx, ev); assert(!find(rx) && g_hidpads_steam_idle == d && !d->sc_live && !d->sc_owned && attached == a0 && buttons == 0);   // released, off g_hidpads before detach
    f0 = nfeats; hidpad_steam_exit(); assert(nfeats == f0);   // gone: nothing to give back
    steam_report(rx, st); assert(find(rx) == d && !g_hidpads_steam_idle && d->sc_live && d->sc_owned && attached == a0 + 1 && buttons == DM_BTN_B && nfeats == f0 + 2);   // sends before its event: connected all the same
    ev[4] = 1; steam_report(rx, ev); assert(!find(rx) && g_hidpads_steam_idle == d && !d->sc_live && attached == a0);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(rx)); assert(!find(rx) && !g_hidpads_steam_idle && attached == a0 && !rx.opened);

    // over Bluetooth LE: a controller at once, its commands in segments of feature report 3, its state from segments; its mouse reports and its status read nothing
    TestDev *bt = steam_dev(PAD_STEAM_PID_BLE, 205); f0 = nfeats;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(bt)); d = find(bt);
    assert(d && d->steam && d->sc_live && d->sc_owned && attached == a0 + 1 && nfeats == f0 + 2 && bt.opened == 1);
    assert(feats[f0][0] == PAD_STEAM_CMD_CLEAR_MAPPINGS && feats[f0 + 1][0] == PAD_STEAM_CMD_SETTINGS && feats[f0 + 1][1] == 12);
    uint8_t seg[PAD_STEAM_BLE_LEN] = {PAD_STEAM_BLE_REPORT, PAD_STEAM_BLE_DATA | PAD_STEAM_BLE_LAST, PAD_STEAM_BLE_STATE | PAD_STEAM_BLE_BUTTONS, 0, (uint8_t)PAD_STEAM_X};
    push_report(bt, seg, sizeof seg); assert(buttons == DM_BTN_Y);
    r0 = reads;
    uint8_t mouse[5] = {1, 1, 10, 0, 0}; push_report(bt, mouse, sizeof mouse);
    uint8_t status[PAD_STEAM_BLE_LEN] = {PAD_STEAM_BLE_REPORT, PAD_STEAM_BLE_DATA | PAD_STEAM_BLE_LAST, PAD_STEAM_BLE_STATUS, 0x55, 0x02};
    push_report(bt, status, sizeof status); assert(reads == r0 && buttons == DM_BTN_Y);
    seg[4] = 0; push_report(bt, seg, sizeof seg); assert(buttons == 0);
    f0 = nfeats; hidpad_steam_exit();
    assert(nfeats == f0 + 3 && feats[f0][0] == PAD_STEAM_CMD_DEFAULT_MAPPINGS && feats[f0 + 1][0] == PAD_STEAM_CMD_DEFAULT_SETTINGS && feats[f0 + 2][2] == PAD_STEAM_SET_RPAD_MODE);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(bt)); assert(!find(bt) && attached == a0 && !bt.opened);
    // over Bluetooth in an app without Input Monitoring: its open refused, so it is not read and nothing is sent
    TestDev *denied = steam_dev(PAD_STEAM_PID_BLE, 206); denied.refuse = kIOReturnNotPermitted; f0 = nfeats; o0 = opens;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(denied)); assert(!find(denied) && !denied.callback && nfeats == f0 && attached == a0 && opens == o0 + 1);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(denied)); assert(!denied.opened);
    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle);
    puts("t_pad_hid_mac: Steam Controller passed");
}

static TestDev *ds3_dev(uint64_t entry, NSString *transport) {
    TestDev *d = [TestDev new];
    d.vid = PAD_DS3_VID; d.pid = PAD_DS3_PID; d.name = @"PLAYSTATION(R)3 Controller";
    d.entry = entry; d.transport = transport;
    return d;
}
static void dualshock3(void) {
    // DM_DS3=0 leaves a DualShock 3 alone even when GameController does not claim it (must not fall through to hidpad_use).
    BOOL saved_supports = g_supports;
    g_supports = NO; g_ds3_pad = 0;
    int a0 = attached, o0 = opens, g0 = ngets, out0 = nouts;
    TestDev *off = ds3_dev(301, @"USB");
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(off));
    assert(!find(off) && !off.opened && !off.callback && !off.valueCallback && opens == o0 && ngets == g0 && nouts == out0 && attached == a0);
    g_ds3_pad = 1; g_supports = saved_supports;

    // Bluetooth is not supported: dropped before opening.
    TestDev *bt = ds3_dev(302, @"Bluetooth");
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(bt));
    assert(!find(bt) && !bt.opened && !bt.callback && opens == o0 && ngets == g0 && attached == a0);

    // Refused open or failed operational-mode feature read drops the device cleanly instead of attaching it.
    TestDev *denied = ds3_dev(303, @"USB"); denied.refuse = kIOReturnNotPermitted;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(denied));
    assert(!find(denied) && !denied.opened && !denied.scheduled && !denied.callback && attached == a0);

    TestDev *bad = ds3_dev(304, @"USB"); bad.refuseGetReport = kIOReturnError; g0 = ngets; out0 = nouts;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(bad));
    assert(!find(bad) && !bad.opened && !bad.scheduled && !bad.callback && ngets == g0 + 1 && feat_gets[g0] == 0xF2 && nouts == out0 && attached == a0);

    // Normal USB attach: opens, reads feature 0xF2 then 0xF5, attaches, turns lights off before joining, deduplicates by registry entry.
    TestDev *usb = ds3_dev(305, @"USB"); g0 = ngets; out0 = nouts; player = -1;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(usb));
    hid_pad *d = find(usb);
    assert(d && d->ds3 && hidpad_full(d) && usb.opened == 1 && usb.scheduled == 1 && usb.callback && attached == a0 + 1);
    assert(ngets == g0 + 2 && feat_gets[g0] == 0xF2 && feat_gets[g0 + 1] == 0xF5);
    assert(nouts == out0 + 1 && outs[out0][0] == 0x01 && outs[out0][1] == 0x00);
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(usb));   // duplicate matching dictionary ignored
    assert(attached == a0 + 1 && ngets == g0 + 2);

    // Zeroed pre-operational report ignored; operational report sets heard, delivers buttons/sticks, and keeps post-heard (0,0,0,0) sticks.
    uint8_t r[PAD_DS3_REPORT_LEN] = {PAD_DS3_REPORT};
    int r0 = reads;
    push_report(usb, r, sizeof r);
    assert(reads == r0 && !d->heard);
    r[6] = r[7] = r[8] = r[9] = 0x80;
    push_report(usb, r, sizeof r);
    assert(reads == r0 + 1 && d->heard && buttons == 0 && !sticks[0] && !sticks[1]);
    r[3] = 1 << 5; r[6] = 0; r[7] = 0;   // Circle -> A, left stick full top-left
    push_report(usb, r, sizeof r);
    assert(buttons == DM_BTN_A && sticks[0] < -32000 && sticks[1] > 32000);
    r[3] = 0; r[8] = 0; r[9] = 0;        // both sticks full top-left, no buttons: delivered after heard
    push_report(usb, r, sizeof r);
    assert(buttons == 0 && sticks[0] < -32000 && sticks[1] > 32000 && sticks[2] < -32000 && sticks[3] > 32000);

    // Player lights: player 1, deduplicated, player 8, cleared on reassign (-1).
    out0 = nouts;
    hidpad_lights(d, 0); hidpad_lights(d, 0);
    assert(nouts == out0 + 1 && outs[out0][0] == 0x01 && outs[out0][1] == 0x02);
    hidpad_lights(d, 7);
    assert(nouts == out0 + 2 && outs[out0 + 1][1] == 0x1e);
    hidpad_lights(d, -1);
    assert(nouts == out0 + 3 && outs[out0 + 2][1] == 0x00);

    // Unplug detaches, unschedules, closes, and frees cleanly.
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(usb));
    assert(!find(usb) && !usb.opened && !usb.scheduled && !usb.callback && attached == a0);
    assert(!g_hidpads && !g_hidpads_gc && !g_hidpads_waiting && !g_hidpads_steam_idle);
    puts("t_pad_hid_mac: DualShock 3 passed");
}

int main(void) { @autoreleasepool {
    g_gc = [NSMutableArray new];
    gc_fallback();
    virtual_auto_fallback();
    silent_pro_controller();
    hid_layouts();
    hid_composite_and_wrapped();
    refused_open();
    steam_controller();
    dualshock3();
    TestGC *gc = [TestGC new]; gc.productCategory = @"Switch Pro Controller"; gc.vendorName = @"Pro Controller"; gc.extendedGamepad = @1;
    // issue #2237: one Pro Controller over Bluetooth, which GameController lists, and a second entry of its model at location 0 that sends nothing
    [g_gc addObject:gc];
    TestDev *bt = pro(0x69aabbcc, 11, @"Bluetooth"), *ghost = pro(0, 12, @"Bluetooth");
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(bt)); hidpad_found(NULL, kIOReturnSuccess, NULL, ref(ghost));
    assert(find(bt) && find(ghost) && bt.callback && ghost.callback);   // both listened to
    report(bt); report(bt);
    g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;           // past the twin wait
    assert(twins() == 0 && attached == 0 && !hidpad_gc_unread(gc));     // GameController keeps reading the one pad
    assert(find(ghost)->shown == 1);                                    // named once as not counted
    // a pad that stops streaming without being removed is not counted at the next change: the old entry of a reconnected pad
    TestDev *bt2 = pro(0x69aabbcc, 13, @"Bluetooth");
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(bt2));
    tick += PRO_SILENT_NS; report(bt2);
    g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;
    assert(twins() == 0 && !hidpad_gc_unread(gc));
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(bt)); hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(ghost)); hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(bt2));
    assert(!g_hidpads && !g_hidpads_gc);
    // issue #1218 / #4681: two Pro Controllers over USB that GameController lists as one; both stream, so both are read here with independent HD rumble
    nouts = 0;
    TestDev *u1 = pro(0x01100000, 21, @"USB"), *u2 = pro(0x01200000, 22, @"USB");
    u1.slot = 1; u2.slot = 2;   // player 0 and player 1
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(u1)); hidpad_found(NULL, kIOReturnSuccess, NULL, ref(u2));
    report(u1);
    g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;
    assert(twins() == 0);                                               // u2 has sent nothing yet
    report(u2);
    g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;
    assert(twins() == 2 && attached == 2 && hidpad_gc_unread(gc) && g_hidpads->hid == ref(u2));   // by USB location: u1 taken first, so u2 is at the head
    assert(hidpad_rumbles(find(u1)) && hidpad_rumbles(find(u2)));
    // Each twin receives 64-byte 0x48 0x01 vibration enable immediately, then SPI calibration reads after HIDPAD_NIN_STEP_NS.
    assert(nouts == 2 && outs[0][0] == 0x01 && outs[0][1] == JC1_SUB_VIBRATION && outs[0][2] == 1 && out_len[0] == 64 && out_dev[0] == ref(u1));
    assert(outs[1][0] == 0x01 && outs[1][1] == JC1_SUB_VIBRATION && outs[1][2] == 1 && out_len[1] == 64 && out_dev[1] == ref(u2));
    wait_ms(10);   // fires the 2 ms (HIDPAD_NIN_STEP_NS) calibration timers: 2 SPI reads per twin
    assert(nouts == 6 && outs[2][1] == JC1_SUB_SPI_READ && outs[3][1] == JC1_SUB_SPI_READ && outs[4][1] == JC1_SUB_SPI_READ && outs[5][1] == JC1_SUB_SPI_READ);
    // Per-pad HD rumble: player 0 drives only u1, player 1 drives only u2, both on 64-byte USB report 0x10.
    dm_haptic_state p0_vib = {0, 1, {{0.8f, 160, 0, 320}, {0}}}; dm_hidpad_rumble(&p0_vib);
    int r0 = nouts; hidpad_rumble_tick();
    assert(nouts == r0 + 1 && outs[r0][0] == 0x10 && out_len[r0] == 64 && out_dev[r0] == ref(u1) && memcmp(out_bytes[r0] + 2, jc1_neutral_rumble, 4) != 0 && !memcmp(out_bytes[r0] + 6, jc1_neutral_rumble, 4));
    dm_haptic_state p1_vib = {1, 1, {{0}, {0.5f, 160, 0.9f, 320}}}; dm_hidpad_rumble(&p1_vib);
    p0_vib.motor[0] = (dm_vibration){0}; dm_hidpad_rumble(&p0_vib);
    int r1 = nouts; hidpad_rumble_tick();
    // u2 is at head of g_hidpads (player 1, right motor active), u1 is second (player 0, peak held one tick then silent).
    assert(nouts == r1 + 2 && out_dev[r1] == ref(u2) && out_dev[r1 + 1] == ref(u1));
    assert(outs[r1][0] == 0x10 && out_len[r1] == 64 && !memcmp(out_bytes[r1] + 2, jc1_neutral_rumble, 4) && memcmp(out_bytes[r1] + 6, jc1_neutral_rumble, 4) != 0);
    // Release back to GameController while buzzing: hidpad_keep_gc sends a canonical neutral stop report before clearing twin state.
    report(u1); report(u2);
    // one falls silent (no removal): at the next change it is not counted, so both go back to GameController and receive neutral silence
    int rel0 = nouts;
    tick += PRO_SILENT_NS; report(u2);
    hidpad_models_changed();
    assert(twins() == 0 && attached == 0 && !hidpad_gc_unread(gc) && !hidpad_rumbles(find(u1)) && !hidpad_rumbles(find(u2)));
    assert(nouts == rel0 + 2 && outs[rel0][0] == 0x10 && out_len[rel0] == 64 && !memcmp(out_bytes[rel0] + 2, jc1_neutral_rumble, 8));
    assert(outs[rel0 + 1][0] == 0x10 && out_len[rel0 + 1] == 64 && !memcmp(out_bytes[rel0 + 1] + 2, jc1_neutral_rumble, 8));
    hidpad_rumble_clear_all();
    // Re-taking and removing before HIDPAD_NIN_STEP_NS cancels the delayed calibration ask cleanly.
    report(u1); g_twins_due = 1; hidpad_models_changed(); g_twins_due = 0;   // it streams again: read here again
    assert(twins() == 2 && attached == 2);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(u1));
    assert(twins() == 0 && attached == 0);                              // one left: back to GameController
    int after_rem = nouts;
    wait_ms(10); assert(nouts == after_rem);                            // delayed calibration ask skipped after release/removal
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(u2));
    assert(!g_hidpads && !g_hidpads_gc);
    // PR #989: a Pro Controller clone of another vendor (a PowerA NANO: HID vendor and product 0), which GameController does not list
    g_supports = NO; drain(); nouts = 0;   // the twins' calibration reads above are not counted
    hid_pad twin = {.twin = 1, .nin = PAD_NIN_PROTOCOL, .lights = -1};
    hidpad_lights(&twin, 0); assert(nouts == 0);   // widening raw-pad LED support leaves the existing twin path alone
    NSArray *nin = @[elem(0, 0x3F, 9, 1), elem(0, 0x3F, 1, 0x30), elem(0, 0x21, 0xFF00, 1), elem(0, 0x30, 0xFF00, 1), elem(1, 0x01, 0xFF00, 1), elem(1, 0x10, 0xFF00, 1)];
    TestDev *nano = [TestDev new]; nano.name = @"Lic Pro Controller"; nano.loc = 0x31; nano.entry = 31; nano.transport = @"Bluetooth"; nano.elements = nin;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(nano));
    hid_pad *n = find(nano);
    assert(n && attached == 1 && n->proto && (n->nin & PAD_NIN_RUMBLE) && n->st.layout == PAD_HID_NINTENDO && n->st.map[0] == 2 && n->st.map[2] == 4);   // report 0x3F's numbering until then
    assert(nouts == 1 && outs[0][0] == 0x01 && outs[0][1] == JC1_SUB_DEVICE_INFO && nano.callback);
    wait_ms(300); assert(nouts == 2 && outs[1][1] == JC1_SUB_DEVICE_INFO && n->tries == 2);   // no answer yet: asked again
    uint8_t r[64] = {0x21}; r[13] = 0x82; r[14] = JC1_SUB_DEVICE_INFO;
    push_report(nano, r, 49); assert(n->talks && hidpad_rumbles(n));
    wait_ms(100);
    static const uint8_t hs[8][2] = {{0x03, 0x30}, {0x40, 1}, {0x48, 1}, {0x10, 0x20}, {0x10, 0x3D}, {0x10, 0x10}, {0x30, 0xF0}};   // the handshake, then all four lights flashing
    assert(nouts == 2 + 7 && !n->steps);
    for (int i = 0; i < 7; i++) assert(outs[2 + i][0] == 0x01 && outs[2 + i][1] == hs[i][0] && outs[2 + i][2] == hs[i][1]);
    memset(r, 0, sizeof r); r[0] = 0x30; r[1] = 1; r[3] = 0x08; for (int k = 0; k < 2; k++) { r[6 + 3 * k] = 0x00; r[7 + 3 * k] = 0x08; r[8 + 3 * k] = 0x80; }   // A, both sticks at 2048
    push_report(nano, r, 49); assert(n->full && hidpad_full(n) && n->pro_m == DM_BTN_A && n->pro_s[0] == 0 && n->pro_s[1] == 0);
    // The requested IMU calibration reaches the decoder: factory rest is zero rotation, with each axis's own sensitivity.
    uint8_t cal[64] = {0x21}; cal[13] = 0x90; cal[14] = JC1_SUB_SPI_READ; cal[15] = 0x20; cal[16] = 0x60; cal[19] = JC1_IMU_CAL_LEN;
    const int origin[3] = {100, -50, 25};
    for (int a = 0; a < 3; a++) { put16(cal + 26 + 2 * a, a == 1 ? 8192 : 16384); put16(cal + 32 + 2 * a, origin[a]); put16(cal + 38 + 2 * a, origin[a] + 13371); }
    push_report(nano, cal, 43); assert(!n->unit.cal.have);   // a truncated calibration cannot replace the defaults
    push_report(nano, cal, 44); assert(n->unit.cal.have && n->unit.cal.gyro_origin[0] == 100);
    r[1] = 2;
    for (int k = 0; k < 3; k++) { put16(r + 17 + 12 * k, 4096); for (int a = 0; a < 3; a++) put16(r + 19 + 12 * k + 2 * a, origin[a]); }
    motion_samples = 0; motion_ns = 0;
    push_report(nano, r, 49);
    assert(motion_samples == 3 && motion_acc[0] == 0 && motion_acc[1] == 0 && motion_acc[2] == -1);
    for (int a = 0; a < 3; a++) assert(fabsf(motion_rot[a]) < 1e-6f);   // previously reported 7 deg/s for the first axis at factory rest
    r[1] = 3;
    for (int k = 0; k < 3; k++) { put16(r + 15 + 12 * k, 2048); put16(r + 19 + 12 * k, origin[0] + 100); }
    push_report(nano, r, 49);
    assert(motion_samples == 6 && fabsf(motion_acc[0] - 1) < 1e-6f);
    assert(fabsf(motion_rot[1] - 100 * n->unit.cal.gyro_scale[0] * (float)M_PI / 180) < 1e-6f);
    // A map survives the automatic switch to full mode; Home and Capture still address usages 13 and 14.
    pad_hid_init(&n->st, "A=1,B=2,X=13,Y=14", PAD_HID_NINTENDO); n->st.buttons = 1u << 1 | 1u << 12 | 1u << 13;
    uint64_t mapped = pad_hid_buttons(&n->st); assert(mapped == (DM_BTN_B | DM_BTN_X | DM_BTN_Y));
    r[4] = 0x30; push_report(nano, r, 49); assert(n->pro_m == mapped);
    pad_hid_init(&n->st, NULL, PAD_HID_NINTENDO);
    player = 0; hidpad_lights(n, 0); assert(nouts == 10 && outs[9][1] == JC1_SUB_LEDS && outs[9][2] == 0x01);   // player 1 once it joins
    hidpad_lights(n, 0); assert(nouts == 10);                                                                    // sent once
    player = -1;
    memset(r, 0, sizeof r); r[0] = PAD_HID_NIN_REPORT;
    push_report(nano, r, 12); assert(!n->full && nouts == 11 && outs[10][1] == JC1_SUB_DEVICE_INFO);                 // back in report 0x3F: read from it, asked again
    wait_ms(300); assert(nouts == 12 && outs[11][1] == JC1_SUB_DEVICE_INFO && n->tries == 2);                    // that ask unanswered: asked again
    memset(r, 0, sizeof r); r[0] = 0x21; r[13] = 0x82; r[14] = JC1_SUB_DEVICE_INFO;
    push_report(nano, r, 49); wait_ms(100); assert(nouts == 12 + 7 && !n->steps && n->answered == n->asks);          // answered: the handshake again, lights included
    n->lights = -1; push_report(nano, (uint8_t[12]){PAD_HID_NIN_REPORT}, 12); assert(nouts == 19);              // not in full mode: a 0x3F asks nothing more
    // its player's rumble (output report 0x10): a buzz goes out on each tick while it lasts, then three reports of silence, then nothing
    player = 0; dm_haptic_state hs0 = {0, 1, {{0.8f, 160, 0.5f, 320}, {0}}}; dm_hidpad_rumble(&hs0);
    int before = nouts; hidpad_rumble_tick(); assert(nouts == before + 1 && outs[before][0] == 0x10);
    hs0.motor[0] = (dm_vibration){0, 160, 0, 320}; dm_hidpad_rumble(&hs0);
    for (int i = 0; i < 5; i++) hidpad_rumble_tick();
    assert(nouts == before + 5);   // the buzz again (the value set when the last report went: held for one report), three of silence, then none
    player = -1;
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(nano)); assert(attached == 0 && !g_hidpads);
    int base = nouts;
    wait_ms(300); assert(nouts == base);                                                                            // gone: nothing more asked
    // buttons in report 0x3F but no subcommand reports: that report's numbering, no output
    TestDev *simple = [TestDev new]; simple.name = @"Pad"; simple.entry = 32; simple.elements = @[elem(0, 0x3F, 9, 1)];
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(simple)); n = find(simple);
    assert(n && !n->proto && n->st.layout == PAD_HID_NINTENDO && n->st.map[2] == 4 && nouts == base);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(simple));
    // an 8BitDo (buttons in report 1): its own numbering, untouched
    TestDev *ebd = [TestDev new]; ebd.vid = PAD_HID_DEFAULT_VENDOR; ebd.name = @"8BitDo"; ebd.entry = 33; ebd.elements = @[elem(0, 1, 9, 1), elem(1, 1, 0xFF00, 1)];
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(ebd)); n = find(ebd);
    assert(n && !(n->nin & PAD_NIN_SIMPLE) && !n->proto && n->st.layout == PAD_HID_DEFAULT && n->st.map[2] == 5 && nouts == base);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(ebd));
    // Lights are independent of full input mode: the subcommand channel alone shows its player, with no device-info handshake.
    TestDev *led = [TestDev new]; led.name = @"LED pad"; led.entry = 35;
    led.elements = @[elem(0, 0x3F, 9, 1), elem(0, 0x21, 0xFF00, 1), elem(1, 0x01, 0xFF00, 1)];
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(led)); n = find(led);
    assert(n && !n->proto && nouts == base + 1 && outs[base][1] == JC1_SUB_LEDS && outs[base][2] == 0xF0);
    hidpad_lights(n, 0); hidpad_lights(n, 0);
    assert(nouts == base + 2 && outs[base + 1][1] == JC1_SUB_LEDS && outs[base + 1][2] == 1);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(led)); base = nouts;
    // the descriptor, but no answer: asked HIDPAD_NIN_TRIES times, then read from report 0x3F
    TestDev *mute = [TestDev new]; mute.name = @"Mute"; mute.entry = 34; mute.elements = nin;
    hidpad_found(NULL, kIOReturnSuccess, NULL, ref(mute)); n = find(mute);
    wait_ms(700); assert(n->tries == HIDPAD_NIN_TRIES && !n->talks && nouts == base + HIDPAD_NIN_TRIES + 1 && !hidpad_rumbles(n));
    assert(outs[nouts - 1][1] == JC1_SUB_LEDS && outs[nouts - 1][2] == 0xF0);   // the unanswered device info does not suppress lights
    hidpad_lights(n, 0); hidpad_lights(n, 0);
    assert(nouts == base + HIDPAD_NIN_TRIES + 2 && outs[nouts - 1][1] == JC1_SUB_LEDS && outs[nouts - 1][2] == 1);
    hidpad_removed(NULL, kIOReturnSuccess, NULL, ref(mute));
    assert(!g_hidpads && !g_hidpads_gc);
    printf("t_pad_hid_mac: passed (%d recounts)\n", changes);
} }
