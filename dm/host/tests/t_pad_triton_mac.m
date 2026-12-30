// Steam Controller (2026) devices (pad_triton_mac.h) with fake IOKit entries and fake GameController controllers: Input Monitoring refused costs a red line and one
// request for it, opens nothing and leaves the controller to GameController; Steam holding it and a refused open leave it alone too; a device without the state report is
// not opened; the one with it is opened exclusively, gets its settings, becomes a controller at its first report (a Puck port at its connect event) and stops at its
// disconnect event; GameController's controller of it is left unread only while it is read here, and pad_hid_mac.h leaves its sibling interfaces alone; rumble goes out
// while it lasts, then three silent reports; removal closes the device after its queued writes. The Home quit prompt closes when the last one goes: an empty Puck port
// does not answer it, and GameController's controller of it does not count before tripad_detach has run.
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
#include "../home_quit.h"
#include "../pad_triton.h"
#include "../pad_slots.h"

@interface TestDev : NSObject
@property int vid, pid, iface; @property uint64_t entry; @property NSString *name, *unique;
@property uint8_t *buffer; @property IOHIDReportCallback callback; @property void *context;
@property BOOL denied, steam; @property IOReturn refuse; @property int stateBytes;   // denied: no elements (Input Monitoring); stateBytes: the descriptor's 0x42 report
@property int opened, scheduled;
@end
@implementation TestDev
@end
@interface TestElem : NSObject
@property uint32_t report, size, count;
@end
@implementation TestElem
@end
@interface TestGC : NSObject
@property NSString *vendorName;
@end
@implementation TestGC
@end

static CFTypeRef test_property(IOHIDDeviceRef device, CFStringRef key) {
    TestDev *d = (__bridge id)device;
    if (CFEqual(key, CFSTR(kIOHIDGCSyntheticDeviceKey))) return NULL;
    if (CFEqual(key, CFSTR(kIOHIDProductKey))) return (__bridge CFTypeRef)(d.name ?: @"Steam Controller");
    if (CFEqual(key, CFSTR(kIOHIDVendorIDKey))) return (__bridge CFTypeRef)@(d.vid);
    if (CFEqual(key, CFSTR(kIOHIDProductIDKey))) return (__bridge CFTypeRef)@(d.pid);
    if (CFEqual(key, CFSTR(kIOHIDPhysicalDeviceUniqueIDKey))) return (__bridge CFTypeRef)d.unique;
    return NULL;
}
static void test_report_cb(IOHIDDeviceRef device, uint8_t *buffer, CFIndex len, IOHIDReportCallback callback, void *ctx) {
    TestDev *d = (__bridge id)device; assert(len >= TRITON_STATE_LEN || !callback);
    d.buffer = buffer; d.callback = callback; d.context = ctx;
}
static CFArrayRef test_elements(IOHIDDeviceRef device, CFDictionaryRef match, IOOptionBits o) {
    (void)match; (void)o; TestDev *d = (__bridge id)device;
    if (d.denied) return NULL;
    TestElem *e = [TestElem new]; e.report = 0x42; e.size = 8; e.count = (uint32_t)d.stateBytes;
    return CFBridgingRetain(@[e]);
}
static IOHIDElementType test_el_type(IOHIDElementRef e) { (void)e; return kIOHIDElementTypeInput_Misc; }
static uint32_t test_el_report(IOHIDElementRef e) { return ((__bridge TestElem *)e).report; }
static uint32_t test_el_size(IOHIDElementRef e) { return ((__bridge TestElem *)e).size; }
static uint32_t test_el_count(IOHIDElementRef e) { return ((__bridge TestElem *)e).count; }
static NSMutableDictionary<NSNumber *, TestDev *> *g_entries;   // the registry: entry -> device
static io_service_t test_service(IOHIDDeviceRef device) { return (io_service_t)((__bridge TestDev *)device).entry; }
static kern_return_t test_entry_id(io_registry_entry_t e, uint64_t *id) { *id = e; return KERN_SUCCESS; }
static CFTypeRef test_search(io_registry_entry_t e, const io_name_t plane, CFStringRef key, CFAllocatorRef a, IOOptionBits o) {
    (void)plane; (void)a; (void)o; assert(CFEqual(key, CFSTR("bInterfaceNumber")));
    TestDev *d = g_entries[@(e)]; return d && d.iface >= 0 ? CFBridgingRetain(@(d.iface)) : NULL;
}
static kern_return_t test_retain(io_object_t o) { (void)o; return KERN_SUCCESS; }
static kern_return_t test_release(io_object_t o) { (void)o; return KERN_SUCCESS; }
static boolean_t test_conforms(io_object_t o, const io_name_t c) { (void)o; (void)c; return 0; }   // no USB ancestor: grouped by the physical device ID
static kern_return_t test_parent(io_registry_entry_t e, const io_name_t plane, io_registry_entry_t *p) { (void)e; (void)plane; *p = IO_OBJECT_NULL; return KERN_FAILURE; }
static int seized;   // exclusive opens
static IOReturn test_open(IOHIDDeviceRef device, IOOptionBits o) {
    TestDev *d = (__bridge id)device; assert(o == kIOHIDOptionsTypeSeizeDevice);
    if (d.refuse) return d.refuse;
    assert(!d.opened && !d.scheduled); d.opened++; seized++; return kIOReturnSuccess;
}
static IOReturn test_close(IOHIDDeviceRef device, IOOptionBits o) {
    TestDev *d = (__bridge id)device; assert(o == kIOHIDOptionsTypeNone && d.opened == 1 && d.scheduled == 0);
    d.opened--; return kIOReturnSuccess;
}
static void test_schedule(IOHIDDeviceRef device, CFRunLoopRef rl, CFStringRef mode) {
    TestDev *d = (__bridge id)device; assert(rl == CFRunLoopGetMain() && CFEqual(mode, kCFRunLoopCommonModes) && d.opened == 1 && !d.scheduled); d.scheduled++;
}
static void test_unschedule(IOHIDDeviceRef device, CFRunLoopRef rl, CFStringRef mode) {
    TestDev *d = (__bridge id)device; assert(rl == CFRunLoopGetMain() && CFEqual(mode, kCFRunLoopCommonModes) && d.scheduled == 1); d.scheduled--;
}
static uint8_t feats[64][TRITON_CMD_LEN]; static int nfeats;
static uint8_t rumbles[64][TRITON_RUMBLE_LEN]; static int nrumbles;
static IOReturn test_set_report(IOHIDDeviceRef device, IOHIDReportType t, CFIndex rid, const uint8_t *r, CFIndex n) {
    TestDev *d = (__bridge id)device; assert(d.opened == 1);   // never after IOHIDDeviceClose
    if (t == kIOHIDReportTypeFeature) { assert(rid == 1 && n == TRITON_CMD_LEN && nfeats < 64); memcpy(feats[nfeats++], r, TRITON_CMD_LEN); return kIOReturnSuccess; }
    assert(t == kIOHIDReportTypeOutput && rid == 0x80 && n == TRITON_RUMBLE_LEN && nrumbles < 64); memcpy(rumbles[nrumbles++], r, TRITON_RUMBLE_LEN); return kIOReturnSuccess;
}
static IOHIDAccessType g_access = kIOHIDAccessTypeDenied;
static IOHIDAccessType test_access(IOHIDRequestType t) { assert(t == kIOHIDRequestTypeListenEvent); return g_access; }
static _Atomic int requests;
static bool test_request(IOHIDRequestType t) { assert(t == kIOHIDRequestTypeListenEvent); requests++; return false; }
static int steam_running;
static int test_steam_held(IOHIDDeviceRef d) { (void)d; return steam_running; }
static uint64_t tick = 1000000000;
uint64_t now_ns(void) { return tick += 1000000; }
static int (*g_hidpad_triton)(IOHIDDeviceRef);   // pad_hid_mac.h's
#define LOG(...) (printf(__VA_ARGS__), putchar('\n'))
#define IOHIDDeviceGetProperty test_property
#define IOHIDDeviceRegisterInputReportCallback test_report_cb
#define IOHIDDeviceCopyMatchingElements test_elements
#define IOHIDElementGetType test_el_type
#define IOHIDElementGetReportID test_el_report
#define IOHIDElementGetReportSize test_el_size
#define IOHIDElementGetReportCount test_el_count
#define IOHIDDeviceGetService test_service
#define IORegistryEntryGetRegistryEntryID test_entry_id
#define IORegistryEntrySearchCFProperty test_search
#define IOObjectRetain test_retain
#define IOObjectRelease test_release
#define IOObjectConformsTo test_conforms
#define IORegistryEntryGetParentEntry test_parent
#define IOHIDDeviceOpen test_open
#define IOHIDDeviceClose test_close
#define IOHIDDeviceScheduleWithRunLoop test_schedule
#define IOHIDDeviceUnscheduleFromRunLoop test_unschedule
#define IOHIDDeviceSetReport test_set_report
#define IOHIDCheckAccess test_access
#define IOHIDRequestAccess test_request
#define HIDPAD_STEAM_HELD test_steam_held
#define GCController TestGC
#include "../pad_triton_mac.h"

// front_mac.m's side
static int attached, detached, reads, motions, changes, player = -1;
static uint64_t buttons;
static int tripad_player(const triton_pad *d) { (void)d; return player; }
// The Home quit prompt (home_quit.h), polled when one goes as front_mac.m's tripad_detach does. gc_read: GameController may still list the controller then, and it counts
// again once triton_models_changed gives it back
static home_quit prompt; static int closed, gc_read;
static void prompt_poll(void) { closed += hq_unanswered(&prompt, triton_any() || gc_read); }
static pad_slots slots; static int triton_slot;
static void tripad_attach(triton_pad *d) { attached++; player = 0; triton_slot = pad_slot_take(&slots, d, d->name); }
static void tripad_detach(triton_pad *d) { assert(!d->live); detached++; player = -1; pad_slot_free(&slots, d); prompt_poll(); }
static void tripad_read(triton_pad *d) { reads++; buttons = d->st.buttons; }
static void tripad_motion(triton_pad *d, const float acc[3], const float rot[3], uint64_t ns) { (void)d; (void)acc; (void)rot; (void)ns; motions++; }
// GameController's controller of it, a player since it connected: as pads_changed, its slot is freed while it is left unread and taken again when it is given back
static TestGC *g_gc;
static void triton_models_changed(void) {
    changes++; gc_read = !triton_any();
    if (!g_gc) return;
    if (triton_gc_unread((GCController *)g_gc)) pad_slot_free(&slots, (__bridge const void *)g_gc);
    else pad_slot_take(&slots, (__bridge const void *)g_gc, g_gc.vendorName.UTF8String);
}
static int cleared;
void dm_motion_clear_hid(int p) { assert(p == 0); cleared++; }
static void drain(void) { dispatch_sync(g_tri_out, ^{}); }

static TestDev *dev(int pid, int iface, NSString *unique, int bytes) {
    static uint64_t next = 100;
    TestDev *d = [TestDev new]; d.vid = TRITON_VID; d.pid = pid; d.iface = iface; d.unique = unique; d.stateBytes = bytes; d.entry = next++;
    g_entries[@(d.entry)] = d; return d;
}
static void found(TestDev *d) { triton_found(NULL, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)d); }
static void deliver(TestDev *d, const uint8_t *r, size_t n) { memcpy(d.buffer, r, n); d.callback(d.context, kIOReturnSuccess, NULL, kIOHIDReportTypeInput, r[0], d.buffer, (CFIndex)n); }
static void state(TestDev *d, uint32_t b) { uint8_t r[TRITON_STATE_LEN] = {0x42}; r[2] = (uint8_t)b; r[3] = (uint8_t)(b >> 8); r[4] = (uint8_t)(b >> 16); deliver(d, r, sizeof r); }

int main(void) {
    @autoreleasepool {
        g_entries = [NSMutableDictionary dictionary];
        g_tri_out = dispatch_queue_create("t.triton.out", DISPATCH_QUEUE_SERIAL);
        g_hidpad_triton = triton_claims;

        // Input Monitoring refused: macOS lists no elements. One red line and one request for all such devices; nothing opened, no pad, GameController keeps it
        TestDev *denied = dev(TRITON_PID_BT, -1, @"bt-a", TRITON_STATE_LEN - 1); denied.denied = YES;
        TestDev *denied_b = dev(TRITON_PID_BT, -1, @"bt-b", TRITON_STATE_LEN - 1); denied_b.denied = YES;
        found(denied); found(denied_b);
        for (int i = 0; i < 200 && !requests; i++) usleep(5000);
        assert(requests == 1 && g_tri_access_said && !seized && !g_tripads && !denied.opened);
        // Already granted (yet refused): the line, no request
        g_tri_access_said = 0; g_access = kIOHIDAccessTypeGranted; TestDev *denied2 = dev(TRITON_PID_USB, 0, nil, TRITON_STATE_LEN - 1); denied2.denied = YES;
        found(denied2); usleep(20000); assert(requests == 1 && g_tri_access_said);
        // The open refused for the permission: the same path; another refusal: nothing opened either
        g_tri_access_said = 0; g_access = kIOHIDAccessTypeDenied;
        TestDev *refused = dev(TRITON_PID_USB, 0, nil, TRITON_STATE_LEN - 1); refused.refuse = kIOReturnNotPermitted;
        found(refused); for (int i = 0; i < 200 && requests < 2; i++) usleep(5000);
        assert(requests == 2 && !g_tripads);
        TestDev *busy = dev(TRITON_PID_USB, 0, nil, TRITON_STATE_LEN - 1); busy.refuse = kIOReturnExclusiveAccess; found(busy); assert(!g_tripads && !seized);
        // Steam holds it: left alone, not even opened
        steam_running = 1; found(dev(TRITON_PID_USB, 0, nil, TRITON_STATE_LEN - 1)); assert(!g_tripads && !seized); steam_running = 0;
        // Steam Input sends it (SDL_GAMECONTROLLER_IGNORE_DEVICES), Steam not holding it yet: left alone, by pad_hid_mac.h too; another controller listed changes nothing
        setenv("SDL_GAMECONTROLLER_IGNORE_DEVICES", "0x045e/0x028e,0x28de/0x1302", 1);
        TestDev *listed = dev(TRITON_PID_USB, 0, nil, TRITON_STATE_LEN - 1);
        found(listed); assert(!g_tripads && !seized && triton_claims((__bridge IOHIDDeviceRef)listed));
        setenv("SDL_GAMECONTROLLER_IGNORE_DEVICES", "0x045e/0x028e", 1); assert(!triton_claims((__bridge IOHIDDeviceRef)listed));
        unsetenv("SDL_GAMECONTROLLER_IGNORE_DEVICES");
        // Not its controller interface (a Puck's interface 1), and a sibling without the state report: not opened
        found(dev(TRITON_PID_PUCK, 1, nil, TRITON_STATE_LEN - 1));
        found(dev(TRITON_PID_BT, -1, @"bt-c", 16));
        assert(!g_tripads && !seized);

        // A controller over Bluetooth: opened exclusively and scheduled, its settings sent; a controller from its first report
        TestGC *gc = [TestGC new]; gc.vendorName = @"Steam Controller";
        assert(!triton_gc_unread((GCController *)gc));
        g_gc = gc; assert(pad_slot_take(&slots, (__bridge const void *)gc, "Steam Controller") == 0);   // GameController listed it first: player 1
        TestDev *bt = dev(TRITON_PID_BT, -1, @"bt-d", TRITON_STATE_LEN - 1);
        found(bt); drain();
        assert(seized == 1 && bt.opened == 1 && bt.scheduled == 1 && g_tripads && !g_tripads->live && nfeats == 2);
        assert(feats[0][1] == 0x87 && feats[0][3] == 9 && feats[1][3] == 48 && feats[1][4] == 0x18);
        found(bt); assert(seized == 1);   // matched again: nothing more
        state(bt, 1u << TRITON_B_EAST); drain();
        assert(attached == 1 && reads == 1 && buttons == DM_BTN_A && motions == 1 && g_tripads->live && changes == 1 && nfeats == 4);
        assert(triton_slot == 0 && pad_slot_mask(&slots) == 1);   // it takes that player over, alone
        // GameController's controller of it is unread now; pad_hid_mac.h leaves its other interfaces alone (same physical device), not another controller's
        assert(triton_gc_unread((GCController *)gc));
        TestGC *other = [TestGC new]; other.vendorName = @"Xbox Wireless Controller"; assert(!triton_gc_unread((GCController *)other));
        TestDev *sibling = dev(TRITON_PID_BT, -1, @"bt-d", 0), *elsewhere = dev(TRITON_PID_BT, -1, @"bt-e", 0), *xbox = dev(0x0500, -1, @"bt-d", 0); xbox.vid = 0x045E;
        assert(triton_claims((__bridge IOHIDDeviceRef)sibling) && !triton_claims((__bridge IOHIDDeviceRef)elsewhere) && !triton_claims((__bridge IOHIDDeviceRef)xbox));
        // Reports that are not its state do nothing
        uint8_t junk[8] = {0x43}; deliver(bt, junk, sizeof junk); assert(reads == 1);

        // Rumble: out every tick while it lasts, then three silent reports, then nothing
        dm_haptic_state hs = {0}; hs.player = 0; hs.motor[0].amplitude_low = 1; hs.motor[1].amplitude_high = 0.5f; dm_triton_rumble(&hs);
        triton_rumble_tick(); triton_rumble_tick(); drain();
        assert(nrumbles == 2 && rumbles[1][0] == 0x80 && rumbles[1][4] == 0xFF && rumbles[1][5] == 0xFF && rumbles[1][8] == 0x80);
        hs.motor[0].amplitude_low = 0; hs.motor[1].amplitude_high = 0; dm_triton_rumble(&hs);
        for (int i = 0; i < 6; i++) triton_rumble_tick();
        drain(); assert(nrumbles == 5 && !rumbles[4][5] && !rumbles[4][8]);
        // Its player lost mid-buzz (Reassign Players): the three silent reports still go out, then nothing
        hs.motor[0].amplitude_low = 1; dm_triton_rumble(&hs); triton_rumble_tick(); player = -1;
        for (int i = 0; i < 6; i++) triton_rumble_tick();
        drain(); assert(nrumbles == 9 && rumbles[5][5] == 0xFF); for (int i = 6; i < 9; i++) assert(!rumbles[i][4] && !rumbles[i][5] && !rumbles[i][7] && !rumbles[i][8]);
        player = 0; triton_rumble_clear_all(); triton_rumble_tick(); drain(); assert(nrumbles == 9);
        // Out of focus: no more motion
        triton_active(0); assert(cleared == 1); state(bt, 0); assert(motions == 1 && reads == 2); triton_active(1);

        // Removed: no longer a controller, closed after its writes, GameController's controller read again
        prompt.phase = HQ_PROMPT;
        triton_removed(NULL, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)bt);
        assert(closed == 1 && detached == 1 && !g_tripads && !bt.opened && !bt.scheduled && !bt.callback && !triton_gc_unread((GCController *)gc));
        assert(pad_slot_of(&slots, (__bridge const void *)gc) == 0); g_gc = nil;   // given back, the same player

        // A Puck port: opened, no controller until it connects; its disconnect event makes it no controller, the device staying open
        TestDev *puck = dev(TRITON_PID_PUCK, 3, nil, TRITON_STATE_LEN - 1);
        found(puck); assert(seized == 2 && g_tripads && !g_tripads->live && attached == 1);
        gc_read = 0; prompt.phase = HQ_PROMPT; prompt_poll(); assert(closed == 2); prompt.phase = HQ_PROMPT;   // the empty port cannot answer the Home quit prompt
        uint8_t ev[2] = {0x79, 2}; deliver(puck, ev, 2); assert(attached == 2 && g_tripads->live && reads == 2);
        state(puck, 1u << TRITON_B_SOUTH); assert(reads == 3 && buttons == DM_BTN_B); prompt_poll(); assert(closed == 2);
        ev[1] = 1; deliver(puck, ev, 2); assert(closed == 3 && detached == 2 && !g_tripads->live && puck.opened == 1);
        triton_removed(NULL, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)puck); assert(detached == 2 && !puck.opened);
    }
    printf("t_pad_triton_mac: ok\n");
    return 0;
}
