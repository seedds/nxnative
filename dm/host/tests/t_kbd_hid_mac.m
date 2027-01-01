// Independent physical keyboards (kbd_hid_mac.h): full HID usage -> macOS virtual key code table,
// real-keyboard filtering, per-device open isolation (kIOHIDManagerOptionIndependentDevices),
// multi-keyboard slot joining, modifier handling, and controller-prompt interaction.
#import <Carbon/Carbon.h>
#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../ctrl_prompt.h"
#include "../dm_input.h"
#include "../pad_slots.h"

@interface TestKbdDev : NSObject
@property NSString *name;
@property NSString *transport;
@property id virtualDevice;
@property NSArray *elements;
@property NSNumber *maxInputReportSize;
@property IOReturn refuse;
@property int opened, openCalls, scheduled;
@property IOHIDValueCallback valueCallback;
@property void *valueContext;
@end
@implementation TestKbdDev
@end

@interface TestKbdElem : NSObject
@property uint32_t page, usage;
@property IOHIDElementType type;
@property TestKbdDev *device;
@end
@implementation TestKbdElem
@end

@interface TestKbdVal : NSObject
@property TestKbdElem *element;
@property CFIndex value;
@end
@implementation TestKbdVal
@end

static TestKbdElem *kbd_elem(TestKbdDev *dev, IOHIDElementType type, uint32_t page, uint32_t usage) {
    TestKbdElem *e = [TestKbdElem new];
    e.device = dev; e.type = type; e.page = page; e.usage = usage;
    return e;
}

static IOHIDAccessType g_test_access = kIOHIDAccessTypeGranted;
static int g_test_access_requested;
static IOOptionBits g_test_mgr_opts;
static int g_test_mgr_scheduled;
static IOHIDDeviceCallback g_test_match_cb, g_test_remove_cb;
static void *g_test_match_ctx, *g_test_remove_ctx;
static int g_test_mgr_sentinel;

static IOHIDAccessType test_check_access(IOHIDRequestType t) { (void)t; return g_test_access; }
static bool test_request_access(IOHIDRequestType t) { (void)t; g_test_access_requested++; return false; }
static IOHIDManagerRef test_mgr_create(CFAllocatorRef a, IOOptionBits opts) { (void)a; g_test_mgr_opts = opts; return (IOHIDManagerRef)&g_test_mgr_sentinel; }
static void test_mgr_set_match(IOHIDManagerRef m, CFDictionaryRef d) { (void)m; (void)d; }
static void test_mgr_reg_match(IOHIDManagerRef m, IOHIDDeviceCallback cb, void *ctx) { (void)m; g_test_match_cb = cb; g_test_match_ctx = ctx; }
static void test_mgr_reg_remove(IOHIDManagerRef m, IOHIDDeviceCallback cb, void *ctx) { (void)m; g_test_remove_cb = cb; g_test_remove_ctx = ctx; }
static void test_mgr_schedule(IOHIDManagerRef m, CFRunLoopRef rl, CFStringRef mode) { (void)m; (void)rl; (void)mode; g_test_mgr_scheduled++; }

static CFTypeRef test_dev_prop(IOHIDDeviceRef dev, CFStringRef key) {
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    if (CFEqual(key, CFSTR(kIOHIDProductKey))) return (__bridge CFTypeRef)d.name;
    if (CFEqual(key, CFSTR(kIOHIDTransportKey))) return (__bridge CFTypeRef)d.transport;
    if (CFEqual(key, CFSTR(kIOHIDVirtualHIDevice))) return (__bridge CFTypeRef)d.virtualDevice;
    if (CFEqual(key, CFSTR(kIOHIDMaxInputReportSizeKey))) return (__bridge CFTypeRef)d.maxInputReportSize;
    return NULL;
}
static CFArrayRef test_dev_copy_elems(IOHIDDeviceRef dev, CFDictionaryRef m, IOOptionBits o) CF_RETURNS_RETAINED {
    (void)m; (void)o;
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    return d.elements ? CFBridgingRetain(d.elements) : NULL;
}
static IOReturn test_dev_open(IOHIDDeviceRef dev, IOOptionBits o) {
    (void)o;
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    d.openCalls++;
    if (d.refuse) return d.refuse;
    d.opened++;
    return kIOReturnSuccess;
}
static IOReturn test_dev_close(IOHIDDeviceRef dev, IOOptionBits o) {
    (void)o;
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    assert(d.opened > 0);
    d.opened--;
    return kIOReturnSuccess;
}
static void test_dev_reg_val(IOHIDDeviceRef dev, IOHIDValueCallback cb, void *ctx) {
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    d.valueCallback = cb; d.valueContext = ctx;
}
static void test_dev_sched(IOHIDDeviceRef dev, CFRunLoopRef rl, CFStringRef mode) {
    (void)rl; (void)mode;
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    d.scheduled++;
}
static void test_dev_unsched(IOHIDDeviceRef dev, CFRunLoopRef rl, CFStringRef mode) {
    (void)rl; (void)mode;
    TestKbdDev *d = (__bridge TestKbdDev *)dev;
    assert(d.scheduled > 0);
    d.scheduled--;
}
static IOHIDElementRef test_val_el(IOHIDValueRef v) { return (__bridge IOHIDElementRef)((__bridge TestKbdVal *)v).element; }
static CFIndex test_val_int(IOHIDValueRef v) { return ((__bridge TestKbdVal *)v).value; }
static IOHIDElementType test_el_type(IOHIDElementRef e) { return ((__bridge TestKbdElem *)e).type; }
static uint32_t test_el_page(IOHIDElementRef e) { return ((__bridge TestKbdElem *)e).page; }
static uint32_t test_el_usage(IOHIDElementRef e) { return ((__bridge TestKbdElem *)e).usage; }

#define LOG(...) ((void)0)
#define IOHIDCheckAccess test_check_access
#define IOHIDRequestAccess test_request_access
#define IOHIDManagerCreate test_mgr_create
#define IOHIDManagerSetDeviceMatching test_mgr_set_match
#define IOHIDManagerRegisterDeviceMatchingCallback test_mgr_reg_match
#define IOHIDManagerRegisterDeviceRemovalCallback test_mgr_reg_remove
#define IOHIDManagerScheduleWithRunLoop test_mgr_schedule
#define IOHIDDeviceGetProperty test_dev_prop
#define IOHIDDeviceCopyMatchingElements test_dev_copy_elems
#define IOHIDDeviceOpen test_dev_open
#define IOHIDDeviceClose test_dev_close
#define IOHIDDeviceRegisterInputValueCallback test_dev_reg_val
#define IOHIDDeviceScheduleWithRunLoop test_dev_sched
#define IOHIDDeviceUnscheduleFromRunLoop test_dev_unsched
#define IOHIDValueGetElement test_val_el
#define IOHIDValueGetIntegerValue test_val_int
#define IOHIDElementGetType test_el_type
#define IOHIDElementGetUsagePage test_el_page
#define IOHIDElementGetUsage test_el_usage
#include "../kbd_hid_mac.h"

static pad_slots g_tslots;
static key_map g_tkeys;
static ctrl_prompt g_tcp;
static int g_tcan = 1, g_tact, g_tconfirm, g_tcancel;
static uint64_t g_tbtn[DM_PLAYERS];
static int32_t g_tax[DM_PLAYERS][4];
static int g_tpub_count[DM_PLAYERS];

static int t_reported(void) {
    uint32_t m = pad_slot_mask(&g_tslots) | 1u;
    int n = 0;
    for (int i = 0; i < DM_PLAYERS; i++) n += (m >> i) & 1;
    return n;
}
static int t_slot_of(const void *owner) { return pad_slot_of(&g_tslots, owner); }
static int t_join(const void *owner, const char *name) { return pad_slot_take_lowest(&g_tslots, owner, name); }
static void t_leave(const void *owner, int p) {
    pad_slot_free(&g_tslots, owner);
    g_tbtn[p] = 0; memset(g_tax[p], 0, sizeof g_tax[p]);
}
static int t_can_input(void) { return g_tcan; }
static cp_phase t_prompt_phase(void) { return g_tcp.phase; }
static int t_prompt_poll(void) {
    if (g_tcp.phase == CP_IDLE) return 0;
    int a = 0, b = 0;
    kbd_hid_ab(&a, &b);
    int c = g_tconfirm, x = g_tcancel;
    g_tconfirm = g_tcancel = 0;
    cp_phase was = g_tcp.phase, ph = cp_step(&g_tcp, t_reported(), kbd_hid_waiting(), a, b, c, x);
    if (was == CP_OPEN && ph != CP_OPEN) ph = cp_step(&g_tcp, t_reported(), 0, a, b, 0, 0);
    if (ph == CP_IDLE) { kbd_hid_reread(); return 0; }
    return 1;
}
static void t_prompt_key(int confirm, int cancel) {
    if (cancel) g_tcancel = 1;
    else if (confirm) g_tconfirm = 1;
    t_prompt_poll();
}
static void t_activity(void) { g_tact++; }
static void t_publish(int p, uint64_t btn, int32_t lx, int32_t ly, int32_t rx, int32_t ry) {
    g_tbtn[p] = btn;
    g_tax[p][0] = lx; g_tax[p][1] = ly; g_tax[p][2] = rx; g_tax[p][3] = ry;
    g_tpub_count[p]++;
}

static void send_key(TestKbdDev *dev, uint32_t usage, int down) {
    assert(dev.valueCallback != NULL);
    TestKbdVal *v = [TestKbdVal new];
    v.element = kbd_elem(dev, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, usage);
    v.value = down ? 1 : 0;
    dev.valueCallback(dev.valueContext, kIOReturnSuccess, NULL, (__bridge IOHIDValueRef)v);
}

static void test_usage_table(void) {
    static const struct { uint32_t u; int k; } expect[] = {
        {0x04, kVK_ANSI_A}, {0x05, kVK_ANSI_B}, {0x06, kVK_ANSI_C}, {0x07, kVK_ANSI_D},
        {0x08, kVK_ANSI_E}, {0x09, kVK_ANSI_F}, {0x0A, kVK_ANSI_G}, {0x0B, kVK_ANSI_H},
        {0x0C, kVK_ANSI_I}, {0x0D, kVK_ANSI_J}, {0x0E, kVK_ANSI_K}, {0x0F, kVK_ANSI_L},
        {0x10, kVK_ANSI_M}, {0x11, kVK_ANSI_N}, {0x12, kVK_ANSI_O}, {0x13, kVK_ANSI_P},
        {0x14, kVK_ANSI_Q}, {0x15, kVK_ANSI_R}, {0x16, kVK_ANSI_S}, {0x17, kVK_ANSI_T},
        {0x18, kVK_ANSI_U}, {0x19, kVK_ANSI_V}, {0x1A, kVK_ANSI_W}, {0x1B, kVK_ANSI_X},
        {0x1C, kVK_ANSI_Y}, {0x1D, kVK_ANSI_Z},
        {0x1E, kVK_ANSI_1}, {0x1F, kVK_ANSI_2}, {0x20, kVK_ANSI_3}, {0x21, kVK_ANSI_4},
        {0x22, kVK_ANSI_5}, {0x23, kVK_ANSI_6}, {0x24, kVK_ANSI_7}, {0x25, kVK_ANSI_8},
        {0x26, kVK_ANSI_9}, {0x27, kVK_ANSI_0},
        {0x28, kVK_Return}, {0x29, kVK_Escape}, {0x2A, kVK_Delete}, {0x2B, kVK_Tab},
        {0x2C, kVK_Space}, {0x2D, kVK_ANSI_Minus}, {0x2E, kVK_ANSI_Equal},
        {0x2F, kVK_ANSI_LeftBracket}, {0x30, kVK_ANSI_RightBracket},
        {0x31, kVK_ANSI_Backslash}, {0x32, kVK_ANSI_Backslash},
        {0x33, kVK_ANSI_Semicolon}, {0x34, kVK_ANSI_Quote}, {0x35, kVK_ANSI_Grave},
        {0x36, kVK_ANSI_Comma}, {0x37, kVK_ANSI_Period}, {0x38, kVK_ANSI_Slash},
        {0x3A, kVK_F1}, {0x3B, kVK_F2}, {0x3C, kVK_F3}, {0x3D, kVK_F4},
        {0x3E, kVK_F5}, {0x3F, kVK_F6}, {0x40, kVK_F7}, {0x41, kVK_F8},
        {0x42, kVK_F9}, {0x43, kVK_F10}, {0x44, kVK_F11}, {0x45, kVK_F12},
        {0x4A, kVK_Home}, {0x4B, kVK_PageUp}, {0x4C, kVK_ForwardDelete},
        {0x4D, kVK_End}, {0x4E, kVK_PageDown},
        {0x4F, kVK_RightArrow}, {0x50, kVK_LeftArrow}, {0x51, kVK_DownArrow}, {0x52, kVK_UpArrow},
        {0x53, kVK_ANSI_KeypadClear}, {0x54, kVK_ANSI_KeypadDivide}, {0x55, kVK_ANSI_KeypadMultiply},
        {0x56, kVK_ANSI_KeypadMinus}, {0x57, kVK_ANSI_KeypadPlus}, {0x58, kVK_ANSI_KeypadEnter},
        {0x59, kVK_ANSI_Keypad1}, {0x5A, kVK_ANSI_Keypad2}, {0x5B, kVK_ANSI_Keypad3},
        {0x5C, kVK_ANSI_Keypad4}, {0x5D, kVK_ANSI_Keypad5}, {0x5E, kVK_ANSI_Keypad6},
        {0x5F, kVK_ANSI_Keypad7}, {0x60, kVK_ANSI_Keypad8}, {0x61, kVK_ANSI_Keypad9},
        {0x62, kVK_ANSI_Keypad0}, {0x63, kVK_ANSI_KeypadDecimal},
        {0x64, kVK_ISO_Section}, {0x67, kVK_ANSI_KeypadEquals},
        {0xE0, kVK_Control}, {0xE1, kVK_Shift}, {0xE2, kVK_Option},   // Shift, Control and Option are keys a function can go on; ⌘ (0xE3, 0xE7) is not
        {0xE4, kVK_RightControl}, {0xE5, kVK_RightShift}, {0xE6, kVK_RightOption},
    };
    int seen[256] = {0};
    for (size_t i = 0; i < sizeof expect / sizeof *expect; i++) {
        assert(kbd_hid_usage_to_keycode(expect[i].u) == expect[i].k);
        seen[expect[i].u] = 1;
    }
    for (uint32_t u = 0; u < 256; u++) {
        if (!seen[u]) assert(kbd_hid_usage_to_keycode(u) == -1);
    }
}

int main(void) {
    @autoreleasepool {
        test_usage_table();

        // Real physical keyboard vs virtual / empty auxiliary HID nodes
        assert(kbd_hid_is_real_props(1, 1, 8) == 0);
        assert(kbd_hid_is_real_props(0, 1, 0) == 1);
        assert(kbd_hid_is_real_props(0, 0, 0) == 0);
        assert(kbd_hid_is_real_props(0, 0, 8) == 1);

        // Join helper: any mapped key press joins; key-up or empty state does not
        assert(kbd_hid_should_join(0, 1u) == 0);
        assert(kbd_hid_should_join(1, 0u) == 0);
        assert(kbd_hid_should_join(1, 1u << 6) == 1);      // L button
        assert(kbd_hid_should_join(1, 1u << IM_LUP) == 1); // W left stick

        key_map_default(&g_tkeys);
        static const kbd_hid_front kf = {
            t_slot_of, t_join, t_leave, t_can_input,
            t_prompt_phase, t_prompt_poll, t_prompt_key,
            t_activity, t_publish, &g_tkeys,
        };

        // Without Input Monitoring: requests access and declines cleanly (Separate fallback)
        g_test_access = kIOHIDAccessTypeDenied;
        assert(kbd_hid_start(&kf) == 0);
        assert(g_test_access_requested == 1);
        assert(kbd_hid_active() == 0);

        // With Input Monitoring: creates manager with kIOHIDManagerOptionIndependentDevices
        g_test_access = kIOHIDAccessTypeGranted;
        assert(kbd_hid_start(&kf) == 1);
        assert(kbd_hid_active() == 1);
        assert(g_test_mgr_opts == kIOHIDManagerOptionIndependentDevices);
        assert(g_test_mgr_scheduled == 1);

        // Virtual keyboard, virtual-property keyboard, and empty auxiliary node are rejected without opening
        TestKbdDev *virt1 = [TestKbdDev new];
        virt1.name = @"Virtual"; virt1.transport = @"Virtual";
        virt1.elements = @[kbd_elem(virt1, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, 0x04)];
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)virt1);
        assert(virt1.openCalls == 0);

        TestKbdDev *virt2 = [TestKbdDev new];
        virt2.name = @"Synthetic"; virt2.virtualDevice = @YES;
        virt2.elements = @[kbd_elem(virt2, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, 0x04)];
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)virt2);
        assert(virt2.openCalls == 0);

        TestKbdDev *aux = [TestKbdDev new];
        aux.name = @"Aux"; aux.elements = @[]; aux.maxInputReportSize = @0;
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)aux);
        assert(aux.openCalls == 0);

        // Seized / refused keyboard fails only itself; real keyboards alongside it still open and work
        TestKbdDev *seized = [TestKbdDev new];
        seized.name = @"Seized"; seized.refuse = kIOReturnExclusiveAccess;
        seized.elements = @[kbd_elem(seized, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, 0x04)];
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)seized);
        assert(seized.openCalls == 1 && seized.opened == 0 && seized.scheduled == 0);

        TestKbdDev *kb1 = [TestKbdDev new];
        kb1.name = @"Built-in";
        kb1.elements = @[kbd_elem(kb1, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, 0x04)];
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)kb1);
        assert(kb1.opened == 1 && kb1.scheduled == 1);

        TestKbdDev *kb2 = [TestKbdDev new];
        kb2.name = @"Bluetooth"; kb2.maxInputReportSize = @8;   // report-size fallback when elements is NULL
        g_test_match_cb(g_test_match_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)kb2);
        assert(kb2.opened == 1 && kb2.scheduled == 1);
        assert(kbd_hid_waiting() == 2);

        // Non-success callback status is ignored
        TestKbdVal *badv = [TestKbdVal new];
        badv.element = kbd_elem(kb1, kIOHIDElementTypeInput_Button, kHIDPage_KeyboardOrKeypad, 0x0D);
        badv.value = 1;
        kb1.valueCallback(kb1.valueContext, kIOReturnError, NULL, (__bridge IOHIDValueRef)badv);
        assert(kbd_hid_waiting() == 2);

        // Command shortcuts do not join or leak to the game
        send_key(kb1, 0xE3, 1);   // Left Command down
        send_key(kb1, 0x14, 1);   // Q down (⌘Q)
        send_key(kb1, 0x14, 0);
        send_key(kb1, 0xE3, 0);
        assert(kbd_hid_waiting() == 2 && g_tbtn[0] == 0);

        // kb2 joins first on non-A mapped key Q (L button) -> player 1 (slot 0)
        send_key(kb2, 0x14, 1);
        assert(kbd_hid_waiting() == 1);
        assert(g_tbtn[0] == DM_BTN_L);
        send_key(kb2, 0x14, 0);
        assert(g_tbtn[0] == 0);

        // Shift + Right arrow drives right stick on kb2 (slot 0)
        send_key(kb2, 0xE1, 1);   // Left Shift
        send_key(kb2, 0x4F, 1);   // Right Arrow -> RRight
        assert(g_tax[0][2] == DM_STICK_MAX && g_tbtn[0] == 0);
        send_key(kb2, 0x4F, 0);
        send_key(kb2, 0xE1, 0);
        assert(g_tax[0][2] == 0);

        // A modifier key with a function: right Option holds ZR, and Shift with a function still turns the arrows into the right stick
        key_map_parse(&g_tkeys, "ZR=61,ZL=56");
        send_key(kb2, 0xE6, 1);   // Right Option -> ZR
        assert(g_tbtn[0] == DM_BTN_ZR);
        send_key(kb2, 0xE1, 1);   // Left Shift -> ZL, and Shift
        send_key(kb2, 0x4F, 1);   // Right Arrow -> RRight
        assert(g_tbtn[0] == (DM_BTN_ZR | DM_BTN_ZL) && g_tax[0][2] == DM_STICK_MAX);
        send_key(kb2, 0x4F, 0);
        send_key(kb2, 0xE1, 0);
        send_key(kb2, 0xE6, 0);
        assert(g_tbtn[0] == 0 && g_tax[0][2] == 0);
        // Bound Shift pressed while Command is held does not leak ZL to the game
        send_key(kb2, 0xE3, 1);   // Left Command down
        send_key(kb2, 0xE1, 1);   // Left Shift down (⌘⇧...)
        assert(g_tbtn[0] == 0);
        send_key(kb2, 0xE1, 0);
        send_key(kb2, 0xE3, 0);
        assert(g_tbtn[0] == 0);
        key_map_default(&g_tkeys);

        // Controller prompt: kb2 holds W before prompt opens -> kbd_hid_release clears it
        send_key(kb2, 0x1A, 1);   // W -> LUp
        assert(g_tax[0][1] == DM_STICK_MAX);
        kbd_hid_release();
        assert(g_tax[0][1] == 0);

        // Prompt asks for 2 players (kb2 is P1, kb1 still waiting)
        int a0 = 0, b0 = 0; kbd_hid_ab(&a0, &b0);
        cp_open(&g_tcp, 2, 4, t_reported(), a0, b0);
        assert(g_tcp.phase == CP_OPEN);

        // Return on unjoined kb1 when joined < min: does NOT join kb1 and does NOT leak Plus
        int pubs_before = g_tpub_count[0] + g_tpub_count[1];
        send_key(kb1, 0x28, 1);   // Return
        send_key(kb1, 0x28, 0);
        assert(kbd_hid_waiting() == 1 && g_tcp.phase == CP_OPEN);
        assert(g_tpub_count[0] + g_tpub_count[1] == pubs_before);

        // W held on already-joined kb2 while prompt is open does NOT publish during CP_OPEN
        send_key(kb2, 0x1A, 1);
        assert(g_tax[0][1] == 0);

        // kb1 joins on J (A) during CP_OPEN; joined reaches 2 and waiting becomes 0 -> CP_SETTLE until J released
        send_key(kb1, 0x0D, 1);   // J (A)
        assert(kbd_hid_waiting() == 0);
        assert(g_tcp.phase == CP_SETTLE && g_tcp.ok == 1);
        assert(g_tbtn[1] == 0);   // J did not leak to game while settling
        send_key(kb1, 0x0D, 0);   // release J -> CP_IDLE, kbd_hid_reread publishes held W on kb2
        assert(g_tcp.phase == CP_IDLE);
        assert(g_tbtn[1] == 0);
        assert(g_tax[0][1] == DM_STICK_MAX);
        send_key(kb2, 0x1A, 0);
        assert(g_tax[0][1] == 0);

        // Prompt open with Return on already-joined kb2 when joined >= min: confirms cleanly without leaking Plus
        cp_open(&g_tcp, 2, 4, t_reported(), 0, 0);
        send_key(kb2, 0x28, 1);   // Return -> confirms and closes to CP_IDLE
        assert(g_tcp.phase == CP_IDLE && g_tcp.ok == 1);
        assert(g_tbtn[0] == 0);   // Plus did NOT leak
        send_key(kb2, 0x28, 0);
        assert(g_tbtn[0] == 0);

        // Prompt open with Escape cancels without leaking
        cp_open(&g_tcp, 2, 4, t_reported(), 0, 0);
        send_key(kb1, 0x29, 1);   // Escape
        assert(g_tcp.phase == CP_IDLE && g_tcp.ok == 0);
        send_key(kb1, 0x29, 0);

        // can_input == 0 drops events
        g_tcan = 0;
        send_key(kb1, 0x0D, 1);
        assert(g_tbtn[1] == 0);
        g_tcan = 1;

        // In-focus reassign (⌘⇧P): kbd_hid_release_keys(0) clears held keys without wiping live Command/Shift modifiers
        send_key(kb2, 0x1A, 1);   // kb2 holds W
        assert(g_tax[0][1] == DM_STICK_MAX);
        send_key(kb1, 0xE3, 1);   // kb1 holds Left Command + Left Shift for ⌘⇧P
        send_key(kb1, 0xE1, 1);
        kbd_hid_release_keys(0);
        pad_slots_reset(&g_tslots);
        assert(g_tax[0][1] == 0 && kbd_hid_waiting() == 2);
        send_key(kb1, 0x0A, 1);   // mapped key G while ⌘ is still held (e.g. follow-up ⌘⇧G): must not join or leak
        send_key(kb1, 0x0A, 0);
        assert(kbd_hid_waiting() == 2 && g_tbtn[0] == 0);
        send_key(kb1, 0xE1, 0);
        send_key(kb1, 0xE3, 0);
        send_key(kb2, 0x1A, 0);
        send_key(kb1, 0x0D, 1);   // kb1 now joins as player 1 (swapped with kb2)
        assert(kbd_hid_waiting() == 1 && g_tbtn[0] == DM_BTN_A);
        send_key(kb1, 0x0D, 0);
        send_key(kb2, 0x14, 1);   // kb2 joins as player 2
        assert(kbd_hid_waiting() == 0 && g_tbtn[1] == DM_BTN_L);
        send_key(kb2, 0x14, 0);

        // Disconnecting kb1 cleanly unschedules, closes, frees slot 0, and zeroes output
        send_key(kb1, 0x0D, 1);
        assert(g_tbtn[0] == DM_BTN_A);
        g_test_remove_cb(g_test_remove_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)kb1);
        assert(kb1.opened == 0 && kb1.scheduled == 0 && kb1.valueCallback == NULL);
        assert(g_tbtn[0] == 0);
        assert(pad_slot_mask(&g_tslots) == 2u);

        g_test_remove_cb(g_test_remove_ctx, kIOReturnSuccess, NULL, (__bridge IOHIDDeviceRef)kb2);
        assert(kb2.opened == 0 && kb2.scheduled == 0 && kb2.valueCallback == NULL);
        assert(pad_slot_mask(&g_tslots) == 0u);
    }
    printf("t_kbd_hid_mac: ok\n");
    return 0;
}
