// Smoke test for dm/host/swkbd_osk_mac.h: instantiates SwkbdOskView and updates across layouts
// without a window or game, verifying AppKit/ARC cleanliness under -Wall -Werror.
#import <Cocoa/Cocoa.h>
#include <assert.h>
#include <stdio.h>
#include "../swkbd_osk_mac.h"

int main(void) {
    @autoreleasepool {
        swkbd_osk o;
        osk_open(&o, "Hi", 1, 10, 0);
        SwkbdOskView *v = [[SwkbdOskView alloc] initWithFrame:NSMakeRect(0, 0, 1280, 720)
                                                        title:@"Name"
                                                         info:@"Enter name"
                                                      symbols:@{}];
        assert(v != nil);
        [v updateWithState:&o];
        assert(o.events == OSK_EV_NONE);
        osk_toggle_sym(&o);
        [v updateWithState:&o];
        osk_cycle_lang(&o);
        [v updateWithState:&o];
        osk_cycle_lang(&o);
        [v updateWithState:&o];
        printf("t_swkbd_osk_mac: ok\n");
    }
    return 0;
}
