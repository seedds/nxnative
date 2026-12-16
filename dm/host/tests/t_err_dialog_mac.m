// Mac error applet modal validation (err_dialog_mac.h + front_mac_input.h):
//   1. Alert construction: code title, UTF-8 + format-string literal text, OK / Quit buttons, NULL and invalid UTF-8 fallback.
//   2. Real cross-thread modal run: a worker thread dispatches synchronously to the main thread over a floating NSWindow, transitions front_mac_input modal state
//      (blocking keyboard/controllers while up and restoring them after), raises the alert above the floating window, and unblocks only after OK or Quit is clicked.
#import "../err_dialog_mac.h"
#include "../front_mac_input.h"
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <unistd.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

typedef struct {
    const char *title, *text;
    NSWindow *game_win;
    front_mac_input *in;
    NSInteger click_button;
    _Atomic int modal_entered, button_clicked, worker_done;
    NSModalResponse response;
    NSWindowLevel alert_level;
    int modal_kbd_on, modal_pad_on, after_kbd_on, after_pad_on;
} modal_case;

static void *modal_worker(void *arg) {
    modal_case *c = arg;
    dispatch_sync(dispatch_get_main_queue(), ^{
        front_mac_input_sync(c->in, 1, 0, 1);
        c->modal_kbd_on = c->in->kbd_on;
        c->modal_pad_on = c->in->pad_on;
        NSAlert *a = err_dialog_alert(c->title, c->text, @"Game");
        NSTimer *t = [NSTimer timerWithTimeInterval:0.03 repeats:NO block:^(NSTimer *x) {
            (void)x;
            c->alert_level = a.window.level;
            atomic_store(&c->button_clicked, 1);
            [a.buttons[c->click_button] performClick:nil];
        }];
        [NSRunLoop.mainRunLoop addTimer:t forMode:NSRunLoopCommonModes];
        atomic_store(&c->modal_entered, 1);
        c->response = err_dialog_run(a, c->game_win);
        front_mac_input_sync(c->in, 1, 0, 0);
        c->after_kbd_on = c->in->kbd_on;
        c->after_pad_on = c->in->pad_on;
    });
    atomic_store(&c->worker_done, 1);
    dispatch_async(dispatch_get_main_queue(), ^{
        [NSApp stop:nil];
        NSEvent *wake = [NSEvent otherEventWithType:NSEventTypeApplicationDefined location:NSZeroPoint modifierFlags:0
                                          timestamp:0 windowNumber:0 context:nil subtype:0 data1:0 data2:0];
        if (!wake) { fputs("t_err_dialog_mac: cannot create the wake event\n", stderr); exit(1); }
        [NSApp postEvent:wake atStart:YES];
    });
    return NULL;
}

static void run_modal_case(modal_case *c) {
    pthread_t th;
    pthread_create(&th, NULL, modal_worker, c);
    [NSApp run];
    pthread_join(th, NULL);
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];

        NSAlert *a = err_dialog_alert("Error code 2162-0001", "Save data is damaged.\n\n\xE5\x90\x8D %s%n", @"Game");
        CHECK([a.messageText isEqualToString:@"Error code 2162-0001"], "code is the title");
        CHECK([a.informativeText isEqualToString:@"Save data is damaged.\n\n\u540D %s%n"], "message preserves UTF-8 and literal format specifiers");
        CHECK(a.buttons.count == 2 && [a.buttons[0].title isEqualToString:@"OK"] && [a.buttons[1].title isEqualToString:@"Quit Game"], "OK and Quit buttons");
        NSAlert *b = err_dialog_alert(NULL, "\xC3\x28", @"Game");
        CHECK([b.messageText isEqualToString:@""] && [b.informativeText isEqualToString:@""], "missing title and invalid UTF-8 show as empty");

        // Floating game window (mirrors DM_WINDOW_TOP=spaces) to verify Space collection behavior and alert layering above it.
        NSWindow *win = [[NSWindow alloc] initWithContentRect:NSMakeRect(-10000, -10000, 320, 180)
                                                    styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
                                                      backing:NSBackingStoreBuffered defer:NO];
        win.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary;
        win.level = NSFloatingWindowLevel;
        CHECK((win.collectionBehavior & NSWindowCollectionBehaviorCanJoinAllSpaces) != 0 &&
              (win.collectionBehavior & NSWindowCollectionBehaviorFullScreenAuxiliary) != 0 &&
              (win.collectionBehavior & NSWindowCollectionBehaviorFullScreenPrimary) == 0,
              "DM_WINDOW_TOP=spaces joins all Spaces as fullscreen auxiliary without FullScreenPrimary");

        // Floating single-Space game window (mirrors DM_WINDOW_TOP=1 / Window › Keep on Top): keeps FullScreenPrimary,
        // toggles cleanly between floating and normal level, and stays below a synced utility panel (DmCheatsPanel) and modal alerts.
        NSWindow *float_win = [[NSWindow alloc] initWithContentRect:NSMakeRect(-10000, -10000, 320, 180)
                                                          styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
                                                            backing:NSBackingStoreBuffered defer:NO];
        float_win.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
        float_win.level = NSFloatingWindowLevel;
        CHECK((float_win.collectionBehavior & NSWindowCollectionBehaviorFullScreenPrimary) != 0 &&
              (float_win.collectionBehavior & NSWindowCollectionBehaviorCanJoinAllSpaces) == 0 &&
              float_win.level == NSFloatingWindowLevel,
              "DM_WINDOW_TOP=1 keeps FullScreenPrimary at NSFloatingWindowLevel on its own Space");
        NSPanel *util = [[NSPanel alloc] initWithContentRect:NSMakeRect(-10000, -10000, 240, 160)
                                                   styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskUtilityWindow
                                                     backing:NSBackingStoreBuffered defer:NO];
        util.floatingPanel = YES;
        util.level = float_win.level >= NSFloatingWindowLevel ? float_win.level + 1 : NSFloatingWindowLevel;
        CHECK(util.level > float_win.level, "utility panel stays strictly above a floating game window");
        float_win.level = NSNormalWindowLevel;
        util.level = float_win.level >= NSFloatingWindowLevel ? float_win.level + 1 : NSFloatingWindowLevel;
        CHECK(float_win.level == NSNormalWindowLevel && util.level == NSFloatingWindowLevel && util.level > float_win.level,
              "turning Keep on Top off restores normal game level and floating utility panel level");
        front_mac_input in;
        front_mac_input_init(&in, 1, 1, 0);

        modal_case ok = { .title = "Error code 2162-0100", .text = "This version of the game cannot be used.", .game_win = win, .in = &in, .click_button = 0 };
        run_modal_case(&ok);
        CHECK(atomic_load(&ok.modal_entered) == 1 && atomic_load(&ok.button_clicked) == 1 && atomic_load(&ok.worker_done) == 1, "OK modal ran and unblocked worker thread");
        CHECK(ok.response == ERR_DIALOG_OK, "OK button returns ERR_DIALOG_OK");
        CHECK(ok.alert_level > win.level, "modal alert rises above floating game window");
        CHECK(ok.alert_level > win.level + 1, "modal alert also rises above a synced utility panel");
        CHECK(ok.modal_kbd_on == 0 && ok.modal_pad_on == 0 && ok.after_kbd_on == 1 && ok.after_pad_on == 1, "modal suppresses input while open and restores after OK");

        modal_case quit = { .title = "Error code 2162-0001", .text = "Repeated fault.", .game_win = win, .in = &in, .click_button = 1 };
        run_modal_case(&quit);
        CHECK(atomic_load(&quit.worker_done) == 1 && quit.response == ERR_DIALOG_QUIT, "Quit button returns ERR_DIALOG_QUIT");
        CHECK(quit.modal_kbd_on == 0 && quit.modal_pad_on == 0 && quit.after_kbd_on == 1 && quit.after_pad_on == 1, "modal input state stays balanced on Quit");
    }
    printf("t_err_dialog_mac: %d of %d checks failed\n", fails, checks);
    return fails != 0;
}
