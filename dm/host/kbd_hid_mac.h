// Independent physical keyboards on macOS via IOKit HID (DM_KBD_PLAYER=each, Mac only).
// AppKit merges every keyboard into one NSEvent stream; opening an IOHIDManager with
// kIOHIDManagerOptionIndependentDevices keeps each real physical keyboard as its own device
// (and isolates per-device open refusals as pad_hid_mac.h does) so each claims a player slot
// (pad_slots.h) alongside controllers on its first mapped key press.
#pragma once
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>
#include <stdlib.h>
#include <string.h>
#include "ctrl_prompt.h"
#include "dm_input.h"
#include "input_map.h"

// Front-end callbacks (all required, invoked on the main run loop).
typedef struct {
    int (*slot_of)(const void *owner);
    int (*join)(const void *owner, const char *name);
    void (*leave)(const void *owner, int p);
    int (*can_input)(void);
    cp_phase (*prompt_phase)(void);
    int (*prompt_poll)(void);
    void (*prompt_key)(int confirm, int cancel);
    void (*on_activity)(void);
    void (*publish)(int p, uint64_t btn, int32_t lx, int32_t ly, int32_t rx, int32_t ry);
    const keymap *keys;   // the controls (keyboard_mac.h g_km): every keyboard plays by the same map
} kbd_hid_front;

typedef struct kbd_hid_dev {
    IOHIDDeviceRef dev;
    km_state st;   // its keys held, its Shift, Control and Option keys too (st.down)
    int cmd_left, cmd_right;
    char name[64];
    struct kbd_hid_dev *next;
} kbd_hid_dev;

static IOHIDManagerRef g_kbd_hid_mgr;
static kbd_hid_dev *g_kbd_hid_devs;
static kbd_hid_front g_kbd_front;

// USB HID Keyboard/Keypad usage (Page 0x07) -> macOS virtual key code (0..127), or -1 if unmapped.
// Covers all non-modifier keys input_map.h names; modifier usages (0xE0..0xE7)
// are handled separately (kbd_hid_modifier_code) and Caps Lock (0x39), PrintScreen/ScrollLock/Pause (0x46..0x48), and Insert (0x49)
// stay unmapped. Both 0x31 (US \) and 0x32 (ISO #/~) map to kVK_ANSI_Backslash (42) as on macOS.
static inline int kbd_hid_usage_to_keycode(uint32_t usage) {
    static const int8_t alpha[26] = {
        0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
        45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
    };
    static const int8_t digit[10] = {18, 19, 20, 21, 23, 22, 26, 28, 25, 29};
    static const int8_t sym[17] = {36, 53, 51, 48, 49, 27, 24, 33, 30, 42, 42, 41, 39, 50, 43, 47, 44};
    static const int8_t fkey[12] = {122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111};
    static const int8_t nav[9] = {115, 116, 117, 119, 121, 124, 123, 125, 126};
    static const int8_t pad[17] = {71, 75, 67, 78, 69, 76, 83, 84, 85, 86, 87, 88, 89, 91, 92, 82, 65};
    if (usage >= 0x04 && usage <= 0x1D) return alpha[usage - 0x04];
    if (usage >= 0x1E && usage <= 0x27) return digit[usage - 0x1E];
    if (usage >= 0x28 && usage <= 0x38) return sym[usage - 0x28];
    if (usage >= 0x3A && usage <= 0x45) return fkey[usage - 0x3A];
    if (usage >= 0x4A && usage <= 0x52) return nav[usage - 0x4A];
    if (usage >= 0x53 && usage <= 0x63) return pad[usage - 0x53];
    if (usage == 0x64) return 10;   // ISO Section (kVK_ISO_Section)
    if (usage == 0x67) return 81;   // Keypad Equals (kVK_ANSI_KeypadEquals)
    return -1;
}

// The modifier usages 0xE0..0xE7 (left Control, Shift, Option, Command, then the right ones) -> macOS virtual key code, or -1 if not one.
// Shift, Control and Option are keys of the map like any other when bound, and chords' modifiers (input_map.h km_mods_held reads them from st.down)
static inline int kbd_hid_modifier_code(uint32_t usage) {
    static const int8_t code[8] = {59, 56, 58, 55, 62, 60, 61, 54};
    return usage >= 0xE0 && usage <= 0xE7 ? code[usage - 0xE0] : -1;
}

// Reject virtual keyboards and empty auxiliary HID nodes (both internal and Bluetooth keyboards expose
// auxiliary Keyboard nodes with zero input elements and MaxInputReportSize == 0).
static inline int kbd_hid_is_real_props(int is_virtual, int has_usage7_input, int max_input_report_size) {
    if (is_virtual) return 0;
    return has_usage7_input || max_input_report_size > 0;
}

// A separated keyboard claims a player slot on its first mapped game key press (matching controllers' press-to-join
// without analog stick drift: unmapped keys never reach here because km_key drops them). held: whether its keys hold any target (km_holds_any).
static inline int kbd_hid_should_join(int down, uint32_t held) {
    return down && held != 0;
}

static int kbd_hid_device_is_real(IOHIDDeviceRef dev) {
    if (!dev) return 0;
    CFTypeRef tr = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDTransportKey));
    if (tr && CFGetTypeID(tr) == CFStringGetTypeID() && CFEqual((CFStringRef)tr, CFSTR("Virtual"))) return 0;
    CFTypeRef virt = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDVirtualHIDevice));
    if (virt && CFGetTypeID(virt) == CFBooleanGetTypeID() && CFBooleanGetValue((CFBooleanRef)virt)) return 0;
    if (virt && CFGetTypeID(virt) == CFNumberGetTypeID()) {
        int v = 0;
        if (CFNumberGetValue((CFNumberRef)virt, kCFNumberIntType, &v) && v) return 0;
    }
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

static void kbd_hid_publish_dev(const kbd_hid_dev *d, int p) {
    int32_t lx, ly, rx, ry;
    km_sticks(&d->st, &lx, &ly, &rx, &ry);
    g_kbd_front.publish(p, km_buttons(&d->st), lx, ly, rx, ry);
}

static void kbd_hid_process_key(kbd_hid_dev *d, uint32_t usage, int down) {
    if (usage == 0xE3) { d->cmd_left = down; return; }
    if (usage == 0xE7) { d->cmd_right = down; return; }
    int code = kbd_hid_modifier_code(usage);
    if (code < 0 && (code = kbd_hid_usage_to_keycode(usage)) < 0) return;
    if (down && (d->cmd_left || d->cmd_right)) {   // ignore Command shortcuts (⌘Q, ⌘⇧R, ⌃⌘F) so menu keys do not leak to the game; a modifier still counts as held
        if (km_is_modifier(code)) d->st.down[code] = 1;
        return;
    }
    cp_phase phase = g_kbd_front.prompt_phase();
    if (cp_blocks_input(phase) && (code == 53 || code == 36)) {   // controller prompt owns Return (done) and Escape (cancel): never join on them or leak Plus to the game
        if (down && phase == CP_OPEN) g_kbd_front.prompt_key(code == 36, code == 53);
        return;
    }
    if (!km_key(g_kbd_front.keys, &d->st, code, down, 0)) return;
    int p = g_kbd_front.slot_of(d);
    if (p < 0 && (!kbd_hid_should_join(down, km_holds_any(&d->st)) || (p = g_kbd_front.join(d, d->name)) < 0)) return;
    if (down) g_kbd_front.on_activity();
    if (g_kbd_front.prompt_poll()) return;
    kbd_hid_publish_dev(d, p);
}

static void kbd_hid_input(void *ctx, IOReturn res, void *sender, IOHIDValueRef val) {
    (void)sender;
    if (res != kIOReturnSuccess || !val || !g_kbd_front.can_input()) return;
    kbd_hid_dev *d = (kbd_hid_dev *)ctx;
    if (!d) return;
    IOHIDElementRef el = IOHIDValueGetElement(val);
    if (!el || IOHIDElementGetUsagePage(el) != kHIDPage_KeyboardOrKeypad) return;
    kbd_hid_process_key(d, IOHIDElementGetUsage(el), IOHIDValueGetIntegerValue(val) != 0);
}

static void kbd_hid_add(IOHIDDeviceRef dev) {
    if (kbd_hid_find(dev) || !kbd_hid_device_is_real(dev)) return;
    char name[64];
    CFTypeRef prod = IOHIDDeviceGetProperty(dev, CFSTR(kIOHIDProductKey));
    if (!prod || CFGetTypeID(prod) != CFStringGetTypeID() ||
        !CFStringGetCString((CFStringRef)prod, name, sizeof name, kCFStringEncodingUTF8) || !name[0])
        snprintf(name, sizeof name, "Keyboard");
    IOReturn r = IOHIDDeviceOpen(dev, kIOHIDOptionsTypeNone);
    if (r != kIOReturnSuccess) {
        LOG("[RED] keyboard '%s' (HID): cannot open it (0x%x); other keyboards still work", name, r);
        return;
    }
    kbd_hid_dev *d = calloc(1, sizeof *d);
    if (!d) { IOHIDDeviceClose(dev, kIOHIDOptionsTypeNone); return; }
    d->dev = (IOHIDDeviceRef)CFRetain(dev);
    memcpy(d->name, name, sizeof d->name);
    d->next = g_kbd_hid_devs;
    g_kbd_hid_devs = d;
    IOHIDDeviceRegisterInputValueCallback(d->dev, kbd_hid_input, d);
    IOHIDDeviceScheduleWithRunLoop(d->dev, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    LOG("keyboard '%s' connected (DM_KBD_PLAYER=each)", d->name);
}

static void kbd_hid_matched(void *ctx, IOReturn res, void *sender, IOHIDDeviceRef dev) {
    (void)ctx; (void)sender;
    if (res != kIOReturnSuccess) return;
    kbd_hid_add(dev);
    g_kbd_front.prompt_poll();
}

static void kbd_hid_removed(void *ctx, IOReturn res, void *sender, IOHIDDeviceRef dev) {
    (void)ctx; (void)res; (void)sender;
    for (kbd_hid_dev **pp = &g_kbd_hid_devs; *pp; pp = &(*pp)->next) {
        kbd_hid_dev *d = *pp;
        if (d->dev != dev) continue;
        *pp = d->next;
        IOHIDDeviceRegisterInputValueCallback(d->dev, NULL, NULL);
        IOHIDDeviceUnscheduleFromRunLoop(d->dev, CFRunLoopGetMain(), kCFRunLoopCommonModes);
        IOHIDDeviceClose(d->dev, kIOHIDOptionsTypeNone);
        CFRelease(d->dev);
        int p = g_kbd_front.slot_of(d);
        if (p >= 0) g_kbd_front.leave(d, p);
        LOG("keyboard '%s' disconnected", d->name);
        free(d);
        g_kbd_front.prompt_poll();
        return;
    }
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
        uint64_t m = km_buttons(&d->st);
        *a |= !!(m & DM_BTN_A);
        *b |= !!(m & DM_BTN_B);
    }
}

static void kbd_hid_reread(void) {
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) {
        int p = g_kbd_front.slot_of(d);
        if (p >= 0) kbd_hid_publish_dev(d, p);
    }
}

static void kbd_hid_release_keys(int clear_mods) {
    for (kbd_hid_dev *d = g_kbd_hid_devs; d; d = d->next) {
        uint8_t mods[KM_KEYS]; memcpy(mods, d->st.down, sizeof mods);
        km_release_all(&d->st);
        if (clear_mods) d->cmd_left = d->cmd_right = 0;
        else for (int c = 0; c < KM_KEYS; c++) if (km_is_modifier(c)) d->st.down[c] = mods[c];   // still held: chords keep working
        int p = g_kbd_front.slot_of(d);
        if (p >= 0) g_kbd_front.publish(p, 0, 0, 0, 0, 0);
    }
}

static void kbd_hid_release(void) { kbd_hid_release_keys(1); }

static int kbd_hid_start(const kbd_hid_front *front) {
    if (g_kbd_hid_mgr) return 1;
    if (IOHIDCheckAccess(kIOHIDRequestTypeListenEvent) != kIOHIDAccessTypeGranted) {
        IOHIDRequestAccess(kIOHIDRequestTypeListenEvent);
        LOG("independent keyboards: macOS Input Monitoring access required; allow this app in System Settings > Privacy & Security > Input Monitoring and restart it (using Separate mode for this run)");
        return 0;
    }
    IOHIDManagerRef mgr = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDManagerOptionIndependentDevices);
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
    g_kbd_front = *front;
    IOHIDManagerRegisterDeviceMatchingCallback(mgr, kbd_hid_matched, NULL);
    IOHIDManagerRegisterDeviceRemovalCallback(mgr, kbd_hid_removed, NULL);
    IOHIDManagerScheduleWithRunLoop(mgr, CFRunLoopGetMain(), kCFRunLoopCommonModes);   // independent devices: kbd_hid_add opens and schedules each real keyboard on its own
    g_kbd_hid_mgr = mgr;
    LOG("front end: independent physical keyboards active (DM_KBD_PLAYER=each)");
    return 1;
}
