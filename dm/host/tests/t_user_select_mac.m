// Mac modal alerts over the game window (modal_alert_mac.h, user_select_mac.h), as the host runs them: a worker thread dispatches synchronously to the main thread,
// as the account applet and the software keyboard do from the game's thread. GitHub issue #2292: with Window > Keep on Top or DM_WINDOW_TOP the game window floats, and the
// user selector opened under it at the normal level, while its modal session took all input, so the game looked frozen.
//   1. The user selector over a floating game window: the alert rises above it and to at least the modal panel level; Select returns the chosen user's slot, Cancel cancels.
//   2. modal_alert_run over a utility panel kept above the game window (the cheats panel's questions): the alert rises above the panel too.
//   3. Without a window to rise above, the alert keeps AppKit's level.
#import "../user_select_mac.h"
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

typedef struct {
    NSWindow *over;
    NSInteger click_button;   // the button the timer clicks
    int selector;             // 1: user_select_mac over `over`; 0: a plain alert through modal_alert_run
    _Atomic int done;
    NSWindowLevel level;      // the alert's level while it is up
    NSInteger result;
} modal_case;

static void *worker(void *arg) {
    modal_case *c = arg;
    dispatch_sync(dispatch_get_main_queue(), ^{
        // NSApp.modalWindow is the alert's window once its modal session runs: read its level then, and close it with the button
        NSTimer *t = [NSTimer timerWithTimeInterval:0.03 repeats:NO block:^(NSTimer *x) {
            (void)x;
            NSWindow *w = NSApp.modalWindow;
            c->level = w.level;
            NSView *root = w.contentView;
            if (!root) { [NSApp stopModalWithCode:NSModalResponseAbort]; return; }   // no alert window: the check on the result fails
            // the alert's buttons are the push buttons in its window: click the one with the wanted title
            NSMutableArray<NSButton *> *buttons = [NSMutableArray array];
            NSMutableArray<NSView *> *todo = [NSMutableArray arrayWithObject:root];
            while (todo.count) {
                NSView *v = todo.lastObject; [todo removeLastObject];
                if ([v isKindOfClass:NSButton.class] && ((NSButton *)v).bezelStyle == NSBezelStylePush) [buttons addObject:(NSButton *)v];
                [todo addObjectsFromArray:v.subviews];
            }
            NSArray<NSString *> *order = c->selector ? @[@"Select", @"Cancel"] : @[@"Yes", @"Cancel"];
            NSString *want = order[c->click_button];
            for (NSButton *b in buttons) if ([b.title isEqualToString:want]) { [b performClick:nil]; return; }
            [NSApp stopModalWithCode:NSModalResponseAbort];   // no such button: the check on the result fails
        }];
        [NSRunLoop.mainRunLoop addTimer:t forMode:NSRunLoopCommonModes];
        if (c->selector) {
            front_user users[2] = {{.slot = 0, .nickname = "Ann"}, {.slot = 3, .nickname = "Bo"}};
            c->result = user_select_mac(users, 2, 0, 0, c->over);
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
    pthread_t th;
    pthread_create(&th, NULL, worker, c);
    [NSApp run];
    pthread_join(th, NULL);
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
    }
    printf("t_user_select_mac: %d of %d checks failed\n", fails, checks);
    return fails != 0;
}
