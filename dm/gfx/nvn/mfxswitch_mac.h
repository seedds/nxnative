// Called once in the rendering process before the first scaler.
#include <sys/stat.h>
#include <errno.h>
#import <Foundation/Foundation.h>
#include <dlfcn.h>

// Keep /private in canonical names, as pwd -P and Python's Path.resolve do.
static NSString *mfxswitch_real(NSString *path) {
    char resolved[PATH_MAX];
    return realpath(path.fileSystemRepresentation, resolved) ? @(resolved) : nil;
}

static void mfxswitch_load(void) {
    const char *enabled = getenv("DM_MFXSWITCH");
    if (!enabled || strcmp(enabled, "1")) return;

    NSFileManager *fm = NSFileManager.defaultManager;
    NSString *machine = @"/Library/Application Support/MFXSwitch";
    NSString *registry = [NSHomeDirectory() stringByAppendingPathComponent:machine];
    struct stat st;
    // Even a dangling user default shadows the machine default.
    if (lstat([registry stringByAppendingPathComponent:@"default"].fileSystemRepresentation, &st)) {
        if (errno != ENOENT) return;
        registry = machine;
    }
    NSString *link = [fm destinationOfSymbolicLinkAtPath:[registry stringByAppendingPathComponent:@"default"] error:nil];
    NSString *key = link.lastPathComponent;
    if (!key.length || ![link isEqualToString:[@"providers/" stringByAppendingString:key]] ||
        ![key containsString:@"."] || [key hasPrefix:@"."] || [key hasSuffix:@"."] || [key containsString:@".."] ||
        [key rangeOfString:@"[^a-zA-Z0-9.-]" options:NSRegularExpressionSearch].location != NSNotFound) return;
    NSString *root = mfxswitch_real([registry stringByAppendingPathComponent:link]);
    if (!root || [root containsString:@":"]) return;
    NSString *manifest = mfxswitch_real([root stringByAppendingPathComponent:@"manifest.json"]);
    NSString *library = mfxswitch_real([root stringByAppendingPathComponent:@"lib/libMFXSwitch.dylib"]);
    NSString *prefix = [root stringByAppendingString:@"/"];
    if (![manifest hasPrefix:prefix] || !library || [library containsString:@":"]) return;
    if (![library hasPrefix:prefix]) {
        // A bundled provider can share its dylib with sibling variants.
        NSString *app = root;
        while (app.length > 1 && ![app.pathExtension isEqualToString:@"app"])
            app = app.stringByDeletingLastPathComponent;
        if (app.length <= 1 || ![library hasPrefix:[app stringByAppendingString:@"/Contents/Frameworks/"]]) return;
    }
    NSData *data = [NSData dataWithContentsOfFile:manifest];
    NSDictionary *m = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
    if (![m isKindOfClass:NSDictionary.class]) return;
    NSNumber *schema = m[@"schemaVersion"];
    if (![schema isKindOfClass:NSNumber.class] || CFGetTypeID((__bridge CFTypeRef)schema) != CFNumberGetTypeID() ||
        CFNumberIsFloatType((__bridge CFNumberRef)schema) || ![schema isEqual:@1] ||
        ![key isEqual:m[@"id"]] || ![m[@"name"] isKindOfClass:NSString.class] || ![m[@"name"] length] ||
        ![m[@"overrides"] isKindOfClass:NSArray.class] || ![m[@"overrides"] containsObject:@"temporal-upscaling"]) return;
    // dyld enforces architecture and the host's signing policy. Never unload a hook.
    if (dlopen(library.fileSystemRepresentation, RTLD_NOW | RTLD_LOCAL))
        fprintf(stderr, "MFXSwitch: loaded %s\n", key.UTF8String);
    else fprintf(stderr, "MFXSwitch: using system MetalFX (%s)\n", dlerror());
}
