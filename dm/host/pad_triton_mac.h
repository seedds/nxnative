// Mac: Valve's Steam Controller (2026, pad_triton.h) over USB, Bluetooth or its Puck, read from its own reports on the main run loop alongside front_mac.m's other players.
// front_mac.m defines the slot side (tripad_attach / tripad_detach / tripad_read / tripad_motion): a controller is a player from its first report, as a GameController
// controller is from its connection, or at its first button press with DM_PAD_PRESS_TO_JOIN; a Puck port is a controller only while one is connected to it.
// Each device whose descriptor carries the controller's state report (triton_found) is opened exclusively (kIOHIDOptionsTypeSeizeDevice), so GameController, which lists the
// controller with its standard buttons only, gets no input from it while it is read here: front_mac.m leaves GameController's controller of it unread (triton_gc_unread) and
// pad_hid_mac.h leaves its other interfaces alone (triton_claims). Nothing here waits on GameController or holds up another controller: a device that cannot be read
// here (Input Monitoring refused, Steam holding it, an open refused) stays GameController's, as without this file.
// The settings that turn the firmware's mouse and keys off and its IMU on go out at once and every TRITON_KEEPALIVE_NS; the firmware puts its mouse and keys back a few
// seconds after this process stops sending them. Motion goes to dm_motion_set_hid, rumble comes from the player's sink (dm_haptics_apple_set_sink) and goes out every
// TRITON_RUMBLE_TICK_NS while it lasts. Output reports go out on a serial queue of their own, so a slow write never holds up the run loop.
// Left alone while Steam holds it (hidpad_steam_held, as Valve's first controller) or when Steam started the game with Steam Input on for it (triton_listed): reading it
// beside Steam would only add to Steam's own input.
// DM_STEAM_HID=0 leaves the controller to GameController (and pad_hid_mac.h). The sticks' dead zone is DM_STICK_DEADZONE_L / _R's, as every controller's (pad_triton.h).
#pragma once
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hidsystem/IOHIDLib.h>   // IOHIDCheckAccess, IOHIDRequestAccess
#import <GameController/GameController.h>
#import <GameController/GCSyntheticDeviceKeys.h>
#include <os/lock.h>
#include "pad_triton.h"
#include "pad_steam.h"   // pad_steam_listed
#include "hle_haptics.h"

typedef struct triton_pad {
    IOHIDDeviceRef hid; int pid, iface; char name[64], group[96];
    uint8_t report[128];
    triton_state st; int live;   // live: a controller sends through it (a Puck port can be empty)
    int rumble_off;              // silent rumble reports still to send after a buzz
    struct triton_pad *next;
} triton_pad;
static triton_pad *g_tripads;
static IOHIDManagerRef g_tri_manager;
static dispatch_queue_t g_tri_out;
static dispatch_source_t g_tri_keepalive, g_tri_rumble_timer;
static int g_tri_ticking, g_tri_active = 1, g_tri_access_said, g_tri_steam_said;
static float g_tri_rv[DM_PLAYERS][2];   // each player's motor levels, from the haptics queue (dm_triton_rumble)
static os_unfair_lock g_tri_rv_lock = OS_UNFAIR_LOCK_INIT;
// front_mac.m's side: a pad's player (-1 without one), a controller come, gone (already not live), its state or its motion changed, and that the controllers read here changed
static int tripad_player(const triton_pad *d);
static void tripad_attach(triton_pad *d);
static void tripad_detach(triton_pad *d);
static void tripad_read(triton_pad *d);
static void tripad_motion(triton_pad *d, const float acc[3], const float rot[3], uint64_t ns);
static void triton_models_changed(void);

static long triton_num(IOHIDDeviceRef hid, CFStringRef key) {
    CFTypeRef v = IOHIDDeviceGetProperty(hid, key); long n = -1;
    if (v && CFGetTypeID(v) == CFNumberGetTypeID()) CFNumberGetValue(v, kCFNumberLongType, &n);
    return n;
}
// The physical controller a HID device belongs to: its USB device (a Puck's controller interface: a Puck carries up to four), else macOS's physical device ID (Bluetooth).
// Empty when neither is known
static void triton_group(IOHIDDeviceRef hid, int pid, char *out, size_t cap) {
    out[0] = 0;
    int puck = pid == TRITON_PID_PUCK || pid == TRITON_PID_PUCK2;
    io_registry_entry_t e = IOHIDDeviceGetService(hid); IOObjectRetain(e);
    for (int depth = 0; e && depth < 64; depth++) {
        if (IOObjectConformsTo(e, puck ? "IOUSBHostInterface" : "IOUSBHostDevice")) {
            uint64_t id = 0; IORegistryEntryGetRegistryEntryID(e, &id); IOObjectRelease(e);
            if (id) snprintf(out, cap, "usb:%llu", (unsigned long long)id);
            return;
        }
        io_registry_entry_t parent = IO_OBJECT_NULL; IORegistryEntryGetParentEntry(e, kIOServicePlane, &parent); IOObjectRelease(e); e = parent;
    }
    if (e) IOObjectRelease(e);
    CFTypeRef u = IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDPhysicalDeviceUniqueIDKey)); char s[64];
    if (u && CFGetTypeID(u) == CFStringGetTypeID() && CFStringGetCString(u, s, sizeof s, kCFStringEncodingUTF8) && *s) snprintf(out, cap, "hid:%d:%s", pid, s);
}
static int triton_interface(IOHIDDeviceRef hid) {
    long n = -1; CFTypeRef v = IORegistryEntrySearchCFProperty(IOHIDDeviceGetService(hid), kIOServicePlane, CFSTR("bInterfaceNumber"), kCFAllocatorDefault,
                                                               kIORegistryIterateRecursively | kIORegistryIterateParents);
    if (v) { if (CFGetTypeID(v) == CFNumberGetTypeID()) CFNumberGetValue(v, kCFNumberLongType, &n); CFRelease(v); }
    return (int)n;
}
// Steam started this game with Steam Input on for the controller: the game reads Steam's virtual pad. Known before Steam opens the controller's interface
static int triton_listed(int vid, int pid) { return pad_steam_listed(getenv("SDL_GAMECONTROLLER_IGNORE_DEVICES"), vid, pid); }
// Whether pad_hid_mac.h leaves this HID device alone: one of the controller's interfaces is read here, or Steam Input sends it (pad_hid_mac.h g_hidpad_triton)
static int triton_any(void) { for (triton_pad *d = g_tripads; d; d = d->next) if (d->live) return 1; return 0; }   // a controller is read here
static int triton_claims(IOHIDDeviceRef hid) {
    int vid = (int)triton_num(hid, CFSTR(kIOHIDVendorIDKey)), pid = (int)triton_num(hid, CFSTR(kIOHIDProductIDKey));
    if (!triton_pid(vid, pid)) return 0;
    if (triton_listed(vid, pid)) return 1;
    char g[96]; triton_group(hid, pid, g, sizeof g);
    for (triton_pad *d = g_tripads; d; d = d->next) if (d->hid == hid || (*g && !strcmp(d->group, g))) return 1;
    return 0;
}
// Whether front_mac.m leaves a GameController controller unread: one of this model while one is read here. GameController gives a controller no HID identity, so this
// goes by its name (vendorName is the HID product string); a second Triton that could not be opened here would stay unread while the first one is read
static int triton_gc_unread(GCController *c) {
    const char *name = c.vendorName.UTF8String; if (!name) return 0;
    for (triton_pad *d = g_tripads; d; d = d->next) if (d->live && !strcmp(d->name, name)) return 1;
    return 0;
}
// Input Monitoring refused (macOS lists no elements and refuses the open): once, a red line and macOS's own request for the permission. Off the main thread: the request may
// put up a dialog. The controller stays GameController's meanwhile
static void triton_access_denied(const char *name) {
    if (g_tri_access_said) return;
    g_tri_access_said = 1;
    IOHIDAccessType a = IOHIDCheckAccess(kIOHIDRequestTypeListenEvent);
    LOG("[RED] controller '%s' (Steam Controller 2026): not read from its own reports: macOS requires Input Monitoring for it (%s). It plays through GameController meanwhile, "
        "without its gyro, rumble or trackpads; to read it here, allow this game in System Settings > Privacy & Security > Input Monitoring and start it again "
        "(if it is already allowed there, remove it with (-), start it and allow it again)",
        name, a == kIOHIDAccessTypeGranted ? "on for this game, yet refused" : a == kIOHIDAccessTypeDenied ? "off for this game" : "macOS asks for it now");
    if (a != kIOHIDAccessTypeGranted) dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ IOHIDRequestAccess(kIOHIDRequestTypeListenEvent); });
}
// Whether the descriptor carries the state report (pad_triton.h TRITON_STATE_LEN, its ID included); -1: no elements (Input Monitoring refused)
static int triton_protocol(IOHIDDeviceRef hid) {
    NSArray *els = CFBridgingRelease(IOHIDDeviceCopyMatchingElements(hid, NULL, kIOHIDOptionsTypeNone));
    if (!els) return -1;
    uint64_t bits[3] = {0};
    for (id o in els) {
        IOHIDElementRef e = (__bridge IOHIDElementRef)o; IOHIDElementType t = IOHIDElementGetType(e);
        if (t < kIOHIDElementTypeInput_Misc || t > kIOHIDElementTypeInput_ScanCodes) continue;
        uint32_t id = IOHIDElementGetReportID(e); int i = id == 0x42 ? 0 : id == 0x45 ? 1 : id == 0x47 ? 2 : -1;
        if (i >= 0) bits[i] += (uint64_t)IOHIDElementGetReportSize(e) * IOHIDElementGetReportCount(e);
    }
    for (int i = 0; i < 3; i++) if (bits[i] >= (TRITON_STATE_LEN - 1) * 8) return 1;
    return 0;
}

// ---- Output ----
typedef struct { uint8_t b[TRITON_CMD_LEN]; } triton_buf;
static void triton_write(triton_pad *d, IOHIDReportType type, const uint8_t *out, size_t n) {
    triton_buf buf; memcpy(buf.b, out, n < sizeof buf.b ? n : sizeof buf.b);
    IOHIDDeviceRef hid = (IOHIDDeviceRef)CFRetain(d->hid); triton_buf name; memcpy(name.b, d->name, sizeof name.b);   // by value into the block
    dispatch_async(g_tri_out, ^{
        IOReturn r = IOHIDDeviceSetReport(hid, type, buf.b[0], buf.b, (CFIndex)n);
        if (r != kIOReturnSuccess) {
            static int logged; if (logged++ < 8) LOG("[RED] controller '%s' (Steam Controller 2026): %s report 0x%02x failed (0x%x)", (const char *)name.b, type == kIOHIDReportTypeFeature ? "settings" : "rumble", buf.b[0], r);
        }
        CFRelease(hid);
    });
}
static void triton_settings(triton_pad *d) {   // the firmware's mouse and keys off, its IMU on
    uint8_t out[TRITON_CMD_LEN];
    triton_lizard_off(out); triton_write(d, kIOHIDReportTypeFeature, out, sizeof out);
    triton_imu(out, 1); triton_write(d, kIOHIDReportTypeFeature, out, sizeof out);
}
// The sink for a player whose controller is one of these (front_mac.m, dm_haptics_apple_set_sink); called on the haptics queue, gain and DM_RUMBLE_MIN applied
static void dm_triton_rumble(const dm_haptic_state *st) {
    if (!st || st->player < 0 || st->player >= DM_PLAYERS) return;
    os_unfair_lock_lock(&g_tri_rv_lock);
    for (int m = 0; m < 2; m++) g_tri_rv[st->player][m] = fmaxf(st->motor[m].amplitude_low, st->motor[m].amplitude_high);
    os_unfair_lock_unlock(&g_tri_rv_lock);
}
static void triton_rumble_clear_all(void) { os_unfair_lock_lock(&g_tri_rv_lock); memset(g_tri_rv, 0, sizeof g_tri_rv); os_unfair_lock_unlock(&g_tri_rv_lock); }
// A buzz goes out every tick while it lasts (the motors stop by themselves without it), then three reports of silence, then nothing. A controller that lost its player
// mid-buzz (Reassign Players) gets its silence too
static void triton_rumble_tick(void) {
    for (triton_pad *d = g_tripads; d; d = d->next) {
        if (!d->live) continue;
        int p = tripad_player(d); float v[2] = {0, 0};
        if (p >= 0 && p < DM_PLAYERS) { os_unfair_lock_lock(&g_tri_rv_lock); v[0] = g_tri_rv[p][0]; v[1] = g_tri_rv[p][1]; os_unfair_lock_unlock(&g_tri_rv_lock); }
        uint16_t l = triton_motor(v[0], 0), r = triton_motor(v[1], 0);
        if (l || r) d->rumble_off = 3;
        else if (d->rumble_off > 0) d->rumble_off--;
        else continue;
        uint8_t out[TRITON_RUMBLE_LEN]; triton_rumble(out, l, r); triton_write(d, kIOHIDReportTypeOutput, out, sizeof out);
    }
}
static void triton_timers_sync(void) {   // they run while a controller is read here
    int any = 0; for (triton_pad *d = g_tripads; d; d = d->next) any |= d->live;
    if (!g_tri_rumble_timer || any == g_tri_ticking) return;
    g_tri_ticking = any;
    if (any) { dispatch_resume(g_tri_rumble_timer); dispatch_resume(g_tri_keepalive); } else { dispatch_suspend(g_tri_rumble_timer); dispatch_suspend(g_tri_keepalive); }
}

// ---- Input ----
static void triton_live(triton_pad *d, int live) {
    if (d->live == live) return;
    d->live = live;
    // GameController's controller of it is left unread from now on, or given back. First when it comes, so the player that one held is free for it; last when it goes,
    // so that the Home quit prompt (tripad_detach) does not count it: GameController may still list the controller that has just gone
    if (live) {
        LOG("controller '%s' (Steam Controller 2026, pid 0x%04x): read from its own reports (buttons, sticks, trackpads, motion, rumble)", d->name, d->pid);
        triton_settings(d); triton_models_changed(); tripad_attach(d);
    } else { memset(&d->st, 0, sizeof d->st); d->rumble_off = 0; tripad_detach(d); triton_models_changed(); }
    triton_timers_sync();
}
static void triton_report(void *ctx, IOReturn result, void *sender, IOHIDReportType type, uint32_t report_id, uint8_t *r, CFIndex len) {
    (void)sender; (void)report_id;
    triton_pad *d = ctx;
    if (result != kIOReturnSuccess || type != kIOHIDReportTypeInput || len <= 0) return;
    triton_state s; int ev = triton_decode(r, (size_t)len, &s);
    if (ev == TRITON_DISCONNECTED) { triton_live(d, 0); return; }
    if (ev == TRITON_CONNECTED) { triton_live(d, 1); return; }
    if (ev != TRITON_STATE) return;
    d->st = s;
    triton_live(d, 1);
    tripad_read(d);
    if (g_tri_active) tripad_motion(d, s.acc, s.rot, now_ns());
}
static void triton_found(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef hid) {
    (void)ctx; (void)sender;
    if (result != kIOReturnSuccess || IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue) return;
    for (triton_pad *d = g_tripads; d; d = d->next) if (d->hid == hid) return;
    int vid = (int)triton_num(hid, CFSTR(kIOHIDVendorIDKey)), pid = (int)triton_num(hid, CFSTR(kIOHIDProductIDKey)), iface = triton_interface(hid);
    if (!triton_device(vid, pid, iface)) return;   // a Puck's other interfaces
    NSString *ns = (__bridge NSString *)IOHIDDeviceGetProperty(hid, CFSTR(kIOHIDProductKey));
    char name[64]; snprintf(name, sizeof name, "%s", ns.UTF8String ?: "Steam Controller");
    if (triton_listed(vid, pid)) {
        if (!g_tri_steam_said++) LOG("controller '%s' (Steam Controller 2026): Steam started this game with Steam Input, which sends this controller as Steam's virtual pad "
            "(SDL_GAMECONTROLLER_IGNORE_DEVICES): read through that pad, not here", name);
        return;
    }
    if (HIDPAD_STEAM_HELD(hid)) {
        if (!g_tri_steam_said++) LOG("controller '%s' (Steam Controller 2026): Steam holds it, so it is left to Steam (start the game from Steam, or quit Steam first to read it here)", name);
        return;
    }
    int proto = triton_protocol(hid);
    if (proto < 0) { triton_access_denied(name); return; }
    if (!proto) return;   // a sibling without the state report: the open of the one with it covers the controller
    IOReturn o = IOHIDDeviceOpen(hid, kIOHIDOptionsTypeSeizeDevice);
    if (o == kIOReturnNotPermitted) { triton_access_denied(name); return; }
    if (o != kIOReturnSuccess) {
        LOG("[RED] controller '%s' (Steam Controller 2026): cannot open it exclusively (0x%x; another app may hold it): it plays through GameController, without its gyro, rumble or trackpads", name, o);
        return;
    }
    triton_pad *d = calloc(1, sizeof *d);
    if (!d) { IOHIDDeviceClose(hid, kIOHIDOptionsTypeNone); LOG("[RED] Steam Controller 2026: cannot allocate its state"); return; }
    d->hid = (IOHIDDeviceRef)CFRetain(hid); d->pid = pid; d->iface = iface; memcpy(d->name, name, sizeof d->name);
    triton_group(hid, pid, d->group, sizeof d->group);
    d->next = g_tripads; g_tripads = d;
    IOHIDDeviceRegisterInputReportCallback(hid, d->report, sizeof d->report, triton_report, d);
    IOHIDDeviceScheduleWithRunLoop(hid, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    triton_settings(d);   // a Puck port without a controller ignores them; triton_live sends them again when one connects
}
static void triton_removed(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef hid) {
    (void)ctx; (void)result; (void)sender;
    triton_pad **link = &g_tripads; while (*link && (*link)->hid != hid) link = &(*link)->next;
    if (!*link) return;
    triton_pad *d = *link;
    triton_live(d, 0);
    *link = d->next;
    // Unregistered while its buffer still exists; its queued writes finish (or fail) before the device is closed
    IOHIDDeviceRegisterInputReportCallback(hid, d->report, sizeof d->report, NULL, NULL);
    dispatch_sync(g_tri_out, ^{});
    IOHIDDeviceUnscheduleFromRunLoop(hid, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    IOHIDDeviceClose(hid, kIOHIDOptionsTypeNone);
    LOG("controller '%s' (Steam Controller 2026) gone", d->name);
    CFRelease(d->hid); free(d);
    triton_timers_sync();
    triton_models_changed();
}
// Focus lost (0): the controllers stop driving the game's motion (front_mac.m releases their buttons); back (1): they go on
static void triton_active(int on) {
    g_tri_active = on;
    if (!on) for (triton_pad *d = g_tripads; d; d = d->next) { int p = d->live ? tripad_player(d) : -1; if (p >= 0) dm_motion_clear_hid(p); }
}
static void triton_start(void) {
    const char *e = getenv("DM_STEAM_HID"); if (e && !atoi(e)) return;
    g_tri_out = dispatch_queue_create("dm.triton.out", DISPATCH_QUEUE_SERIAL);
    // The timers before any device: triton_timers_sync resumes them with the first controller
    g_tri_rumble_timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    dispatch_source_set_timer(g_tri_rumble_timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)TRITON_RUMBLE_TICK_NS), TRITON_RUMBLE_TICK_NS, 2000000);
    dispatch_source_set_event_handler(g_tri_rumble_timer, ^{ triton_rumble_tick(); });
    g_tri_keepalive = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    dispatch_source_set_timer(g_tri_keepalive, dispatch_time(DISPATCH_TIME_NOW, (int64_t)TRITON_KEEPALIVE_NS), TRITON_KEEPALIVE_NS, 100000000);
    dispatch_source_set_event_handler(g_tri_keepalive, ^{ for (triton_pad *d = g_tripads; d; d = d->next) if (d->live) triton_settings(d); });
    // Independent devices: the manager opens none of them itself, so nothing holds a device before triton_found opens it exclusively, and a device refused costs only itself
    g_tri_manager = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDManagerOptionIndependentDevices);
    if (!g_tri_manager) return;
    NSMutableArray *match = [NSMutableArray array];
    for (int pid = TRITON_PID_USB; pid <= TRITON_PID_PUCK2; pid++) [match addObject:@{@kIOHIDVendorIDKey: @TRITON_VID, @kIOHIDProductIDKey: @(pid)}];
    IOHIDManagerSetDeviceMatchingMultiple(g_tri_manager, (__bridge CFArrayRef)match);
    IOHIDManagerRegisterDeviceMatchingCallback(g_tri_manager, triton_found, NULL);
    IOHIDManagerRegisterDeviceRemovalCallback(g_tri_manager, triton_removed, NULL);
    IOHIDManagerScheduleWithRunLoop(g_tri_manager, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    g_hidpad_triton = triton_claims;
}
