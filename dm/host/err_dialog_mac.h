// Error applet dialog on macOS (front.h front_message, shown on the main thread by front_mac.m).
// Kept in a small header so tests/t_err_dialog_mac.m can exercise the real NSAlert, window-level ordering over a floating game window, and modal dismissal without a game.
// OK closes it and returns control to the game; Quit ends the game, like the console's Home button over an error applet, so a repeated error cannot trap the player.
#pragma once
#import <Cocoa/Cocoa.h>

#define ERR_DIALOG_OK NSAlertFirstButtonReturn
#define ERR_DIALOG_QUIT NSAlertSecondButtonReturn

static inline NSAlert *err_dialog_alert(const char *title, const char *text, NSString *game) {
    NSAlert *a = [NSAlert new];
    a.alertStyle = NSAlertStyleWarning;
    // stringWithUTF8String: both strings are UTF-8 (hle_err.c validates guest text) and taken as literal data; nil only for invalid UTF-8, shown empty.
    a.messageText = (title ? [NSString stringWithUTF8String:title] : nil) ?: @"";
    a.informativeText = (text ? [NSString stringWithUTF8String:text] : nil) ?: @"";
    [a addButtonWithTitle:@"OK"];
    [a addButtonWithTitle:[@"Quit " stringByAppendingString:game ?: @"Game"]];
    return a;
}

static inline NSModalResponse err_dialog_run(NSAlert *a, NSWindow *game_win) {
    [a layout];
    if (game_win) {
        NSWindowLevel need = game_win.level + 1;
        if (need < NSModalPanelWindowLevel) need = NSModalPanelWindowLevel;
        if (a.window.level < need) a.window.level = need;
    }
    return [a runModal];
}
