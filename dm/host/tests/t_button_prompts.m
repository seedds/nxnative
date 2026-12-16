// Exercise the shared Mac/iOS selector without a controller or a game.
#import <Foundation/Foundation.h>
#include <assert.h>
#define LOG(...) fprintf(stderr, __VA_ARGS__), fputc('\n', stderr)
#include "../button_prompts.h"

int main(void) {
    @autoreleasepool {
        assert([prompt_controller(GCProductCategoryDualShock4) isEqual:@"ps4"]);
        assert([prompt_controller(GCProductCategoryDualSense) isEqual:@"ps5"]);
        assert([prompt_controller(GCProductCategoryXboxOne) isEqual:@"xbox"]);
        assert(!prompt_controller(@"Switch Pro Controller"));
        assert([prompt_hid_family(0x054c, 0x09cc, @"Wireless Controller") isEqual:@"ps4"]);
        assert([prompt_hid_family(0x054c, 0x05c4, nil) isEqual:@"ps4"]);
        assert([prompt_hid_family(0x054c, 0x0ce6, nil) isEqual:@"ps5"]);
        assert([prompt_hid_family(0x045e, 0, @"Xbox Wireless Controller") isEqual:@"xbox"]);
        assert(!prompt_hid_family(0x045e, 0, @"GamePad-1"));
        assert(!prompt_hid_family(0x057e, 0x2009, @"Pro Controller"));
        assert([prompt_mapping(NULL, 0) isEqual:@"0123456789abcdef"]);
        assert([prompt_mapping("a=b,B=A", 1) isEqual:@"0132456789abcdef"]);
        assert([prompt_mapping("A=L,L=A", 1) isEqual:@"1632450789abcdef"]);
        assert(!prompt_mapping("A=B", 0) && !prompt_mapping("Y=none", 0));
        assert(!prompt_mapping("bogus", 0));

        NSString *root = [NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
        NSString *base = [root stringByAppendingPathComponent:@"build/ps4/1032456789abcdef"];
        NSString *rom = [base stringByAppendingPathComponent:@"romfs"];
        NSFileManager *fm = NSFileManager.defaultManager;
        assert([fm createDirectoryAtPath:rom withIntermediateDirectories:YES attributes:nil error:nil]);
        assert([@"4\ticons\n" writeToFile:[base stringByAppendingPathComponent:@"files.tsv"] atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        NSString *font = [root stringByAppendingPathComponent:@"buttons_ps_1032.ttf"];
        assert([fm createFileAtPath:font contents:nil attributes:nil]);
        setenv("DM_FONT_DIR", root.fileSystemRepresentation, 1);
        setenv("DM_PAD_LETTERS", "1", 1);
        unsetenv("DM_SHARED_FONT_EXT");
        unsetenv("DM_PAD_MAP");
        unsetenv("DM_ROMFS_OVERLAY");
        button_prompts_start("build", "original", root.fileSystemRepresentation);
        assert(!getenv("DM_SHARED_FONT_EXT"));
        button_prompts_start("build", "ps4", root.fileSystemRepresentation);
        assert(!getenv("DM_ROMFS_OVERLAY"));   // incomplete transfer
        const char *selected = getenv("DM_SHARED_FONT_EXT");
        assert(selected && !strcmp(selected, font.fileSystemRepresentation));
        assert([fm createFileAtPath:[rom stringByAppendingPathComponent:@"icons"] contents:[@"1234" dataUsingEncoding:NSUTF8StringEncoding] attributes:nil]);
        button_prompts_start("other", "ps4", root.fileSystemRepresentation);
        assert(!getenv("DM_ROMFS_OVERLAY"));
        setenv("DM_ROMFS_OVERLAY", root.fileSystemRepresentation, 1);
        setenv("DM_SHARED_FONT_EXT", "explicit.ttf", 1);
        button_prompts_start("build", "ps4", root.fileSystemRepresentation);
        selected = getenv("DM_SHARED_FONT_EXT");
        assert(selected && !strcmp(selected, "explicit.ttf"));
        const char *overlay = getenv("DM_ROMFS_OVERLAY");
        assert((overlay && [@(overlay) isEqual:[NSString stringWithFormat:@"%@:%@", root, rom]]));
        assert([fm createFileAtPath:[root stringByAppendingPathComponent:@"icons"] contents:nil attributes:nil]);
        assert(!prompt_complete(base, root));
        assert([fm removeItemAtPath:root error:nil]);
        puts("button prompts: passed");
    }
}
