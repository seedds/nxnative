// A pack is a set of RomFS overlays, keyed by the main build, controller and effective
// physical-to-game mapping. Select once before the game opens its UI files. Changing
// a mounted folder later would mix cached glyphs and layouts from different bindings.
#pragma once
#import <GameController/GameController.h>
#include "input_map.h"
#include <unistd.h>

static inline NSString *prompt_controller(NSString *category) {
    if ([category isEqualToString:GCProductCategoryDualShock4]) return @"ps4";
    if ([category isEqualToString:GCProductCategoryDualSense]) return @"ps5";
    if ([category isEqualToString:GCProductCategoryXboxOne]) return @"xbox";
    return nil;
}

#if TARGET_OS_OSX
#import <GameController/GCSyntheticDeviceKeys.h>
#import <IOKit/hid/IOHIDManager.h>
#include "dualsense_mic.h"

static inline NSString *prompt_hid_family(int vendor, int product, NSString *name) {
    if (vendor == 0x054c && (product == 0x05c4 || product == 0x09cc || product == 0x0ba0)) return @"ps4";
    if (ds_is_dualsense_vid_pid(vendor, product)) return @"ps5";
    if (vendor == 0x045e && [name localizedCaseInsensitiveContainsString:@"Xbox"]) return @"xbox";
    return nil;
}

// The first GameController connection can arrive after the RomFS mount, or
// after a command-line launcher has exited. Take a synchronous snapshot of
// already attached pads without opening them or starting a second input path.
static inline NSString *prompt_mac_attached(void) {
    IOHIDManagerRef manager = IOHIDManagerCreate(NULL, kIOHIDManagerOptionIndependentDevices);
    if (!manager) return nil;
    IOHIDManagerSetDeviceMatchingMultiple(manager, (__bridge CFArrayRef)@[
        @{@kIOHIDDeviceUsagePageKey: @(kHIDPage_GenericDesktop), @kIOHIDDeviceUsageKey: @(kHIDUsage_GD_GamePad)},
        @{@kIOHIDDeviceUsagePageKey: @(kHIDPage_GenericDesktop), @kIOHIDDeviceUsageKey: @(kHIDUsage_GD_Joystick)}
    ]);
    NSSet *devices = CFBridgingRelease(IOHIDManagerCopyDevices(manager));
    NSString *face = nil;
    for (id item in devices) {
        IOHIDDeviceRef pad = (__bridge IOHIDDeviceRef)item;
        if (IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDGCSyntheticDeviceKey)) == kCFBooleanTrue) continue;
        NSNumber *vendor = (__bridge NSNumber *)IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDVendorIDKey));
        NSNumber *product = (__bridge NSNumber *)IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDProductIDKey));
        NSString *name = (__bridge NSString *)IOHIDDeviceGetProperty(pad, CFSTR(kIOHIDProductKey));
        NSString *family = prompt_hid_family(vendor.intValue, product.intValue, name);
        // A set has no player order. Never guess between different controllers.
        if (!family || (face && ![face isEqualToString:family])) { face = nil; break; }
        face = family;
    }
    CFRelease(manager);
    return face;
}
#endif

static inline NSString *prompt_auto_face(void) {
    for (GCController *pad in GCController.controllers)
        if (pad.extendedGamepad) return prompt_controller(pad.productCategory);
#if TARGET_OS_OSX
    return prompt_mac_attached();
#else
    return nil;
#endif
}

// Physical order is the Switch's positional order (right, bottom, top, left, ...).
// A face button swap happens before the user's full-pad map, as in pad_apple.h.
static inline NSString *prompt_mapping(const char *spec, int letters) {
    pad_map m;
    pad_map_default(&m);
    if (im_parse(spec, im_pad_source, im_pad_one, &m, 0)) return nil;
    char key[IM_BUTTONS + 1] = {0};
    unsigned seen = 0;
    for (int i = 0; i < IM_BUTTONS; ++i) {
        int8_t b = m.to[letters && i < 4 ? i ^ 1 : i];
        if (b < 0 || (seen & (1u << b))) return nil;
        seen |= 1u << b;
        key[i] = "0123456789abcdef"[b];
    }
    return @(key);
}

// The marker is published last. Check sizes as well, since a folder copied to a
// phone can arrive out of order. A higher-priority mod wins as a unit, including
// its resource size table. Never load half a pack over a modified UI.
static inline BOOL prompt_complete(NSString *folder, NSString *mods) {
    NSString *index = [NSString stringWithContentsOfFile:[folder stringByAppendingPathComponent:@"files.tsv"]
                                               encoding:NSUTF8StringEncoding error:nil];
    NSArray *roots = [mods componentsSeparatedByString:@":"];
    NSFileManager *fm = NSFileManager.defaultManager;
    int count = 0;
    for (NSString *line in [index componentsSeparatedByString:@"\n"]) {
        if (!line.length) continue;
        NSArray<NSString *> *fields = [line componentsSeparatedByString:@"\t"];
        if (fields.count != 2 || !fields[1].length || fields[1].absolutePath || [fields[1].pathComponents containsObject:@".."]) return NO;
        NSString *path = [[folder stringByAppendingPathComponent:@"romfs"] stringByAppendingPathComponent:fields[1]];
        NSDictionary *a = [fm attributesOfItemAtPath:path error:nil];
        if (![a.fileType isEqualToString:NSFileTypeRegular] || fields[0].longLongValue <= 0 || [a fileSize] != (unsigned long long)fields[0].longLongValue) return NO;
        for (NSString *root in roots)
            if (root.length && [fm fileExistsAtPath:[root stringByAppendingPathComponent:fields[1]]]) return NO;
        count++;
    }
    return count > 0;
}

static inline void button_prompts_start(const char *build, const char *choice, const char *dir) {
    @autoreleasepool {
        if (choice && !strcmp(choice, "original")) return;
        NSString *root = dir && *dir ? @(dir) : nil;
#if TARGET_OS_IPHONE
        if (!root) root = [NSHomeDirectory() stringByAppendingPathComponent:@"Documents/prompts"];
#else
        if (!root && getenv("DM_ROOT")) root = [@(getenv("DM_ROOT")) stringByAppendingPathComponent:@"prompts"];
#endif

        NSString *face = choice && *choice ? @(choice) : @"auto";
        if ([face isEqualToString:@"auto"]) {
#if !TARGET_OS_IPHONE
            if (!getenv("DM_WINDOW")) return;   // keep windowless runs independent of connected devices
#endif
            face = prompt_auto_face();
            if (!face) LOG("button prompts: no unambiguous supported controller at launch, keeping original");
        }
        if (!face || ![@[@"ps4", @"ps5", @"xbox"] containsObject:face]) return;
        NSString *key = prompt_mapping(getenv("DM_PAD_MAP"), dm_pad_letters());
        // Shared type 5 and WebKit both honour DM_SHARED_FONT_EXT. Explicit fonts
        // win. Use a generated font only when its entire mapping matches.
        const char *fonts = getenv("DM_FONT_DIR");
        if (fonts && *fonts && !getenv("DM_SHARED_FONT_EXT") &&
            ([key isEqualToString:@"0123456789abcdef"] || [key isEqualToString:@"1032456789abcdef"])) {
            NSString *family = [face hasPrefix:@"ps"] ? @"ps" : @"xbox";
            NSString *name = [NSString stringWithFormat:@"buttons_%@_%@.ttf", family, [key substringToIndex:4]];
            NSString *file = [@(fonts) stringByAppendingPathComponent:name];
            if (access(file.fileSystemRepresentation, R_OK) == 0) setenv("DM_SHARED_FONT_EXT", file.fileSystemRepresentation, 0);
        }
        if (!root || !build || !*build) return;
        NSString *packs = [root stringByAppendingPathComponent:@(build)];
        if (![NSFileManager.defaultManager fileExistsAtPath:packs]) return;
        NSString *folder = key ? [[packs stringByAppendingPathComponent:face] stringByAppendingPathComponent:key] : nil;
        const char *old = getenv("DM_ROMFS_OVERLAY");
        NSString *mods = old ? @(old) : @"";
        if (!folder || !prompt_complete(folder, mods) || [folder containsString:@":"]) {
            LOG("button prompts: %s pack missing, incomplete, conflicting or unmapped, keeping original", face.UTF8String);
            return;
        }
        NSString *path = [folder stringByAppendingPathComponent:@"romfs"];
        if (mods.length) path = [NSString stringWithFormat:@"%@:%@", mods, path];
        if (strlen(path.fileSystemRepresentation) >= 4096 || setenv("DM_ROMFS_OVERLAY", path.fileSystemRepresentation, 1))
            LOG("[RED] button prompts: cannot set RomFS overlay");
        else LOG("button prompts: %s (%s)", face.UTF8String, key.UTF8String);
    }
}
