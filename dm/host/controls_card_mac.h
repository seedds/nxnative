// The controls card (Window → Show Controls, ⌘/): what the keyboard and the mouse do in this game, read from the maps the front end uses (input_map.h's key map with
// DM_KEYMAP's changes, mouse_stick.h's DM_MOUSE_STICK), drawn by front_mac.m in the top-right corner of the game's view. The views exist only while the card is shown:
// hiding it removes and releases them, so a hidden card costs nothing. Shown, it is a static layer-backed view that AppKit draws once and the window server composites over
// the game's layer; it takes no clicks (they reach the touch screen beneath) and no keys (the game keeps the keyboard). Built here alone so tests/t_controls_card_mac.m can
// build it without a window or a game.
#pragma once
#import <Cocoa/Cocoa.h>
#import <Carbon/Carbon.h>
#include "input_map.h"
#include "mouse_stick.h"
#include "home_quit_mac.h"   // hq_color, hq_scale, hq_label: the same look as the Home prompt

// A macOS key code's name: the special keys by name, the others as the current keyboard layout prints them (an AZERTY keyboard's A key is "Q")
static NSString *cc_key_name(int code) {
    switch (code) {
    case 36: return @"Return"; case 48: return @"Tab"; case 49: return @"Space"; case 51: return @"Delete"; case 53: return @"Esc"; case 76: return @"Enter";
    case 117: return @"⌦"; case 115: return @"Home"; case 119: return @"End"; case 116: return @"Page Up"; case 121: return @"Page Down";
    case 123: return @"←"; case 124: return @"→"; case 125: return @"↓"; case 126: return @"↑";
    case 122: return @"F1"; case 120: return @"F2"; case 99: return @"F3"; case 118: return @"F4"; case 96: return @"F5"; case 97: return @"F6";
    case 98: return @"F7"; case 100: return @"F8"; case 101: return @"F9"; case 109: return @"F10"; case 103: return @"F11"; case 111: return @"F12";
    case 105: return @"F13"; case 107: return @"F14"; case 113: return @"F15"; case 106: return @"F16"; case 64: return @"F17"; case 79: return @"F18"; case 80: return @"F19";
    }
    int keypad = code == 65 || code == 67 || code == 69 || code == 71 || code == 75 || code == 78 || code == 81 || (code >= 82 && code <= 92 && code != 90);
    NSString *s = nil;
    TISInputSourceRef src = TISCopyCurrentKeyboardLayoutInputSource();
    if (src) {
        CFDataRef d = TISGetInputSourceProperty(src, kTISPropertyUnicodeKeyLayoutData);
        if (d) {
            UInt32 dead = 0; UniChar ch[4]; UniCharCount n = 0;
            if (UCKeyTranslate((const UCKeyboardLayout *)CFDataGetBytePtr(d), (UInt16)code, kUCKeyActionDisplay, 0, LMGetKbdType(), kUCKeyTranslateNoDeadKeysMask,
                               &dead, 4, &n, ch) == noErr && n > 0 && ch[0] > ' ')
                s = [[NSString stringWithCharacters:ch length:n] uppercaseString];
        }
        CFRelease(src);
    }
    if (!s) return [NSString stringWithFormat:@"Key %d", code];
    return keypad ? [@"Num " stringByAppendingString:s] : s;
}
// The keys that do function f (input_map.h: a button 0..15, a stick direction, SL, SR or Shake), joined with " / " (nil for none). Shift with an arrow that keeps its
// D-pad default is the right stick (im_shift_arrow_fn); while the mouse is a stick, its buttons join the buttons they press
static NSString *cc_keys_for(const key_map *km, const mouse_stick *ms, int f) {
    NSMutableArray *keys = [NSMutableArray array];
    for (int c = 0; c < IM_KEYS; c++) if (key_map_fn(km, (unsigned)c) == f) [keys addObject:cc_key_name(c)];
    static const int arrows[] = {126, 123, 125, 124};
    for (int i = 0; i < 4; i++) {
        int a = key_map_fn(km, (unsigned)arrows[i]);
        if (a >= 0 && a != f && im_shift_arrow_fn((unsigned)arrows[i], a) == f) [keys addObject:[@"⇧" stringByAppendingString:cc_key_name(arrows[i])]];
    }
    static NSString *const clicks[3] = {@"Left click", @"Right click", @"Middle click"};
    if (ms->stick != MS_OFF && f < IM_BUTTONS)
        for (int i = 0; i < 3; i++) if (ms->btn[i] == 1ull << f) [keys addObject:clicks[i]];
    return keys.count ? [keys componentsJoinedByString:@" / "] : nil;
}
// Four directions (up, left, down, right) on one line: "W A S D", a missing one as "·"; nil when none has a key
static NSString *cc_four(NSString *up, NSString *left, NSString *down, NSString *right) {
    if (!up && !left && !down && !right) return nil;
    return [NSString stringWithFormat:@"%@  %@  %@  %@", up ?: @"·", left ?: @"·", down ?: @"·", right ?: @"·"];
}

// The card's rows, label and keys (keys nil: nothing does it, drawn dimmed). Exposed for the test
static NSArray<NSArray *> *cc_rows(const key_map *km, const mouse_stick *ms) {
    NSMutableArray *rows = [NSMutableArray array];
    void (^row)(NSString *, NSString *) = ^(NSString *label, NSString *keys) { [rows addObject:@[label, keys ?: NSNull.null]]; };
    NSString *(^k)(int) = ^NSString *(int f) { return cc_keys_for(km, ms, f); };
    NSString *ls = cc_four(k(IM_LUP), k(IM_LLEFT), k(IM_LDOWN), k(IM_LRIGHT)), *rs = cc_four(k(IM_RUP), k(IM_RLEFT), k(IM_RDOWN), k(IM_RRIGHT));
    if (ms->stick == MS_LEFT) ls = ls ? [ls stringByAppendingString:@" · Mouse"] : @"Mouse";
    if (ms->stick == MS_RIGHT) rs = rs ? [rs stringByAppendingString:@" · Mouse"] : @"Mouse";
    row(@"Left stick", ls); row(@"Right stick", rs);
    row(@"D-pad", cc_four(k(13), k(12), k(15), k(14)));
    static const struct { const char *label; int f, always; } buttons[] = {
        {"A", 0, 1}, {"B", 1, 1}, {"X", 2, 1}, {"Y", 3, 1}, {"L", 6, 1}, {"R", 7, 1}, {"ZL", 8, 1}, {"ZR", 9, 1},
        {"Left stick press", 4, 1}, {"Right stick press", 5, 1}, {"+", 10, 1}, {"−", 11, 1}, {"Shake", IM_SHAKE, 0}, {"SL", IM_SL, 0}, {"SR", IM_SR, 0},
    };
    for (size_t i = 0; i < sizeof buttons / sizeof buttons[0]; i++) {
        NSString *s = k(buttons[i].f);
        if (s || buttons[i].always) row(@(buttons[i].label), s);
    }
    if (ms->stick == MS_OFF) row(@"Touch screen", @"Left click");
    else row(@"Capture the mouse", @"Click the game · Esc releases");
    return rows;
}

// The overlay over the whole view: lets every click through to the game's view, so the card never takes the touch screen
@interface CcPassthrough : NSView @end
@implementation CcPassthrough
- (NSView *)hitTest:(NSPoint)p { (void)p; return nil; }
@end

// The card in the view's top-right corner: a title and the rows in two columns of label and keys
static NSView *cc_card_view(NSRect bounds, const key_map *km, const mouse_stick *ms) {
    CGFloat k = hq_scale(bounds.size) * 0.85, fs = 14 * k;
    NSArray<NSArray *> *rows = cc_rows(km, ms);
    NSUInteger half = (rows.count + 1) / 2;
    NSGridView *grid = [NSGridView gridViewWithNumberOfColumns:5 rows:0];
    grid.rowSpacing = 5 * k; grid.columnSpacing = 10 * k;
    for (NSUInteger i = 0; i < half; i++) {
        NSMutableArray *cells = [NSMutableArray array];
        for (int col = 0; col < 2; col++) {
            NSUInteger j = i + col * half;
            if (col) [cells addObject:[NSView new]];   // the gap between the two columns
            if (j >= rows.count) { [cells addObject:NSGridCell.emptyContentView]; [cells addObject:NSGridCell.emptyContentView]; continue; }
            id keys = rows[j][1]; int none = keys == NSNull.null;
            NSTextField *l = hq_label(rows[j][0], fs, NSFontWeightRegular, [NSColor colorWithWhite:1 alpha:0.6], 0);
            NSTextField *v = hq_label(none ? @"—" : keys, fs, NSFontWeightSemibold, none ? [NSColor colorWithWhite:1 alpha:0.3] : HQ_CREAM, 0);
            l.alignment = NSTextAlignmentRight; v.alignment = NSTextAlignmentLeft;
            [cells addObject:l]; [cells addObject:v];
        }
        [grid addRowWithViews:cells];
    }
    [grid columnAtIndex:2].width = 14 * k;
    grid.translatesAutoresizingMaskIntoConstraints = NO;
    NSTextField *title = hq_label(@"Controls", 18 * k, NSFontWeightBold, NSColor.whiteColor, 0);
    NSTextField *note = hq_label(@"⌘/ hides this · keyboard and mouse, player 1", 12 * k, NSFontWeightRegular, [NSColor colorWithWhite:1 alpha:0.45], 0);
    NSStackView *card = [NSStackView stackViewWithViews:@[title, grid, note]];
    card.orientation = NSUserInterfaceLayoutOrientationVertical; card.alignment = NSLayoutAttributeLeading;
    card.spacing = 10 * k; card.edgeInsets = NSEdgeInsetsMake(16 * k, 20 * k, 14 * k, 20 * k); card.translatesAutoresizingMaskIntoConstraints = NO;
    card.wantsLayer = YES; card.layer.backgroundColor = [HQ_SURFACE colorWithAlphaComponent:0.88].CGColor; card.layer.cornerRadius = 16 * k;
    card.layer.borderWidth = 1; card.layer.borderColor = [NSColor colorWithWhite:1 alpha:0.10].CGColor;
    NSView *host = [[CcPassthrough alloc] initWithFrame:bounds]; host.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    [host addSubview:card];
    [NSLayoutConstraint activateConstraints:@[[card.trailingAnchor constraintEqualToAnchor:host.trailingAnchor constant:-16 * k],
        [card.topAnchor constraintEqualToAnchor:host.topAnchor constant:16 * k],
        [card.trailingAnchor constraintGreaterThanOrEqualToAnchor:grid.trailingAnchor constant:20 * k],   // a leading-aligned stack keeps no trailing inset of its own
        [card.trailingAnchor constraintGreaterThanOrEqualToAnchor:note.trailingAnchor constant:20 * k]]];
    host.accessibilityElement = YES; host.accessibilityRole = NSAccessibilityGroupRole; host.accessibilityLabel = @"Controls";
    return host;
}
