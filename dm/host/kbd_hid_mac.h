// Independent physical keyboards on macOS via IOKit HID (DM_KBD_PLAYER=each, Mac only).
// AppKit merges every keyboard into one NSEvent stream; opening IOHIDManager keeps each real physical
// keyboard as its own device so each claims a player slot (pad_slots.h) alongside controllers.
#pragma once
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>
#include <stdlib.h>
#include <string.h>
#include "dm_input.h"
#include "input_map.h"

typedef struct {
    int (*slot_of)(const void *owner);
    int (*join)(const void *owner, const char *name);
    void (*leave)(const void *owner, int p);
    int (*can_input)(void);
    int (*prompt_open)(void);
    int (*prompt_poll)(void);
    void (*on_activity)(void);
    void (*publish)(int p, uint64_t btn, int32_t lx, int32_t ly, int32_t rx, int32_t ry);
    const key_map *keys;
} kbd_hid_front;

typedef struct kbd_hid_dev {
    IOHIDDeviceRef dev;
    key_state st;
    int shift_left, shift_right, cmd_left, cmd_right;
    char name[64];
    struct kbd_hid_dev *next;
} kbd_hid_dev;

static IOHIDManagerRef g_kbd_hid_mgr;
static kbd_hid_dev *g_kbd_hid_devs;
static kbd_hid_front g_kbd_front;

// USB HID Keyboard/Keypad usage (Page 0x07) -> macOS virtual key code (0..127), or -1 if unmapped.
static inline int kbd_hid_usage_to_keycode(uint32_t usage) {
    static const int8_t alpha[26] = {
        0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
        45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
    };
    static const int8_t digit[10] = {18, 19, 20, 21, 23, 22, 26, 28, 25, 29};
    static const int8_t sym[17] = {36, 53, 51, 48, 49, 27, 24, 33, 30, 42, 42, 41, 39, 50, 43, 47, 44};
    static const int8_t fkey[12] = {122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111};
    static const int8_t pad[10] = {83, 84, 85, 86, 87, 88, 89, 91, 92, 82};
    if (usage >= 0x04 && usage <= 0x1D) return alpha[usage - 0x04];
    if (usage >= 0x1E && usage <= 0x27) return digit[usage - 0x1E];
    if (usage >= 0x28 && usage <= 0x38) return sym[usage - 0x28];
    if (usage >= 0x3A && usage <= 0x45) return fkey[usage - 0x3A];
    if (usage == 0x4F) return 124;
    if (usage == 0x50) return 123;
    if (usage == 0x51) return 125;
    if (usage == 0x52) return 126;
    if (usage == 0x58) return 76;
    if (usage >= 0x59 && usage <= 0x62) return pad[usage - 0x59];
    return -1;
}

// Reject virtual keyboards and empty auxiliary HID nodes (both internal and Bluetooth keyboards expose
// auxiliary Keyboard nodes with zero input elements and MaxInputReportSize == 0).
static inline int kbd_hid_is_real_props(int is_virtual_transport, int has_usage7_input, int max_input_report_size) {
    if (is_virtual_transport) return 0;
    return has_usage7_input || max_input_report_size > 0;
}

// Outside the controller prompt, a keyboard claims a player slot on Confirm (A); while the prompt is open, any mapped key joins.
static inline int kbd_hid_should_join(int down, uint64_t buttons, int prompt_open) {
    return down && (prompt_open ? 1 : !!(buttons & DM_BTN_A));
}

static int kbd_hid_device_is_real(IOHIDDeviceRef dev) {
    if (!dev) return 0;
    CFTypeRef tr = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey));
    if (tr && CFGetTypeID(tr) == CFStringGetTypeID() && CFEqual((CFStringRef)tr, CFSTR("Virtual"))) return 0;
    int has_u7 = 0, max_rep = 0;
    CFArrayRef elems = IOHIDDeviceCopyMatchingElements(dev, NULL, kIOHIDOptionsTypeNone);
    if (elems) {
        CFIndex n = CFArrayGetCount(elems);
        for (CFIndex i = 0; i < n; i++) {
            IOHIDElementRef el = (IOHIDElementRef)CFArrayGetValueAtIndex(elems, i);
            IOHIDElementType t = IOHIDElementGetType(el);
            if (t >= kIOHIDElementTypeInput_Misc && t <= kIOHIDElementTypeInput_ScanCodes &&
                IOHIDElementGetUsagePage(el) == kHIDPage_KeyboardOrKeypad) {
                has_u7 = 1; break;
            }
        }
        CFRelease(elems);
        if (has_u7) return kbd_hid_is_real_props(0, 1, 0);
    } else {
        CFTypeRef mr = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDMaxInputReportSizeKey));
        if (mr && CFGetTypeID(mr) == CFNumberGetTypeID()) CFNumberGetValue((CFNumberRef)mr, kCFNumberIntType, &max_rep);
    }
    return kbd_hid_is_real_props(0, has_u7, max_rep);
}

static kbd_hid_dev *kbd_hid_find(IOHIDDeviceRef dev) {
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) if (d->dev == dev) return d;
    return NULL;
}

static void kbd_hid_add(IOHIDDeviceRef dev) {
    if (kbd_hid_find(dev) || !kbd_hid_device_is_real(dev)) return;
    kbd_hid_dev *d = calloc(1, sizeof *d);
    if (!d) return;
    d->dev = dev;
    CFTypeRef prod = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDProductKey));
    if (!prod || CFGetTypeID(prod) != CFStringGetTypeID() ||
        !CFStringGetCString((CFStringRef)prod, d->name, sizeof d->name, kCFStringEncodingUTF8) || !d->name[0])
        snprintf(d->name, sizeof d->name, "Keyboard");
    d->next = g_kbd_hid_devs;
    g_kbd_hid_devs = d;
    LOG("keyboard '%s' connected (DM_KBD_PLAYER=each)", d->name);
}

static void kbd_hid_matched(void *ctx, IOReturn res, void *sender, IOHIDDeviceRef dev) {
    (void)ctx; (void)res; (void)sender;
    kbd_hid_add(dev);
    if (g_kbd_front.prompt_poll) g_kbd_front.prompt_poll();
}

static void kbd_hid_removed(void *ctx, IOReturn res, void *sender, IOHIDDeviceRef dev) {
    (void)ctx; (void)res; (void)sender;
    for (kbd_hid_dev **pp = &g_kbd_hid_devs; *pp; pp = &(*pp)->next) {
        kbd_hid_dev *d = *pp;
        if (d->dev != dev) continue;
        *pp = d->next;
        int p = g_kbd_front.slot_of(d);
        if (p >= 0) g_kbd_front.leave(d, p);
        LOG("keyboard '%s' disconnected", d->name);
        free(d);
        if (g_kbd_front.prompt_poll) g_kbd_front.prompt_poll();
        return;
    }
}

static void kbd_hid_input(void *ctx, IOReturn res, void *sender, IOHIDValueRef val) {
    (void)ctx; (void)res; (void)sender;
    if (!val || !g_kbd_front.can_input()) return;
    IOHIDElementRef el = IOHIDValueGetElement(val);
    if (!el || IOHIDElementGetUsagePage(el) != kHIDPage_KeyboardOrKeypad) return;
    kbd_hid_dev *d = kbd_hid_find(IOHIDElementGetDevice(el));
    if (!d) return;
    uint32_t usage = IOHIDElementGetUsage(el);
    int down = IOHIDValueGetIntegerValue(val) != 0;
    if (usage == 0xE1) { d->shift_left = down; return; }
    if (usage == 0xE5) { d->shift_right = down; return; }
    if (usage == 0xE3) { d->cmd_left = down; return; }
    if (usage == 0xE7) { d->cmd_right = down; return; }
    if (down && (d->cmd_left || d->cmd_right)) return;   // ignore Command shortcuts (⌘Q, ⌘⇧R, ⌃⌘F) so menu keys do not leak to the game
    int code = kbd_hid_usage_to_keycode(usage);
    if (code < 0) return;
    if (!key_state_event(&d->st, g_kbd_front.keys, (unsigned)code, down, d->shift_left || d->shift_right)) return;
    uint64_t btn = key_state_buttons(d->st.held);
    int p = g_kbd_front.slot_of(d);
    if (p < 0) {
        int prompt = g_kbd_front.prompt_open ? g_kbd_front.prompt_open() : 0;
        if (!kbd_hid_should_join(down, btn, prompt) || (p = g_kbd_front.join(d, d->name)) < 0) return;
    }
    if (down) g_kbd_front.on_activity();
    if (g_kbd_front.prompt_poll()) return;
    int32_t lx, ly, rx, ry;
    key_state_sticks(d->st.held, &lx, &ly, &rx, &ry);
    g_kbd_front.publish(p, btn, lx, ly, rx, ry);
}

static int kbd_hid_active(void) { return g_kbd_hid_mgr != NULL; }

static int kbd_hid_waiting(void) {
    int n = 0;
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) if (g_kbd_front.slot_of(d) < 0) n++;
    return n;
}

static void kbd_hid_ab(int *a, int *b) {
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) {
        if (g_kbd_front.slot_of(d) < 0) continue;
        uint64_t m = key_state_buttons(d->st.held);
        *a |= !!(m & DM_BTN_A);
        *b |= !!(m & DM_BTN_B);
    }
}

static void kbd_hid_release(void) {
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) {
        key_state_clear(&d->st);
        d->shift_left = d->shift_right = d->cmd_left = d->cmd_right = 0;
        int p = g_kbd_front.slot_of(d);
        if (p >= 0) g_kbd_front.publish(p, 0, 0, 0, 0, 0);
    }
}

static int kbd_hid_start(const kbd_hid_front *front) {
    if (g_kbd_hid_mgr) return 1;
    if (IOHIDCheckAccess(kIOHIDRequestTypeListenEvent) != kIOHIDAccessTypeGranted) {
        IOHIDRequestAccess(kIOHIDRequestTypeListenEvent);
        LOG("independent keyboards: macOS Input Monitoring access required; using Separate mode");
        return 0;
    }
    IOHIDManagerRef mgr = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
    if (!mgr) return 0;
    int page = kHIDPage_GenericDesktop, usage = kHIDUsage_GD_Keyboard;
    CFNumberRef pg = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &page);
    CFNumberRef us = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &usage);
    const void *keys[2] = {CFSTR(kIOHIDDeviceUsagePageKey), CFSTR(kIOHIDDeviceUsageKey)};
    const void *vals[2] = {pg, us};
    CFDictionaryRef match = CFDictionaryCreate(kCFAllocatorDefault, keys, vals, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(pg); CFRelease(us);
    IOHIDManagerSetDeviceMatching(mgr, match);
    CFRelease(match);
    if (IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone) != kIOReturnSuccess) { CFRelease(mgr); return 0; }
    g_kbd_front = *front;
    IOHIDManagerRegisterDeviceMatchingCallback(mgr, kbd_hid_matched, NULL);
    IOHIDManagerRegisterDeviceRemovalCallback(mgr, kbd_hid_removed, NULL);
    IOHIDManagerRegisterInputValueCallback(mgr, kbd_hid_input, NULL);
    IOHIDManagerScheduleWithRunLoop(mgr, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    CFSetRef initial = IOHIDManagerCopyDevices(mgr);
    if (initial) {
        CFIndex n = CFSetGetCount(initial);
        if (n > 0) {
            IOHIDDeviceRef *list = malloc((size_t)n * sizeof *list);
            if (list) { CFSetGetValues(initial, (const void **)list); for (CFIndex i = 0; i < n; i++) kbd_hid_add(list[i]); free(list); }
        }
        CFRelease(initial);
    }
    g_kbd_hid_mgr = mgr;
    LOG("front end: independent physical keyboards active (DM_KBD_PLAYER=each)");
    return 1;
}
