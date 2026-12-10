// Apple TV: the Swift parts of the iPhone app (the in-game menu, the pipeline upload) are not built for tvOS. These stand in for the C entry points the shared front end calls.
#import <UIKit/UIKit.h>
#include <stdlib.h>
#include <string.h>
void front_screenshot_take(void);
void *dm_game_menu(void) { return NULL; }   // GameMenu.swift: no touch menu on the TV
void dm_prewarm_upload_schedule(void) {}     // PrewarmUpload.swift: no background upload

static BOOL env_on(const char *name) {
    const char *e = getenv(name);
    return e && *e && strcmp(e, "0") != 0;
}

void dm_tv_app_menu(void *view_controller) {
    UIViewController *vc = (__bridge UIViewController *)view_controller;
    if (!vc || vc.presentedViewController) return;
    UIAlertController *menu = [UIAlertController alertControllerWithTitle:@"App Menu" message:nil preferredStyle:UIAlertControllerStyleAlert];
    BOOL ab = env_on("DM_INVERT_AB");
    [menu addAction:[UIAlertAction actionWithTitle:[NSString stringWithFormat:@"Swap A / B: %@", ab ? @"On" : @"Off"]
                                             style:UIAlertActionStyleDefault
                                           handler:^(UIAlertAction *a) { (void)a; setenv("DM_INVERT_AB", ab ? "0" : "1", 1); }]];
    BOOL xy = env_on("DM_INVERT_XY");
    [menu addAction:[UIAlertAction actionWithTitle:[NSString stringWithFormat:@"Swap X / Y: %@", xy ? @"On" : @"Off"]
                                             style:UIAlertActionStyleDefault
                                           handler:^(UIAlertAction *a) { (void)a; setenv("DM_INVERT_XY", xy ? "0" : "1", 1); }]];
    [menu addAction:[UIAlertAction actionWithTitle:@"Take Screenshot"
                                             style:UIAlertActionStyleDefault
                                           handler:^(UIAlertAction *a) { (void)a; front_screenshot_take(); }]];
    [menu addAction:[UIAlertAction actionWithTitle:@"Resume" style:UIAlertActionStyleCancel handler:nil]];
    [vc presentViewController:menu animated:YES completion:nil];
}
