// Check Apple CAMetalLayer SDR <-> HDR configuration (../front_hdr_apple.h):
//   - SDR setup labels BGRA8Unorm as kCGColorSpaceSRGB with EDR disabled.
//   - HDR setup switches to RGBA16Float with EDR enabled and kCGColorSpaceExtendedLinearSRGB.
//   - Returning to SDR restores BGRA8Unorm, EDR disabled, and kCGColorSpaceSRGB (never NULL).
//   - Applying either mode overwrites an unmatched (NULL) or Display P3 color space.
#import "../front_hdr_apple.h"
#import "../front_mac_prefs.h"
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static int cs_is(CGColorSpaceRef cs, CFStringRef name) {
    if (!cs) return 0;
    CGColorSpaceRef want = CGColorSpaceCreateWithName(name);
    int eq = want && CFEqual(cs, want);
    if (want) CGColorSpaceRelease(want);
    return eq;
}

int main(void) {
    @autoreleasepool {
        CAMetalLayer *layer = [CAMetalLayer layer];
        layer.device = MTLCreateSystemDefaultDevice();
        CHECK(layer != nil, "CAMetalLayer created");

        // Initial SDR configuration
        front_hdr_layer_apply(layer, 0);
        CHECK(layer.pixelFormat == MTLPixelFormatBGRA8Unorm, "initial SDR pixelFormat is BGRA8Unorm");
        CHECK(layer.wantsExtendedDynamicRangeContent == NO, "initial SDR disables EDR");
        CHECK(layer.colorspace != NULL, "initial SDR colorspace is non-NULL");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceSRGB), "initial SDR colorspace is kCGColorSpaceSRGB");

        // SDR -> HDR
        front_hdr_layer_apply(layer, 1);
        CHECK(layer.pixelFormat == MTLPixelFormatRGBA16Float, "HDR pixelFormat is RGBA16Float");
        CHECK(layer.wantsExtendedDynamicRangeContent == YES, "HDR enables EDR");
        CHECK(layer.colorspace != NULL, "HDR colorspace is non-NULL");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceExtendedLinearSRGB), "HDR colorspace is kCGColorSpaceExtendedLinearSRGB");

        // HDR -> SDR round trip (must restore kCGColorSpaceSRGB, never NULL)
        front_hdr_layer_apply(layer, 0);
        CHECK(layer.pixelFormat == MTLPixelFormatBGRA8Unorm, "return to SDR pixelFormat is BGRA8Unorm");
        CHECK(layer.wantsExtendedDynamicRangeContent == NO, "return to SDR disables EDR");
        CHECK(layer.colorspace != NULL, "return to SDR colorspace is non-NULL");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceSRGB), "return to SDR colorspace is kCGColorSpaceSRGB");

        // Second round trip and idempotent re-apply
        front_hdr_layer_apply(layer, 1);
        front_hdr_layer_apply(layer, 1);
        CHECK(layer.pixelFormat == MTLPixelFormatRGBA16Float, "repeated HDR keeps RGBA16Float");
        CHECK(layer.wantsExtendedDynamicRangeContent == YES, "repeated HDR keeps EDR enabled");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceExtendedLinearSRGB), "repeated HDR keeps kCGColorSpaceExtendedLinearSRGB");

        front_hdr_layer_apply(layer, 0);
        front_hdr_layer_apply(layer, 0);
        CHECK(layer.pixelFormat == MTLPixelFormatBGRA8Unorm, "repeated SDR keeps BGRA8Unorm");
        CHECK(layer.wantsExtendedDynamicRangeContent == NO, "repeated SDR keeps EDR disabled");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceSRGB), "repeated SDR keeps kCGColorSpaceSRGB");

        // Recovery from Display P3 (old #3216 state) and NULL (unmatched state)
        CGColorSpaceRef p3 = CGColorSpaceCreateWithName(kCGColorSpaceExtendedLinearDisplayP3);
        layer.pixelFormat = MTLPixelFormatRGBA16Float;
        layer.wantsExtendedDynamicRangeContent = YES;
        layer.colorspace = p3;
        CGColorSpaceRelease(p3);
        front_hdr_layer_apply(layer, 0);
        CHECK(layer.pixelFormat == MTLPixelFormatBGRA8Unorm, "recovery from ExtLinP3 to SDR sets BGRA8Unorm");
        CHECK(cs_is(layer.colorspace, kCGColorSpaceSRGB), "recovery from ExtLinP3 to SDR restores kCGColorSpaceSRGB");

        layer.colorspace = NULL;
        front_hdr_layer_apply(layer, 0);
        CHECK(cs_is(layer.colorspace, kCGColorSpaceSRGB), "recovery from NULL to SDR restores kCGColorSpaceSRGB");

        layer.colorspace = NULL;
        front_hdr_layer_apply(layer, 1);
        CHECK(cs_is(layer.colorspace, kCGColorSpaceExtendedLinearSRGB), "recovery from NULL to HDR sets kCGColorSpaceExtendedLinearSRGB");

        // NULL layer guard and log-name formatting
        front_hdr_layer_apply(nil, 0);
        front_hdr_layer_apply(nil, 1);
        char buf[96];
        CHECK(!strcmp(front_hdr_space_name(NULL, buf, sizeof buf), "none (not colour-matched)"), "NULL space log name");
        CGColorSpaceRef srgb = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CHECK(!strcmp(front_hdr_space_name(srgb, buf, sizeof buf), "kCGColorSpaceSRGB"), "sRGB space log name");
        CGColorSpaceRelease(srgb);
        CGColorSpaceRef ext = CGColorSpaceCreateWithName(kCGColorSpaceExtendedLinearSRGB);
        CHECK(!strcmp(front_hdr_space_name(ext, buf, sizeof buf), "kCGColorSpaceExtendedLinearSRGB"), "extended linear sRGB space log name");
        CGColorSpaceRelease(ext);

        // Shared dm/launcher.json saved-choice persistence (front_mac_prefs.h: DM_HDR and DM_AUDIO_MUTE)
        NSString *domStr = [NSString stringWithFormat:@"org.nxnative.test.front-prefs.%d.%@", getpid(), NSUUID.UUID.UUIDString];
        CFStringRef dom = (__bridge CFStringRef)domStr;
        NSString *tmpPath = [NSTemporaryDirectory() stringByAppendingPathComponent:domStr];
        NSURL *tmpDir = [NSURL fileURLWithPath:tmpPath isDirectory:YES];
        [[NSFileManager defaultManager] createDirectoryAtURL:tmpDir withIntermediateDirectories:YES attributes:nil error:nil];
        NSURL *jsonURL = [NSURL fileURLWithPath:[tmpPath stringByAppendingPathComponent:@"launcher.json"]];
        NSString *noNative = @"{\"schema\":1,\"game\":\"0100000000000000\",\"settings\":["
            @"{\"env\":\"DM_HDR\",\"kind\":\"choice\",\"default\":\"0\",\"options\":[[\"0\",\"Off\"],[\"1\",\"BT.2446\"]]},"
            @"{\"env\":\"DM_AUDIO_MUTE\",\"kind\":\"toggle\",\"default\":\"0\",\"on\":\"1\",\"off\":\"0\"}"
            @"]}";
        NSString *withNative = @"{\"schema\":1,\"game\":\"0100000000000000\",\"settings\":["
            @"{\"env\":\"DM_HDR\",\"kind\":\"choice\",\"default\":\"0\",\"options\":[[\"0\",\"Off\"],[\"1\",\"BT.2446\"],[\"2\",\"Game's HDR\"]]},"
            @"{\"env\":\"DM_PRESENT_FILTER\",\"kind\":\"choice\",\"default\":\"off\",\"options\":[[\"off\",\"Off\"],[\"crt\",\"CRT Scanlines\"],[\"mono\",\"Noir (B&W)\"]]},"
            @"{\"env\":\"DM_AUDIO_MUTE\",\"kind\":\"toggle\",\"default\":\"0\",\"on\":\"1\",\"off\":\"0\"}"
            @"]}";
        NSString *(^readPref)(CFStringRef) = ^NSString *(CFStringRef key) {
            CFPropertyListRef v = CFPreferencesCopyAppValue(key, dom);
            NSString *s = (v && CFGetTypeID(v) == CFStringGetTypeID()) ? [(__bridge NSString *)v copy] : nil;
            if (v) CFRelease(v);
            return s;
        };

        unsetenv("DM_SAVED_CHOICES");
        [noNative writeToURL:jsonURL atomically:YES encoding:NSUTF8StringEncoding error:nil];
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_HDR", @"1", @"1") == FRONT_MAC_SAVE_PERSISTED, "HDR BT.2446 persists from launcher.json");
        CHECK([readPref(CFSTR("launcher.DM_HDR")) isEqualToString:@"1"], "launcher.DM_HDR stored as 1");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_HDR", @"2", @"2") == FRONT_MAC_SAVE_UNLISTED, "unoffered Game's HDR (2) is rejected");
        CHECK([readPref(CFSTR("launcher.DM_HDR")) isEqualToString:@"1"], "rejected Game's HDR leaves stored value intact");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_HDR", @"0", nil) == FRONT_MAC_SAVE_PERSISTED, "HDR Off clears stored preference");
        CHECK(readPref(CFSTR("launcher.DM_HDR")) == nil, "launcher.DM_HDR removed when Off");

        [withNative writeToURL:jsonURL atomically:YES encoding:NSUTF8StringEncoding error:nil];
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_HDR", @"2", @"2") == FRONT_MAC_SAVE_PERSISTED, "offered Game's HDR (2) persists");
        CHECK([readPref(CFSTR("launcher.DM_HDR")) isEqualToString:@"2"], "launcher.DM_HDR stored as 2");

        setenv("DM_SAVED_CHOICES", "0", 1);
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_HDR", @"0", nil) == FRONT_MAC_SAVE_IGNORED, "DM_SAVED_CHOICES=0 ignores HDR Off persistence");
        CHECK([readPref(CFSTR("launcher.DM_HDR")) isEqualToString:@"2"], "DM_SAVED_CHOICES=0 keeps prior launcher.DM_HDR");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_AUDIO_MUTE", nil, @"1") == FRONT_MAC_SAVE_IGNORED, "DM_SAVED_CHOICES=0 ignores mute persistence");
        CHECK(readPref(CFSTR("launcher.DM_AUDIO_MUTE")) == nil, "DM_SAVED_CHOICES=0 leaves launcher.DM_AUDIO_MUTE unset");
        unsetenv("DM_SAVED_CHOICES");

        CHECK(front_mac_save_choice(jsonURL, dom, "DM_AUDIO_MUTE", nil, @"1") == FRONT_MAC_SAVE_PERSISTED, "mute persists via shared launcher.json lookup");
        CHECK([readPref(CFSTR("launcher.DM_AUDIO_MUTE")) isEqualToString:@"1"], "launcher.DM_AUDIO_MUTE stored as 1");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_AUDIO_MUTE", nil, nil) == FRONT_MAC_SAVE_PERSISTED, "unmute clears stored preference");
        CHECK(readPref(CFSTR("launcher.DM_AUDIO_MUTE")) == nil, "launcher.DM_AUDIO_MUTE removed on unmute");

        CHECK(front_mac_save_choice(jsonURL, dom, "DM_PRESENT_FILTER", @"crt", @"crt") == FRONT_MAC_SAVE_PERSISTED, "screen filter crt persists from launcher.json");
        CHECK([readPref(CFSTR("launcher.DM_PRESENT_FILTER")) isEqualToString:@"crt"], "launcher.DM_PRESENT_FILTER stored as crt");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_PRESENT_FILTER", @"bogus", @"bogus") == FRONT_MAC_SAVE_UNLISTED, "unlisted screen filter is rejected");
        CHECK([readPref(CFSTR("launcher.DM_PRESENT_FILTER")) isEqualToString:@"crt"], "rejected screen filter keeps stored value");
        CHECK(front_mac_save_choice(jsonURL, dom, "DM_PRESENT_FILTER", @"off", nil) == FRONT_MAC_SAVE_PERSISTED, "screen filter off clears stored preference");
        CHECK(readPref(CFSTR("launcher.DM_PRESENT_FILTER")) == nil, "launcher.DM_PRESENT_FILTER removed when off");

        NSURL *missingURL = [NSURL fileURLWithPath:[tmpPath stringByAppendingPathComponent:@"missing.json"]];
        CHECK(front_mac_save_choice(missingURL, dom, "DM_HDR", @"1", @"1") == FRONT_MAC_SAVE_UNLISTED, "missing launcher.json returns unlisted");
        CHECK(front_mac_save_choice(jsonURL, NULL, "DM_HDR", @"1", @"1") == FRONT_MAC_SAVE_UNLISTED, "NULL bundle domain returns unlisted");

        CFPreferencesSetAppValue(CFSTR("launcher.DM_HDR"), NULL, dom);
        CFPreferencesSetAppValue(CFSTR("launcher.DM_AUDIO_MUTE"), NULL, dom);
        CFPreferencesSetAppValue(CFSTR("launcher.DM_PRESENT_FILTER"), NULL, dom);
        CFPreferencesAppSynchronize(dom);
        [[NSFileManager defaultManager] removeItemAtURL:tmpDir error:nil];

        printf("front hdr layer: %d checks, %d failed\n", checks, fails);
        return fails != 0;
    }
}
