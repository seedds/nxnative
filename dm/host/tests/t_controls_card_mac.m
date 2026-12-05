// The controls card (controls_card_mac.h), built without a game or a window: the built-in map's rows, DM_KEYMAP's changes (moved keys, the right stick on a key)
// and DM_MOUSE_STICK (the mouse as the right stick), the card inside a small window, and clicks passing through it to the game's view.
// DM_CONTROLS_CARD_CAPTURE=<folder> also draws the card over a stand-in picture into PNG files there (the pull request's screenshots), in an offscreen window.
#import "../controls_card_mac.h"
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static id keys_of(NSArray<NSArray *> *rows, NSString *label) {
    for (NSArray *r in rows) if ([r[0] isEqualToString:label]) return r[1];
    return nil;
}
static NSView *card_of(NSView *host) { return host.subviews.firstObject; }
// Every text of the card lies inside its insets
static int texts_inside(NSView *card, NSView *v, CGFloat inset) {
    if ([v isKindOfClass:NSTextField.class] && !NSContainsRect(NSInsetRect(card.bounds, inset, inset), [v convertRect:v.bounds toView:card])) return 0;
    for (NSView *s in v.subviews) if (!texts_inside(card, s, inset)) return 0;
    return 1;
}

static void capture(NSView *overlay, NSSize size, const char *dir, const char *name) {
    NSWindow *w = [[NSWindow alloc] initWithContentRect:NSMakeRect(-100000, -100000, size.width, size.height) styleMask:NSWindowStyleMaskBorderless backing:NSBackingStoreBuffered defer:NO];
    NSView *b = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, size.width, size.height)]; b.wantsLayer = YES;
    b.layer.backgroundColor = hq_color(0.25, 0.45, 0.35, 1).CGColor;
    w.contentView = b; overlay.frame = b.bounds; [b addSubview:overlay];
    [b layoutSubtreeIfNeeded]; [b displayIfNeeded];
    NSBitmapImageRep *rep = [b bitmapImageRepForCachingDisplayInRect:b.bounds];
    if (!rep) return;
    [b cacheDisplayInRect:b.bounds toBitmapImageRep:rep];
    NSString *path = [NSString stringWithFormat:@"%s/%s", dir, name];
    [[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:path atomically:YES];
    printf("t_controls_card_mac: wrote %s\n", path.UTF8String);
    [overlay removeFromSuperview];
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        key_map km; key_map_default(&km); mouse_stick ms; mouse_stick_default(&ms);
        NSArray<NSArray *> *rows = cc_rows(&km, &ms);
        // Letter names follow the keyboard layout; the test machine's is a QWERTY one, so the built-in map reads as input_map.h writes it
        CHECK([keys_of(rows, @"Left stick") isEqualToString:@"W  A  S  D"], "the left stick is WASD");
        CHECK([keys_of(rows, @"Right stick") isEqualToString:@"⇧↑  ⇧←  ⇧↓  ⇧→"], "the right stick is Shift and the arrows");
        CHECK([keys_of(rows, @"D-pad") isEqualToString:@"↑  ←  ↓  →"], "the D-pad is the arrows");
        CHECK([keys_of(rows, @"A") isEqualToString:@"J"] && [keys_of(rows, @"B") isEqualToString:@"K"] && [keys_of(rows, @"X") isEqualToString:@"U"] && [keys_of(rows, @"Y") isEqualToString:@"I"], "J K U I are A B X Y");
        CHECK([keys_of(rows, @"ZR") isEqualToString:@"C"] && [keys_of(rows, @"+") isEqualToString:@"Return"] && [keys_of(rows, @"Shake") isEqualToString:@"Space"], "ZR, + and Shake");
        CHECK([keys_of(rows, @"SL") isEqualToString:@"["] && [keys_of(rows, @"SR") isEqualToString:@"]"], "[ ] are SL and SR");
        CHECK([keys_of(rows, @"Touch screen") isEqualToString:@"Left click"], "the mouse is the touch screen");

        CHECK(key_map_parse(&km, "B=49,Y=123,RUp=126") == 0, "DM_KEYMAP parses");
        CHECK(mouse_stick_mode(&ms, "right"), "DM_MOUSE_STICK parses");
        rows = cc_rows(&km, &ms);
        CHECK([keys_of(rows, @"B") isEqualToString:@"Space"], "B moved to Space (one key holds one function: K is free)");
        CHECK(!keys_of(rows, @"Shake"), "Space no longer shakes: no Shake row");
        CHECK([keys_of(rows, @"Y") isEqualToString:@"←"], "the left arrow is Y");
        CHECK([keys_of(rows, @"Right stick") isEqualToString:@"↑  ·  ⇧↓  ⇧→ · Mouse"], "RUp on the up arrow itself; a rebound left arrow loses Shift+←; the mouse is listed");
        CHECK([keys_of(rows, @"D-pad") isEqualToString:@"·  ·  ↓  →"], "the D-pad keeps only its unmoved arrows");
        CHECK([keys_of(rows, @"ZR") isEqualToString:@"C / Left click"] && [keys_of(rows, @"ZL") isEqualToString:@"Z / Right click"], "the captured mouse's clicks join their buttons");
        CHECK([keys_of(rows, @"Right stick press") isEqualToString:@"G / Middle click"] && keys_of(rows, @"Capture the mouse") != nil, "the middle click and the capture hint");
        CHECK(!keys_of(rows, @"Touch screen"), "a captured mouse is no touch screen");
        CHECK(keys_of(rows, @"A") != nil && keys_of(rows, @"X") != nil, "buttons with keys keep their rows");

        NSView *small = cc_card_view(NSMakeRect(0, 0, 1280, 720), &km, &ms);
        [small layoutSubtreeIfNeeded];
        CHECK(NSContainsRect(small.bounds, card_of(small).frame), "the card is inside a 1280x720 window");
        CHECK(texts_inside(card_of(small), card_of(small), 10), "every text is inside the card, away from its edges");
        NSView *tv = cc_card_view(NSMakeRect(0, 0, 1920, 1080), &km, &ms); [tv layoutSubtreeIfNeeded];
        CHECK(texts_inside(card_of(tv), card_of(tv), 10) && NSContainsRect(tv.bounds, card_of(tv).frame), "and on a 1080p screen");
        CHECK(NSMaxX(card_of(small).frame) > 1240 && NSMaxY(card_of(small).frame) > 680, "the card is in the top-right corner");
        CHECK([small hitTest:NSMakePoint(NSMidX(card_of(small).frame), NSMidY(card_of(small).frame))] == nil, "a click on the card reaches the game's view");

        const char *dir = getenv("DM_CONTROLS_CARD_CAPTURE");
        if (dir && *dir) {
            key_map dk; key_map_default(&dk); mouse_stick dm; mouse_stick_default(&dm);
            capture(cc_card_view(NSMakeRect(0, 0, 1280, 720), &dk, &dm), NSMakeSize(1280, 720), dir, "controls_card_720.png");
            capture(cc_card_view(NSMakeRect(0, 0, 1920, 1080), &km, &ms), NSMakeSize(1920, 1080), dir, "controls_card_1080_remapped.png");
        }
    }
    printf("t_controls_card_mac: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
