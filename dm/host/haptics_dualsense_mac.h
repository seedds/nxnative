// DualSense grips on Mac. The waveform, USB channels and Bluetooth reports follow MacNativeGames
// (shared/runtime at 70aa537d2, MIT, ../third_party/macnativegames/LICENSE). Included by haptics_apple.m.
#include "audio_input_dualsense.h"
#include "dualsense_mic.h"
#include <IOKit/hid/IOHIDManager.h>
#define HAPTICS_STALE_NS 0   // hle_haptics.c sends changes only, including the final zero
#include "../third_party/macnativegames/haptics_synth.h"
#include "../third_party/macnativegames/dualsense_bluetooth.h"

@interface DmGripDevice : NSObject {
@public
    id pad;
    uint64_t entry;
    BOOL bluetooth, present;
    NSString *serial;
    dispatch_queue_t writer;
}
@end
@implementation DmGripDevice
@end

// One writer per device. Neither a blocked Bluetooth write nor starting and stopping a sound device
// may hold the rumble queue (the main thread waits for it when a controller leaves).
@interface DmGripStream : NSObject {
@public
    int player;
    DmGripDevice *device;
    uint64_t first;
    HapticsSide side[2];   // rumble queue to one reader, the IOProc or the Bluetooth writer
    _Atomic BOOL cancelled;
    _Atomic uint64_t rendered, playedThrough, stopAfter;
    uint64_t delay;        // the reader's offset between guest time and playback
    // Writer only
    BOOL opened, started;
    AudioDeviceID audio;
    AudioDeviceIOProcID proc;
    uint64_t due, control;
    unsigned seq, index, failures;
    double held;
}
@end
@implementation DmGripStream
@end

static void grip_failed(DmGripStream *stream, const char *why);
static void grip_drained(DmGripStream *stream, uint64_t end);

static void grip_close(DmGripStream *s) {
    if (s->proc) {
        if (s->started) AudioDeviceStop(s->audio, s->proc);
        AudioDeviceDestroyIOProcID(s->audio, s->proc);
        s->proc = NULL;
    }
    if (s->opened) { IOHIDDeviceClose((__bridge IOHIDDeviceRef)s->device->pad, kIOHIDOptionsTypeNone); s->opened = NO; }
}

static BOOL grip_usb_format(AudioDeviceID device, AudioStreamBasicDescription *f) {
    AudioObjectPropertyAddress a = { kAudioDevicePropertyStreams, kAudioObjectPropertyScopeOutput, kAudioObjectPropertyElementMain };
    AudioStreamID stream;
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(device, &a, 0, NULL, &size) != noErr || size != sizeof stream ||
        AudioObjectGetPropertyData(device, &a, 0, NULL, &size, &stream) != noErr) return NO;
    a.mSelector = kAudioStreamPropertyVirtualFormat; a.mScope = kAudioObjectPropertyScopeGlobal;
    size = sizeof *f;
    if (AudioObjectGetPropertyData(stream, &a, 0, NULL, &size, f) != noErr || size != sizeof *f) return NO;
    return f->mFormatID == kAudioFormatLinearPCM && (f->mFormatFlags & kAudioFormatFlagIsFloat) &&
           !(f->mFormatFlags & (kAudioFormatFlagIsNonInterleaved | kAudioFormatFlagIsBigEndian)) && f->mBitsPerChannel == 32 &&
           f->mChannelsPerFrame == 4 && f->mBytesPerFrame == 4 * sizeof(float) && isfinite(f->mSampleRate) && f->mSampleRate >= 8000;
}

// Disable input for this IOProc only. A game that uses the mic has its own capture unit.
static BOOL grip_output_only(AudioDeviceID device, AudioDeviceIOProcID proc) {
    AudioObjectPropertyAddress a = { kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput, kAudioObjectPropertyElementMain };
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(device, &a, 0, NULL, &size) != noErr) return NO;
    if (!size) return YES;
    if (size != sizeof(AudioStreamID)) return NO;
    AudioHardwareIOProcStreamUsage usage = { .mIOProc = proc, .mNumberStreams = 1, .mStreamIsOn = {0} };
    a.mSelector = kAudioDevicePropertyIOProcStreamUsage;
    return AudioObjectSetPropertyData(device, &a, 0, NULL, sizeof usage, &usage) == noErr;
}

static BOOL grip_start_audio(DmGripStream *s) {
    s->audio = dm_ds_usb_audio(s->device->entry);
    AudioStreamBasicDescription f = {0};
    if (!s->audio || !grip_usb_format(s->audio, &f)) return NO;
    const double rate = f.mSampleRate;
    // Core Audio keeps the block (and its stream) alive through destruction. No Objective-C,
    // locks or allocation on the audio thread. Channels 1 and 2 go to the speaker/headphones.
    AudioDeviceIOBlock render = ^(const AudioTimeStamp *t, const AudioBufferList *in, const AudioTimeStamp *it,
                                  AudioBufferList *out, const AudioTimeStamp *ot) {
        (void)t; (void)in; (void)it; (void)ot;
        for (UInt32 i = 0; i < out->mNumberBuffers; i++) {
            AudioBuffer *b = &out->mBuffers[i];
            if (b->mData) memset(b->mData, 0, b->mDataByteSize);
        }
        if (out->mNumberBuffers != 1 || atomic_load(&s->cancelled)) return;
        AudioBuffer *b = &out->mBuffers[0];
        if (!b->mData || b->mNumberChannels != 4 || !b->mDataByteSize || b->mDataByteSize % 16) return;
        int frames = (int)(b->mDataByteSize / 16);
        uint64_t ns = now_ns();
        if (!s->delay) {
            uint64_t block = (uint64_t)(frames * 1e9 / rate);
            s->delay = ns - s->first > block ? ns - s->first : block;   // a short first hit can end before startup completes
        }
        for (int m = 0; m < 2; m++) haptics_render(&s->side[m], (float *)b->mData + 2 + m, 4, frames, ns - s->delay, rate, 1, 1);
        atomic_store(&s->playedThrough, ns - s->delay + (uint64_t)(frames * 1e9 / rate));
        atomic_store(&s->rendered, ns);
    };
    if (AudioDeviceCreateIOProcIDWithBlock(&s->proc, s->audio, NULL, render) != noErr ||
        !grip_output_only(s->audio, s->proc) || atomic_load(&s->cancelled)) return NO;
    s->started = AudioDeviceStart(s->audio, s->proc) == noErr;
    return s->started;
}

static IOReturn grip_write(DmGripStream *s, const uint8_t *r, int n) {
    if (atomic_load(&s->cancelled)) return kIOReturnAborted;
    return IOHIDDeviceSetReport((__bridge IOHIDDeviceRef)s->device->pad, kIOHIDReportTypeOutput, r[0], r, n);
}

// A SetState with no allow bits returns the grips to audio mode without selecting a mic,
// changing lights, or setting trigger effects. macOS can put them back in motor mode.
static BOOL grip_wake(DmGripStream *s) {
    uint8_t r[BT_FIRST_SIZE] = { DS_USB_STATE_REPORT };
    int n;
    if (s->device->bluetooth) n = bt_control_report(r, s->seq++ & 15);
    else {
        IOHIDDeviceRef d = (__bridge IOHIDDeviceRef)s->device->pad;
        int size = [(__bridge NSNumber *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDMaxOutputReportSizeKey)) intValue];
        n = size >= DS_USB_STATE_LEN && size <= 64 ? size : DS_USB_STATE_LEN;
    }
    return grip_write(s, r, n) == kIOReturnSuccess;
}

static void grip_tick(DmGripStream *s) {
    if (atomic_load(&s->cancelled)) return;
    uint64_t ns = now_ns();
    if (ns >= s->control) {
        if (!grip_wake(s)) { grip_failed(s, "grip mode report failed"); return; }
        s->control = ns + (s->device->bluetooth ? 500 : 100) * NSEC_PER_MSEC;
    }
    if (s->device->bluetooth) {
        if (ns > s->due + BT_BLOCK_NS) s->due = ns;   // no burst after a stall
        if (!s->delay) s->delay = s->due - s->first;   // even if the first timer ran late
        float x[BT_PAIRS * 2];
        int8_t pcm[BT_PAIRS * 2];
        for (int i = 0; i < BT_PAIRS; i += BT_STEP)
            for (int m = 0; m < 2; m++)
                haptics_render(&s->side[m], x + 2 * i + m, 2, BT_STEP, s->due - s->delay + i * BT_BLOCK_NS / BT_PAIRS, BT_RATE, 1, 1);
        for (int i = 0; i < BT_PAIRS * 2; i++) pcm[i] = (int8_t)lroundf(fminf(fmaxf(x[i], -1), 1) * 127);
        uint8_t r[BT_FIRST_SIZE];
        int n = bt_sound_report(r, s->index, s->seq++ & 15, pcm);
        uint64_t before = now_ns();
        IOReturn result = grip_write(s, r, n);
        s->held += ((now_ns() - before) / 1e6 - s->held) * 0.1;
        if (result == kIOReturnSuccess) {
            s->index++; s->failures = 0;
            atomic_store(&s->playedThrough, s->due - s->delay + BT_BLOCK_NS);
        } else if (++s->failures >= BT_FAILS) { grip_failed(s, "Bluetooth reports failed"); return; }
        if (s->held >= BT_SLOW_MS) { grip_failed(s, "Bluetooth too slow for HD rumble"); return; }
        s->due += BT_BLOCK_NS;
    } else {
        uint64_t last = atomic_load(&s->rendered);
        if (ns > last + NSEC_PER_SEC / 2) { grip_failed(s, "USB audio stopped"); return; }
        s->due = s->control;
    }
    uint64_t end = atomic_load(&s->stopAfter);
    if (end && atomic_load(&s->playedThrough) >= end) grip_drained(s, end);
    ns = now_ns();
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, s->due > ns ? (int64_t)(s->due - ns) : 0), s->device->writer, ^{ grip_tick(s); });
}

static void grip_start(DmGripStream *s) {
    if (atomic_load(&s->cancelled)) return;
    if (IOHIDDeviceOpen((__bridge IOHIDDeviceRef)s->device->pad, kIOHIDOptionsTypeNone) != kIOReturnSuccess) {
        grip_failed(s, "HID open failed"); return;
    }
    s->opened = YES;
    if (!grip_wake(s)) { grip_failed(s, "grip mode unavailable"); return; }
    uint64_t ns = now_ns();
    if (s->device->bluetooth) {
        s->control = ns + 500 * NSEC_PER_MSEC;
        s->due = ns + BT_BLOCK_NS;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, BT_BLOCK_NS), s->device->writer, ^{ grip_tick(s); });
    } else {
        atomic_store(&s->rendered, ns);
        if (!grip_start_audio(s)) { grip_failed(s, "USB audio unavailable"); return; }
        s->control = ns + 100 * NSEC_PER_MSEC;
        grip_tick(s);
    }
}

// The rumble queue owns the mapping, the last unscaled value and all transitions to and from Core Haptics.
static NSMapTable<GCController *, DmGripDevice *> *gripDevices;
static IOHIDManagerRef gripManager;
static dispatch_queue_t gripDiscovery;
static _Atomic uint64_t gripScan;
typedef struct {
    DmGripDevice *device;
    DmGripStream *stream;
    dm_haptic_state last;
    uint64_t generation;
    unsigned retry;
    BOOL fallback;
} grip_output;
static grip_output grips[DM_PLAYERS];

static void grip_stop(int p) {
    grip_output *o = &grips[p];
    DmGripStream *s = o->stream;
    if (!s) return;
    atomic_store(&s->cancelled, YES);
    o->stream = nil;
    dispatch_group_async(erm_hid_grp(), s->device->writer, ^{ grip_close(s); });
}

static void grip_drained(DmGripStream *s, uint64_t end) {
    dispatch_async(queue, ^{
        if (grips[s->player].stream == s && atomic_load(&s->stopAfter) == end) grip_stop(s->player);
    });
}

static BOOL grip_apply(dm_haptic_state state);
static void grip_replay(int p) {
    dm_haptic_state last = grips[p].last;
    if (last.epoch && last.epoch == dm_haptics_epoch(p) && !grip_apply(last)) apply_engines(last, channels[p]);
}

static void grip_failed(DmGripStream *s, const char *why) {
    if (atomic_exchange(&s->cancelled, YES)) return;
    dispatch_async(queue, ^{
        int p = s->player;
        grip_output *o = &grips[p];
        if (o->stream != s) return;   // already disconnected or replaced
        grip_stop(p);
        o->fallback = YES;
        unsigned wait = o->retry ?: BT_RETRY_S;
        o->retry = MIN(2 * wait, BT_RETRY_MAX_S);
        uint64_t gen = ++o->generation;
        fprintf(stderr, "haptics: player %d DualSense %s, using Core Haptics for %u s\n", p + 1, why, wait);
        grip_replay(p);   // a held value need never arrive again
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, wait * (int64_t)NSEC_PER_SEC), queue, ^{
            if (o->generation != gen) return;
            o->fallback = NO;
            grip_replay(p);
        });
    });
}

static BOOL grip_apply(dm_haptic_state state) {
    int p = state.player;
    grip_output *o = &grips[p];
    if (state.epoch != o->last.epoch) grip_stop(p);
    o->last = state;
    if (!o->device || o->fallback) return NO;
    state = controller_bands(state);
    BOOL on = NO;
    for (int m = 0; m < 2; m++) on |= state.motor[m].amplitude_low > 0 || state.motor[m].amplitude_high > 0;
    DmGripStream *s = o->stream;
    if (!on && !s) {
        // Silence any fallback player. Combining the two unscaled bands could cross the cutoff.
        apply_engines(state, channels[p]);
        return YES;
    }
    BOOL start = !s;
    if (start) {
        for (DmRumbleChannel *c in channels[p]) [c stop];
        if (state.epoch != dm_haptics_epoch(p)) return YES;
        s = [DmGripStream new];
        s->device = o->device; s->player = p;
        o->stream = s;
    }
    uint64_t at = now_ns();
    for (int m = 0; m < 2; m++) {
        dm_vibration v = state.motor[m];
        if (!haptics_push(&s->side[m], (float[4]){ v.amplitude_low, v.frequency_low, v.amplitude_high, v.frequency_high }, at)) {
            grip_failed(s, "waveform queue full"); return YES;
        }
    }
    if (start) {
        s->first = at;
        dispatch_async(s->device->writer, ^{ grip_start(s); });
    }
    // Time the tail from playback. Opening a USB device can outlast an entire short effect.
    if (on) atomic_store(&s->stopAfter, 0);
    else if (!atomic_load(&s->stopAfter)) atomic_store(&s->stopAfter, at + BT_TAIL_MS * NSEC_PER_MSEC);
    return YES;
}

static void grip_route(int p, DmGripDevice *device, BOOL replacing) {
    grip_output *o = &grips[p];
    if (!replacing && o->device == device) return;
    BOOL availabilityChanged = (o->device == nil) != (device == nil);
    grip_stop(p);
    o->generation++; o->fallback = NO; o->retry = 0; o->device = device;
    if (replacing) o->last = (dm_haptic_state){ .player = p };
    else if (!channels[p].count && availabilityChanged) dm_haptics_route(p, device != nil);
    else grip_replay(p);
    if (device) fprintf(stderr, "haptics: player %d DualSense HD rumble (%s)\n", p + 1, device->bluetooth ? "Bluetooth" : "USB");
}

static IOHIDManagerRef grip_manager(void) {
    IOHIDManagerRef manager = IOHIDManagerCreate(NULL, kIOHIDManagerOptionIndependentDevices);
    if (!manager) return NULL;
    IOHIDManagerSetDeviceMatchingMultiple(manager, (__bridge CFArrayRef)@[
        @{@kIOHIDVendorIDKey: @(DS_VID), @kIOHIDProductIDKey: @(DS_PID), @kIOHIDGCSyntheticDeviceKey: @NO},
        @{@kIOHIDVendorIDKey: @(DS_VID), @kIOHIDProductIDKey: @(DS_EDGE_PID), @kIOHIDGCSyntheticDeviceKey: @NO}]);
    return manager;
}

static NSMutableDictionary<NSNumber *, id> *grip_inventory(NSSet *devices) {
    NSMutableDictionary<NSNumber *, id> *freePads = [NSMutableDictionary new];
    for (id pad in devices) {
        IOHIDDeviceRef d = (__bridge IOHIDDeviceRef)pad;
        if (IOHIDDeviceGetProperty(d, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue) continue;
        int page = [(__bridge NSNumber *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDPrimaryUsagePageKey)) intValue];
        int usage = [(__bridge NSNumber *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDPrimaryUsageKey)) intValue];
        NSString *tr = (__bridge NSString *)IOHIDDeviceGetProperty(d, CFSTR(kIOHIDTransportKey));
        if (page != 1 || (usage != 4 && usage != 5) || (![tr isEqual:@"USB"] && ![tr isEqual:@"Bluetooth"])) continue;
        uint64_t entry = 0;
        if (IORegistryEntryGetRegistryEntryID(IOHIDDeviceGetService(d), &entry) == KERN_SUCCESS && entry) freePads[@(entry)] = pad;
    }
    return freePads;
}

static DmGripDevice *grip_for(GCController *controller) {
    DmGripDevice *d = controller ? [gripDevices objectForKey:controller] : nil;
    return d && d->present ? d : nil;
}

// GameController and HID can report the same two removals in opposite orders. A lone
// survivor on either side of an ambiguous group cannot identify the other one.
static NSMutableSet<GCController *> *uncertainControllers;
static NSMutableSet<NSNumber *> *uncertainPads;
static void grip_observe(NSArray<GCController *> *connected, NSSet<NSNumber *> *entries, BOOL settled) {
    // Keep candidates from overtaken notifications until both HID inventories agree.
    // Two successive singleton snapshots can describe two different pads.
    static NSMutableSet *newPads, *newControllers;
    if (!newPads) { newPads = [NSMutableSet new]; newControllers = [NSMutableSet new]; }
    [newPads unionSet:entries];
    for (GCController *c in connected)
        if ([c.productCategory isEqualToString:GCProductCategoryDualSense] && ![gripDevices objectForKey:c]) [newControllers addObject:c];
    for (GCController *c in gripDevices) {
        NSNumber *entry = @([gripDevices objectForKey:c]->entry);
        if (![connected containsObject:c] && [entries containsObject:entry]) [uncertainPads addObject:entry];
        [newPads removeObject:entry];
    }
    if (newControllers.count > 1 || newPads.count > 1) {
        [uncertainControllers unionSet:newControllers];
        [uncertainPads unionSet:newPads];
    }
    if (settled) {
        [uncertainControllers intersectSet:[NSSet setWithArray:connected]];
        [uncertainPads intersectSet:entries];
        newPads = newControllers = nil;
    }
}

// GameController publishes no HID identifier. Keep known pairs across arrivals. Count
// even controllers still waiting to join, and only assign an unambiguous last pair.
static void grip_match(NSArray<GCController *> *connected, NSMutableDictionary<NSNumber *, id> *freePads, BOOL complete) {
    NSMapTable *pairs = [NSMapTable strongToStrongObjectsMapTable];
    NSUInteger count = 0;
    GCController *unpaired = nil;
    for (GCController *c in connected) {
        if (![c.productCategory isEqualToString:GCProductCategoryDualSense]) continue;
        DmGripDevice *known = [gripDevices objectForKey:c];
        if (known) {
            // HID removal may precede GameController disconnect. Remember the old pair so
            // another controller arriving in that gap cannot inherit a held vibration.
            [pairs setObject:known forKey:c];
            known->present = freePads[@(known->entry)] != nil;
            if (known->present) { [freePads removeObjectForKey:@(known->entry)]; continue; }
        }
        unpaired = c; count++;
    }
    if (complete && count == 1 && freePads.count == 1) {
        DmGripDevice *old = [pairs objectForKey:unpaired];
        NSNumber *entry = freePads.allKeys.firstObject;
        IOHIDDeviceRef pad = (__bridge IOHIDDeviceRef)freePads[entry];
        id serial = (__bridge id)IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDSerialNumberKey));
        if (![serial isKindOfClass:NSString.class] || ![serial length]) serial = nil;
        BOOL fresh = ![uncertainControllers containsObject:unpaired] && ![uncertainPads containsObject:entry];
        if (old ? serial && [old->serial isEqualToString:serial] : fresh) {
            DmGripDevice *d = [DmGripDevice new];
            d->entry = entry.unsignedLongLongValue; d->present = YES;
            d->pad = freePads[entry]; d->serial = [serial copy];
            d->bluetooth = [(__bridge NSString *)IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDTransportKey)) isEqual:@"Bluetooth"];
            d->writer = dispatch_queue_create("dm.rumble.dualsense", DISPATCH_QUEUE_SERIAL);
            [pairs setObject:d forKey:unpaired];
        }
    }
    gripDevices = pairs;
    for (int p = 0; p < DM_PLAYERS; p++) if (controllers[p] && !sinks[p])
        grip_route(p, grip_for(controllers[p]), NO);
}

static void grip_scan(GCController *gone) {
    uint64_t scan = atomic_fetch_add(&gripScan, 1) + 1;
    dispatch_block_t capture = ^{
        NSMutableArray *connected = [GCController.controllers mutableCopy];
        if (gone) [connected removeObjectIdenticalTo:gone];   // still listed during the disconnect notification
        NSSet *devices = CFBridgingRelease(IOHIDManagerCopyDevices(gripManager));
        dispatch_async(gripDiscovery, ^{ @autoreleasepool {
            NSMutableSet *observed = [NSMutableSet setWithArray:grip_inventory(devices).allKeys];
            // The manager may have received B's HID notification while GameController only knows A.
            // The registry already has A's service. Require the live snapshot and the notified set
            // to agree before assigning any new pair, and discard a scan overtaken by another event.
            IOHIDManagerRef current = scan == atomic_load(&gripScan) ? grip_manager() : NULL;
            NSSet *live = current ? CFBridgingRelease(IOHIDManagerCopyDevices(current)) : nil;
            NSMutableDictionary *pads = grip_inventory(live);
            NSSet *entries = [NSSet setWithArray:pads.allKeys];
            BOOL complete = current && [entries isEqualToSet:observed];
            if (current) CFRelease(current);
            [observed unionSet:entries];
            dispatch_async(queue, ^{
                BOOL latest = scan == atomic_load(&gripScan);
                grip_observe(connected, observed, latest && complete);
                if (latest) grip_match(connected, pads, complete);
            });
        } });
    };
    if (NSThread.isMainThread) capture();
    else dispatch_async(dispatch_get_main_queue(), capture);
}
static void grip_changed(void *ctx, IOReturn result, void *sender, IOHIDDeviceRef device) {
    (void)ctx; (void)result; (void)sender; (void)device;
    grip_scan(nil);
}
static void grip_init(void) {
    gripDiscovery = dispatch_queue_create("dm.rumble.discovery", DISPATCH_QUEUE_SERIAL);
    gripManager = grip_manager();
    if (!gripManager) return;
    uncertainControllers = [NSMutableSet new];
    uncertainPads = [NSMutableSet new];
    IOHIDManagerRegisterDeviceMatchingCallback(gripManager, grip_changed, NULL);
    IOHIDManagerRegisterDeviceRemovalCallback(gripManager, grip_changed, NULL);
    IOHIDManagerScheduleWithRunLoop(gripManager, CFRunLoopGetMain(), kCFRunLoopCommonModes);
    for (NSString *name in @[GCControllerDidConnectNotification, GCControllerDidDisconnectNotification])
        [NSNotificationCenter.defaultCenter addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *n) {
            grip_scan([n.name isEqualToString:GCControllerDidDisconnectNotification] ? n.object : nil);
        }];
    // A cable's HID service can appear before its sound device. Recover a held effect as
    // soon as Core Audio publishes the device, without waiting for a new guest value.
    AudioObjectPropertyAddress a = { kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain };
    AudioObjectAddPropertyListenerBlock(kAudioObjectSystemObject, &a, queue, ^(UInt32 n, const AudioObjectPropertyAddress *changed) {
        (void)n; (void)changed;
        for (int p = 0; p < DM_PLAYERS; p++) {
            grip_output *o = &grips[p];
            if (o->fallback && o->device && !o->device->bluetooth) {
                o->generation++; o->fallback = NO; o->retry = 0;
                grip_replay(p);
            }
        }
    });
    grip_scan(nil);
}
