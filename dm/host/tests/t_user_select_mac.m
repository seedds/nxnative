// Mac modal alerts over the game window (modal_alert_mac.h, user_select_mac.h), as the host runs them: a worker thread dispatches synchronously to the main thread,
// as the account applet and the software keyboard do from the game's thread. GitHub issue #2292: with Window > Keep on Top or DM_WINDOW_TOP the game window floats, and the
// user selector opened under it at the normal level, while its modal session took all input, so the game looked frozen.
//   1. The user selector over a floating game window: the alert rises above it and to at least the modal panel level; Select returns the chosen user's slot, Cancel cancels.
//   2. modal_alert_run over a utility panel kept above the game window (the cheats panel's questions): the alert rises above the panel too.
//   3. Without a window to rise above, the alert keeps AppKit's level.
//   4. The alert opens on the display its window is on, not on the one with the keyboard focus, which is where AppKit centres it. One display is enough for this: the game window's
//      screen is a stand-in whose visible frame is a part of the real one.
//   5. A visible game window or utility panel attaches the alert as its child window (binding it to that window's ordering group and Space), keeps FullScreenAuxiliary and level
//      above it, recovers even if first order-in is constrained to another display when the window is already on mainScreen, and detaches cleanly on close.
//   6. Non-ASCII UTF-8 nicknames render intact rather than in the system encoding, and truncated invalid UTF-8 falls back to empty.
//   7. So do the texts under a box's title (front_text_apple.h): the software keyboard's subtitle and guide text, the controller prompt's hint and count.
#import "../user_select_mac.h"
#import "../front_text_apple.h"
#import <objc/runtime.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

// A part of the real display standing in for another one, and a window on it. Plain objects with only what modal_alert_mac.h asks of the window it opens an alert over and of that
// window's screen, so AppKit never meets them: it has the real screen for every window it knows. A real window with a stand-in screen crashed in AppKit's layout on macOS 27.
@interface PartScreen : NSObject
@property NSRect visibleFrame;
@end
@implementation PartScreen
@end
@interface PlacedWindow : NSObject
@property NSWindowLevel level;
@property (strong) PartScreen *screen;   // nil: off every screen
@end
@implementation PlacedWindow
@end
static PartScreen *part_screen(CGFloat x, CGFloat y, CGFloat w, CGFloat h) { PartScreen *s = [PartScreen new]; s.visibleFrame = NSMakeRect(x, y, w, h); return s; }

typedef struct {
    NSWindow *over;
    NSInteger click_button;   // the button the timer clicks
    int selector;             // 1: user_select_mac over `over`; 0: a plain alert through modal_alert_run
    const front_user *users;  // optional custom users for selector != 0
    int user_count;
    _Atomic int done;
    NSWindowLevel level;      // the alert's level while it is up
    NSRect frame;             // and its frame
    int parent_is_over;       // whether w.parentWindow == c->over while the alert is up
    NSWindowCollectionBehavior behavior;   // and its collectionBehavior
    int moved;                // how often the alert moved while it was on screen
    NSInteger result;
    char title0[128], title1[128];   // popup item titles captured while the selector is up
} modal_case;

static void *worker(void *arg) {
    modal_case *c = arg;
    dispatch_sync(dispatch_get_main_queue(), ^{
        // NSApp.modalWindow is the alert's window once its modal session runs: read its level then, and close it with the button
        NSTimer *t = [NSTimer timerWithTimeInterval:0.03 repeats:NO block:^(NSTimer *x) {
            (void)x;
            NSWindow *w = NSApp.modalWindow;
            c->level = w.level;
            c->frame = w.frame;
            c->parent_is_over = (w.parentWindow != nil && w.parentWindow == c->over);
            c->behavior = w.collectionBehavior;
            NSView *root = w.contentView;
            if (!root) { [NSApp stopModalWithCode:NSModalResponseAbort]; return; }   // no alert window: the check on the result fails
            // the alert's buttons are the push buttons in its window: click the one with the wanted title
            NSMutableArray<NSButton *> *buttons = [NSMutableArray array];
            NSMutableArray<NSView *> *todo = [NSMutableArray arrayWithObject:root];
            while (todo.count) {
                NSView *v = todo.lastObject; [todo removeLastObject];
                if ([v isKindOfClass:NSPopUpButton.class]) {
                    NSPopUpButton *p = (NSPopUpButton *)v;
                    if (p.numberOfItems > 0) strlcpy(c->title0, [p itemTitleAtIndex:0].UTF8String ?: "", sizeof c->title0);
                    if (p.numberOfItems > 1) strlcpy(c->title1, [p itemTitleAtIndex:1].UTF8String ?: "", sizeof c->title1);
                } else if ([v isKindOfClass:NSButton.class] && ((NSButton *)v).bezelStyle == NSBezelStylePush) {
                    [buttons addObject:(NSButton *)v];
                }
                [todo addObjectsFromArray:v.subviews];
            }
            NSArray<NSString *> *order = c->selector ? @[@"Select", @"Cancel"] : @[@"Yes", @"Cancel"];
            NSString *want = order[c->click_button];
            for (NSButton *b in buttons) if ([b.title isEqualToString:want]) { [b performClick:nil]; return; }
            [NSApp stopModalWithCode:NSModalResponseAbort];   // no such button: the check on the result fails
        }];
        [NSRunLoop.mainRunLoop addTimer:t forMode:NSRunLoopCommonModes];
        if (c->selector) {
            front_user def_users[2] = {{.slot = 0, .nickname = "Ann"}, {.slot = 3, .nickname = "Bo"}};
            c->result = user_select_mac(c->users ?: def_users, c->users ? c->user_count : 2, 0, 0, c->over);
        } else {
            NSAlert *a = [NSAlert new];
            a.messageText = @"Import the cheat file?";
            [a addButtonWithTitle:@"Yes"]; [a addButtonWithTitle:@"Cancel"];
            c->result = modal_alert_run(a, c->over);
        }
    });
    atomic_store(&c->done, 1);
    dispatch_async(dispatch_get_main_queue(), ^{
        [NSApp stop:nil];
        NSEvent *wake = [NSEvent otherEventWithType:NSEventTypeApplicationDefined location:NSZeroPoint modifierFlags:0
                                          timestamp:0 windowNumber:0 context:nil subtype:0 data1:0 data2:0];
        if (!wake) { fputs("t_user_select_mac: cannot create the wake event\n", stderr); exit(1); }
        [NSApp postEvent:wake atStart:YES];
    });
    return NULL;
}

static void run_case(modal_case *c) {
    __block int moved = 0;
    id obs = [NSNotificationCenter.defaultCenter addObserverForName:NSWindowDidMoveNotification object:nil queue:nil
                                                         usingBlock:^(NSNotification *n) { moved += ((NSWindow *)n.object).visible; }];
    pthread_t th;
    pthread_create(&th, NULL, worker, c);
    [NSApp run];
    pthread_join(th, NULL);
    [NSNotificationCenter.defaultCenter removeObserver:obs];
    c->moved = moved;
}

// Where an alert of this size belongs on a display: centred, a quarter of the free height above it (AppKit's own place, checked against it below)
static int placed_in(NSRect f, NSRect vf) {
    return NSContainsRect(vf, f) && fabs(NSMidX(f) - NSMidX(vf)) <= 1 && fabs((NSMaxY(vf) - NSMaxY(f)) - (vf.size.height - f.size.height) / 4) <= 1;
}

// AppKit constrains a panel's first order-in to the display of the process's default Space, when it has one: stand in for that display with `pull_to`
static NSRect pull_to;
static IMP constrain_old;
static NSRect constrain_pulled(id w, SEL sel, NSRect r, NSScreen *screen) {
    if (!((NSWindow *)w).visible) { r.origin = pull_to.origin; return r; }
    return ((NSRect (*)(id, SEL, NSRect, NSScreen *))constrain_old)(w, sel, r, screen);
}

static NSWindow *offscreen(Class cls, NSWindowStyleMask style) {
    return [[cls alloc] initWithContentRect:NSMakeRect(-10000, -10000, 320, 180) styleMask:style backing:NSBackingStoreBuffered defer:NO];
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];

        // The game window floating (Window > Keep on Top, DM_WINDOW_TOP=1), and the cheats panel kept one level above it (DmCheatsPanel syncWindowLevel)
        NSWindow *game = offscreen(NSWindow.class, NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable);
        game.level = NSFloatingWindowLevel;
        NSPanel *panel = (NSPanel *)offscreen(NSPanel.class, NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskUtilityWindow);
        panel.floatingPanel = YES; panel.level = game.level + 1;

        modal_case pick = {.over = game, .click_button = 0, .selector = 1};
        run_case(&pick);
        CHECK(atomic_load(&pick.done) == 1, "the selector ran and unblocked the worker thread");
        CHECK(pick.level > game.level, "the user selector opens above the floating game window");
        CHECK(pick.level >= NSModalPanelWindowLevel, "the user selector opens at least at the modal panel level");
        CHECK(pick.result == 0, "Select returns the first user's slot");

        modal_case cancel = {.over = game, .click_button = 1, .selector = 1};
        run_case(&cancel);
        CHECK(cancel.result == FRONT_USER_CANCEL && cancel.level > game.level, "Cancel cancels, from above the game window too");

        game.level = 30;   // a game window above the modal panel level still has the alert above it
        modal_case high = {.over = game, .click_button = 0, .selector = 1};
        run_case(&high);
        CHECK(high.level == 31, "above a window over the modal panel level, the alert takes the next level");
        game.level = NSFloatingWindowLevel;

        modal_case ask = {.over = panel, .click_button = 0, .selector = 0};
        run_case(&ask);
        CHECK(ask.level > panel.level && ask.level > game.level, "a question from the cheats panel opens above the panel and the game window");
        CHECK(ask.result == NSAlertFirstButtonReturn, "Yes returns the first button");

        modal_case plain = {.over = nil, .click_button = 1, .selector = 0};
        run_case(&plain);
        CHECK(plain.level < NSModalPanelWindowLevel && plain.result == NSAlertSecondButtonReturn, "with no window to rise above, the alert keeps AppKit's level");

        // The display the alert opens on
        CHECK(NSScreen.mainScreen != nil, "a display is needed for the checks on the alert's place");
        NSRect all = NSScreen.mainScreen.visibleFrame;
        CGFloat half = floor(all.size.width / 2);
        CHECK(placed_in(plain.frame, all) && !plain.moved, "with no window, the alert is where AppKit puts it");
        PlacedWindow *there = [PlacedWindow new], *cheats = [PlacedWindow new];
        there.level = NSFloatingWindowLevel; cheats.level = there.level + 1;
        there.screen = part_screen(NSMaxX(all) - half, all.origin.y, half, all.size.height);
        cheats.screen = part_screen(all.origin.x, all.origin.y, half, all.size.height);

        modal_case right = {.over = (NSWindow *)there, .click_button = 0, .selector = 1};
        run_case(&right);
        CHECK(placed_in(right.frame, there.screen.visibleFrame), "the user selector opens on the game window's display");
        CHECK(!right.moved, "it is at its place from the moment it is on screen");
        CHECK(right.level >= NSModalPanelWindowLevel && right.result == 0, "it is above the game window there, and Select works");

        modal_case left = {.over = (NSWindow *)cheats, .click_button = 1, .selector = 0};
        run_case(&left);
        CHECK(placed_in(left.frame, cheats.screen.visibleFrame) && !left.moved, "a question from the cheats panel opens on the panel's display");
        CHECK(left.level > cheats.level && left.result == NSAlertSecondButtonReturn, "it is above the panel there, and Cancel works");

        there.screen = part_screen(all.origin.x + 40, all.origin.y + 40, 200, 90);   // smaller than any alert
        modal_case tiny = {.over = (NSWindow *)there, .click_button = 0, .selector = 1};
        run_case(&tiny);
        CHECK(tiny.frame.size.width > 200 && tiny.frame.size.height > 90, "the alert is larger than this display");
        CHECK(NSMinX(tiny.frame) == all.origin.x + 40 && NSMaxY(tiny.frame) == all.origin.y + 130, "an alert larger than the display keeps its top left corner on it");

        there.screen = part_screen(all.origin.x, all.origin.y, all.size.width, all.size.height);
        modal_case same = {.over = (NSWindow *)there, .click_button = 0, .selector = 1};
        run_case(&same);
        there.screen = nil;
        modal_case nowhere = {.over = (NSWindow *)there, .click_button = 0, .selector = 1};
        run_case(&nowhere);
        CHECK(there.screen == nil && placed_in(nowhere.frame, all), "with the window off every screen, the alert is where AppKit puts it");
        CHECK(NSEqualRects(same.frame, nowhere.frame), "a window on the display with the focus leaves the alert where AppKit puts it");
        CHECK(nowhere.level > there.level && same.level > there.level, "it is above the window either way");

        there.screen = part_screen(NSMaxX(all) - half, all.origin.y, half, all.size.height);
        pull_to = cheats.screen.visibleFrame;
        Class alert_cls = [NSAlert new].window.class;
        SEL constrain = @selector(constrainFrameRect:toScreen:);
        Method m = class_getInstanceMethod(alert_cls, constrain);
        CHECK(m != NULL, "the alert's window has the method the next check replaces");
        if (m) {
            constrain_old = method_getImplementation(m);
            class_replaceMethod(alert_cls, constrain, (IMP)constrain_pulled, method_getTypeEncoding(m));
            modal_case pulled = {.over = (NSWindow *)there, .click_button = 0, .selector = 1};
            run_case(&pulled);
            CHECK(placed_in(pulled.frame, there.screen.visibleFrame), "an alert whose first order-in AppKit pulls to another display is put back");

            // A real visible game window on mainScreen: attaches as child window (so WindowServer binds it to the window's Space), keeps FullScreenAuxiliary and
            // level above a floating game window, puts the alert back even if first order-in pulls it toward defaultSpaceForConnection, and detaches on close.
            NSWindow *vis = [[NSWindow alloc] initWithContentRect:NSMakeRect(all.origin.x + 20, all.origin.y + 20, 320, 180)
                                                        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
                                                          backing:NSBackingStoreBuffered defer:NO];
            vis.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
            vis.level = NSFloatingWindowLevel;
            [vis orderFront:nil];
            pull_to = NSMakeRect(all.origin.x + 10, all.origin.y + 10, 300, 200);
            modal_case attached = {.over = vis, .click_button = 0, .selector = 1};
            run_case(&attached);
            CHECK(attached.parent_is_over, "a visible game window attaches the alert as its child window");
            CHECK((attached.behavior & NSWindowCollectionBehaviorFullScreenAuxiliary) != 0, "an attached alert keeps FullScreenAuxiliary");
            CHECK(attached.level > vis.level && attached.level >= NSModalPanelWindowLevel, "an attached alert stays above a floating game window");
            CHECK(placed_in(attached.frame, vis.screen.visibleFrame), "an attached alert on mainScreen still recovers from a pulled first order-in");
            CHECK(vis.childWindows.count == 0 && attached.result == 0, "the child alert detaches cleanly after runModal");

            NSPanel *vis_panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(all.origin.x + 40, all.origin.y + 40, 240, 160)
                                                            styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskUtilityWindow
                                                              backing:NSBackingStoreBuffered defer:NO];
            vis_panel.floatingPanel = YES; vis_panel.level = vis.level + 1;
            [vis_panel orderFront:nil];
            modal_case attached_panel = {.over = vis_panel, .click_button = 1, .selector = 0};
            run_case(&attached_panel);
            CHECK(attached_panel.parent_is_over && attached_panel.level > vis_panel.level, "a visible utility panel attaches the alert and keeps it above the panel");
            CHECK(vis_panel.childWindows.count == 0 && attached_panel.result == NSAlertSecondButtonReturn, "the panel child alert detaches cleanly and returns Cancel");
            [vis_panel orderOut:nil];
            [vis orderOut:nil];

            class_replaceMethod(alert_cls, constrain, constrain_old, method_getTypeEncoding(m));
        }

        // UTF-8 Japanese nickname and truncated mid-character UTF-8 fallback (PR #4292)
        const front_user utf8_users[2] = {
            {.slot = 0, .open = 1, .nickname = "\xe5\xa4\xaa\xe9\x83\x8e"},
            {.slot = 1, .open = 0, .nickname = "A\xe5\xa4"},
        };
        modal_case utf8 = {.over = game, .click_button = 0, .selector = 1, .users = utf8_users, .user_count = 2};
        run_case(&utf8);
        CHECK(strcmp(utf8.title0, "\xe5\xa4\xaa\xe9\x83\x8e (user 1) - in use") == 0, "UTF-8 nickname is preserved in the Mac user picker");
        CHECK(strcmp(utf8.title1, " (user 2)") == 0, "truncated invalid UTF-8 nickname falls back to empty instead of garbled");

        const struct { const char *a, *b; NSString *want; const char *what; } lines[] = {
            {"Player 1", "Enter a name", @"Player 1\nEnter a name", "an ASCII subtitle and guide text are two lines"},
            {"Spieler hinzuf\xc3\xbcgen", "Gr\xc3\xb6\xc3\x9f" "e w\xc3\xa4hlen", @"Spieler hinzuf\u00FCgen\nGr\u00F6\u00DFe w\u00E4hlen", "accented letters are preserved"},
            {"\xe3\x83\x97\xe3\x83\xac\xe3\x82\xa4\xe3\x83\xa4\xe3\x83\xbc", "\xe5\x90\x8d\xe5\x89\x8d", @"\u30D7\u30EC\u30A4\u30E4\u30FC\n\u540D\u524D", "Japanese is preserved"},
            {"\xf0\x9f\x98\x80", "", @"\U0001F600", "a character outside the basic plane is preserved, with no line for an empty guide text"},
            {NULL, "%s %@ \xe5\x90\x8d", @"%s %@ \u540D", "a guide text alone has no line above it, and its % is only text"},
            {NULL, NULL, @"", "no texts are an empty text"},
            {"A\xe5\xa4", "Name", @"Name", "a text that is not UTF-8 is left out, the other one stays"},
        };
        for (size_t i = 0; i < sizeof lines / sizeof *lines; i++) {
            NSString *got = front_text_lines(lines[i].a, lines[i].b);
            CHECK([got isEqualToString:lines[i].want], lines[i].what);
            if (![got isEqualToString:lines[i].want]) fprintf(stderr, "    \"%s\" instead of \"%s\"\n", got.UTF8String, lines[i].want.UTF8String);
        }
    }
    printf("t_user_select_mac: %d of %d checks failed\n", fails, checks);
    return fails != 0;
}
