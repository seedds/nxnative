// The in-game Controller Mapping panel (Window › Controller Mapping…, ⌘⇧K): the key bindings (input_map.h) while the game runs, one view at a time: a player (the Player menu), and for player 1
// the keyboard and mouse or the controller (players 2 to 8: a controller only), each button, stick direction and motion turn with its inputs; click one, then press a key (or
// hold Shift, Control or Option and press a key for a chord) or click a mouse button, or press a button or push a stick on that player's controller (Esc stops). Each device
// has its own presets. A
// right-click gives Clear, Add Input… (another input as well) and the mouse's directions; the motion turns take mouse movement only, so a click on one is that menu. A change
// applies at once (the controllers' remap too, keyboard_mac.h kb_pad_sync) and is saved as the saved choice launcher.DM_KEYMAP (the settings window's, which launcher.c makes
// DM_KEYMAP at the next start), unless an env file or the launch environment set DM_KEYMAP: then it lasts until the game quits. Like the Cheats panel it never takes the key
// window for a click, so the game keeps the keyboard: keyboard_mac.h's kb_on_key hands the panel the next key while it waits for one (kp_take_key), and that key never
// reaches the game. A click on the game while it waits binds that mouse button (mouselook_mac.h), a click on the panel too; a controller's input is read from the host's
// raw controller state (hle_hid.c dm_pad_raw_sources: before the remap), and reaches the game as well. Mouse and trackpad puts the mouse's four directions on a stick or the
// motion controls in one go, with each one's speed and Invert Y.
#pragma once
#import <Cocoa/Cocoa.h>
#include "keymap_presets.h"

@interface DmKeymapPanel : NSObject <NSWindowDelegate, NSMenuDelegate>
@end

static keymap *g_kp_map;              // keyboard_mac.h's map, changed in place (main thread, as kb_on_key)
static void (*g_kp_changed)(void);    // called after a change: the keys held are let go, so none stays down under its old target
static DmKeymapPanel *g_kp;
static int g_kp_add;                 // the input awaited is added to the target's (Add Input…), not in place of them
static int g_kp_capture = -1;         // the target waiting for an input, -1 none
static NSTimer *g_kp_pad_timer;       // while waiting: the controllers' inputs read
static uint32_t g_kp_pad_held;        // the controller inputs held when the wait began (or since), which bind nothing until let go

static int g_kp_player, g_kp_device;   // the view: a player (0..7), and player 1's device (KM_DEV_KEYBOARD, KM_DEV_CONTROLLER); players 2 to 8 have a controller only
static int kp_view(void) { return g_kp_player ? KM_DEV_CONTROLLER : g_kp_device; }

static km_preset g_kp_presets[KM_MAX_PRESETS]; static int g_kp_npresets;   // the view's device's presets, loaded at each refresh

static int kp_active(void) {   // the view's presets read again; the one the view is (its index), else -1: Custom
    char err[2048]; g_kp_npresets = km_presets_load(g_kp_presets, KM_MAX_PRESETS, kp_view(), err, sizeof err);
    static int logged; if (*err && !logged++) LOG("[RED] front end: controller mapping presets: entries skipped: %s", err);   // once: this runs at every refresh
    int active = -1;
    for (int i = 0; i < g_kp_npresets && active < 0; i++) if (km_preset_is(g_kp_map, &g_kp_presets[i].map, kp_view(), g_kp_player)) active = i;
    return active;
}

static NSString *kp_keys(int t) {   // the target's inputs in the view, as the panel shows them
    int in[KM_SLOTS], n = km_view_inputs(g_kp_map, kp_view(), g_kp_player, t, in, KM_SLOTS);
    NSMutableArray *a = [NSMutableArray array];
    for (int i = 0; i < n; i++) { char l[64]; [a addObject:@(km_slot_label(in[i], l, sizeof l))]; }
    return a.count ? [a componentsJoinedByString:@", "] : @"None";
}
// The map is not the saved choice's (as the game started), so changes are not saved: DM_KEYMAP from an env file or the launch environment (1), or saved choices off for this
// start (DM_SAVED_CHOICES=0, 2: the launcher did not apply the saved map, so the panel leaves it alone too). The settings window's KeyboardSection asks the same before the
// launcher sets DM_KEYMAP; here it is always set, so a DM_KEYMAP that is not the saved choice is the env file's or the launch environment's
static int kp_fixed(void) {
    static int fixed = -1;
    if (fixed < 0) {
        const char *files = getenv("DM_ENV_FILE_KEYS"), *e = getenv("DM_KEYMAP"), *sc = getenv("DM_SAVED_CHOICES");
        NSString *saved = [NSUserDefaults.standardUserDefaults stringForKey:@"launcher.DM_KEYMAP"];
        fixed = (files && strstr(files, "DM_KEYMAP")) || (e && *e && !(saved && !strcmp(saved.UTF8String, e))) ? 1 : sc && !strcmp(sc, "0") ? 2 : 0;
    }
    return fixed;
}

@implementation DmKeymapPanel {
    NSPanel *_panel;
    NSMutableDictionary<NSNumber *, NSButton *> *_buttons;   // by target
    NSTextField *_status, *_note;
    NSPopUpButton *_presets;
    NSMutableDictionary<NSNumber *, NSView *> *_rows;   // by target
    NSMutableArray<NSView *> *_mouseViews;   // the Mouse and trackpad part: the keyboard's view only
    NSSegmentedControl *_player, *_device;
    NSPopUpButton *_mouse; NSSlider *_speed[KM_OUTS]; NSTextField *_speedValue[KM_OUTS]; NSButton *_invert[KM_OUTS]; NSView *_tune[KM_OUTS], *_invRow[KM_OUTS];   // the mouse's output, and per output
}

- (NSTextField *)label:(NSString *)s bold:(BOOL)bold {
    NSTextField *l = [NSTextField labelWithString:s];
    if (bold) l.font = [NSFont boldSystemFontOfSize:NSFont.systemFontSize];
    return l;
}

- (void)make {
    _panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(0, 0, 360, 620)
                                        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable | NSWindowStyleMaskUtilityWindow
                                          backing:NSBackingStoreBuffered defer:NO];
    _panel.title = @"Controller Mapping";
    _panel.releasedWhenClosed = NO;
    _panel.floatingPanel = YES;
    _panel.becomesKeyOnlyIfNeeded = YES;   // a button click never takes the key window: the game keeps the keyboard
    _panel.collectionBehavior = NSWindowCollectionBehaviorFullScreenAuxiliary;
    _panel.minSize = NSMakeSize(300, 300);
    _panel.delegate = self;
    _buttons = [NSMutableDictionary dictionary]; _rows = [NSMutableDictionary dictionary]; _mouseViews = [NSMutableArray array];

    // three columns side by side, so the whole map shows at once beside a fullscreen game: Buttons; the sticks and the D-pad; Motion and the mouse
    NSStackView *col[3];
    for (int c = 0; c < 3; c++) {
        col[c] = [NSStackView stackViewWithViews:@[]];
        col[c].orientation = NSUserInterfaceLayoutOrientationVertical; col[c].alignment = NSLayoutAttributeLeading; col[c].spacing = 6;
        col[c].edgeInsets = NSEdgeInsetsMake(10, 14, 10, 14);
        [col[c].widthAnchor constraintEqualToConstant:320].active = YES;
    }
    static const int order[KM_NGROUPS] = {2, 0, 1, 3, 4}, column[KM_NGROUPS] = {0, 1, 1, 1, 2};   // km_groups' indexes: Buttons, Left stick, Right stick, D-pad, Motion
    for (int k = 0; k < KM_NGROUPS; k++) {
        int g = order[k]; NSStackView *rows = col[column[k]];
        NSTextField *h = [self label:@(km_groups[g].title) bold:YES];
        if (rows.views.count) [rows setCustomSpacing:14 afterView:rows.views.lastObject];
        [rows addView:h inGravity:NSStackViewGravityTop];
        for (int i = 0; i < km_groups[g].n; i++) {
            int t = km_groups[g].targets[i];
            NSButton *b = [NSButton buttonWithTitle:@"" target:self action:@selector(pick:)];
            b.tag = t; b.bezelStyle = NSBezelStyleRounded;
            [b.widthAnchor constraintEqualToConstant:150].active = YES;
            b.menu = [self menuFor:t];   // right-click: clear, another input, the mouse's directions
            _buttons[@(t)] = b;
            NSTextField *name = [self label:@(km_targets[t].label) bold:NO];
            NSView *spacer = [NSView new]; [spacer setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
            NSStackView *row = [NSStackView stackViewWithViews:@[name, spacer, b]];
            row.orientation = NSUserInterfaceLayoutOrientationHorizontal;
            [rows addView:row inGravity:NSStackViewGravityTop];
            [row.widthAnchor constraintEqualToAnchor:rows.widthAnchor constant:-28].active = YES;
            _rows[@(t)] = row;
        }
    }
    // Mouse and trackpad: the mouse's four directions on one output (or none; Custom while they are bound otherwise), then each output's speed and Invert Y while it takes the mouse
    NSStackView *rows = col[2];
    NSTextField *mh = [self label:@"Mouse and trackpad" bold:YES];
    [rows setCustomSpacing:14 afterView:rows.views.lastObject]; [rows addView:mh inGravity:NSStackViewGravityTop]; [_mouseViews addObject:mh];
    _mouse = [[NSPopUpButton alloc] initWithFrame:NSZeroRect pullsDown:YES]; [_mouse addItemWithTitle:@""];
    [_mouse addItemWithTitle:@"None"]; _mouse.lastItem.tag = -1; _mouse.lastItem.target = self; _mouse.lastItem.action = @selector(mouseUse:);
    for (int o = 0; o < KM_OUTS; o++) { [_mouse addItemWithTitle:@(km_out_labels[o])]; _mouse.lastItem.tag = o; _mouse.lastItem.target = self; _mouse.lastItem.action = @selector(mouseUse:); }
    [_mouse.widthAnchor constraintEqualToConstant:150].active = YES;
    NSMutableArray *mrows = [NSMutableArray arrayWithObject:@[@"Mouse moves", _mouse]];
    for (int o = 0; o < KM_OUTS; o++) {
        _speed[o] = [NSSlider sliderWithValue:1 minValue:0.2 maxValue:10 target:self action:@selector(mouseSpeed:)]; _speed[o].tag = o;   // continuous: the value follows the drag, saved when let go
        [_speed[o].widthAnchor constraintEqualToConstant:90].active = YES;
        _speedValue[o] = [self label:@"" bold:NO];
        _invert[o] = [NSButton checkboxWithTitle:@"Invert Y axis" target:self action:@selector(mouseInvert:)]; _invert[o].tag = o;
        [mrows addObject:@[[NSString stringWithFormat:@"%s sensitivity", km_out_labels[o]], [NSStackView stackViewWithViews:@[_speed[o], _speedValue[o]]]]];
        [mrows addObject:@[@"", _invert[o]]];   // its own row, so its title is never cut
    }
    for (NSUInteger i = 0; i < mrows.count; i++) {   // a label on the left, its control on the right, as the button rows
        NSArray *r = mrows[i];
        NSView *sp = [NSView new]; [sp setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
        NSStackView *row = [NSStackView stackViewWithViews:@[[self label:r[0] bold:NO], sp, r[1]]];
        [rows addView:row inGravity:NSStackViewGravityTop];
        [row.widthAnchor constraintEqualToAnchor:rows.widthAnchor constant:-28].active = YES;
        if (i) { if (i % 2) _tune[i / 2] = row; else _invRow[i / 2 - 1] = row; }   // an output's sensitivity row and Invert Y axis row, hidden while it takes no mouse
        else [_mouseViews addObject:row];
    }
    NSTextField *how = [self label:@"A click on the game captures the pointer; Esc lets it go. Right-click a row for a single mouse direction (Mouse \u2192 on a button: a quick flick presses it)." bold:NO];
    how.font = [NSFont systemFontOfSize:NSFont.smallSystemFontSize]; how.textColor = NSColor.secondaryLabelColor; how.lineBreakMode = NSLineBreakByWordWrapping; how.maximumNumberOfLines = 4;
    [how setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
    [rows addView:how inGravity:NSStackViewGravityTop]; [_mouseViews addObject:how];
    [how.widthAnchor constraintEqualToAnchor:rows.widthAnchor constant:-28].active = YES;
    NSStackView *cols = [NSStackView stackViewWithViews:@[col[0], col[1], col[2]]];
    cols.orientation = NSUserInterfaceLayoutOrientationHorizontal; cols.alignment = NSLayoutAttributeTop; cols.spacing = 0;
    NSScrollView *scroll = [NSScrollView new];   // kept for a small screen or a shrunk panel
    scroll.hasVerticalScroller = YES; scroll.hasHorizontalScroller = YES; scroll.autohidesScrollers = YES; scroll.drawsBackground = NO;
    NSClipView *clip = scroll.contentView;
    cols.translatesAutoresizingMaskIntoConstraints = NO;
    scroll.documentView = cols;
    [cols.leadingAnchor constraintEqualToAnchor:clip.leadingAnchor].active = YES;
    [cols.topAnchor constraintEqualToAnchor:clip.topAnchor].active = YES;

    _presets = [[NSPopUpButton alloc] initWithFrame:NSZeroRect pullsDown:YES];
    [_presets addItemWithTitle:@"Presets"];
    _presets.menu.delegate = self;   // the items: menuNeedsUpdate, from the folder at every open
    NSMutableArray *names = [NSMutableArray array]; for (int p = 0; p < KM_PLAYERS; p++) [names addObject:[NSString stringWithFormat:@"Player %d", p + 1]];
    _player = [NSSegmentedControl segmentedControlWithLabels:names trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(playerPick:)];   // the players, a tab each
    _device = [NSSegmentedControl segmentedControlWithLabels:@[@"Keyboard & mouse", @"Controller"] trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(devicePick:)];
    NSView *gap = [NSView new]; [gap setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *bar = [NSStackView stackViewWithViews:@[_device, gap, _presets]];   // under the players: player 1's device, and the presets
    NSStackView *top = [NSStackView stackViewWithViews:@[_player, bar]]; top.orientation = NSUserInterfaceLayoutOrientationVertical; top.alignment = NSLayoutAttributeLeading;
    [bar.widthAnchor constraintEqualToAnchor:top.widthAnchor].active = YES;
    _status = [self label:@"Click a button, then press its key, click a mouse button or press a controller's (Shift + a key: a chord)." bold:NO];
    _status.lineBreakMode = NSLineBreakByWordWrapping; _status.maximumNumberOfLines = 3;
    [_status setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
    _note = [self label:@"" bold:NO];
    _note.font = [NSFont systemFontOfSize:NSFont.smallSystemFontSize]; _note.textColor = NSColor.secondaryLabelColor;
    _note.lineBreakMode = NSLineBreakByWordWrapping; _note.maximumNumberOfLines = 3;
    [_note setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];

    NSView *content = [NSView new];
    for (NSView *v in @[top, scroll, _status, _note]) { v.translatesAutoresizingMaskIntoConstraints = NO; [content addSubview:v]; }
    [NSLayoutConstraint activateConstraints:@[
        [top.topAnchor constraintEqualToAnchor:content.topAnchor constant:10], [top.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:14],
        [top.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-14],
        [scroll.topAnchor constraintEqualToAnchor:top.bottomAnchor constant:8], [scroll.leadingAnchor constraintEqualToAnchor:content.leadingAnchor],
        [scroll.trailingAnchor constraintEqualToAnchor:content.trailingAnchor],
        [_status.topAnchor constraintEqualToAnchor:scroll.bottomAnchor constant:8], [_status.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:14],
        [_status.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-14],
        [_note.topAnchor constraintEqualToAnchor:_status.bottomAnchor constant:4], [_note.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:14],
        [_note.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-14], [_note.bottomAnchor constraintEqualToAnchor:content.bottomAnchor constant:-10],
    ]];
    _panel.contentView = content;
    NSSize fit = cols.fittingSize, screen = (_panel.screen ?: NSScreen.mainScreen).visibleFrame.size;   // open at the size the map needs, within the screen
    [_panel setContentSize:NSMakeSize(MIN(fit.width, screen.width - 40), MIN(fit.height + 110, screen.height - 60))];
    [_panel center];
    _panel.frameAutosaveName = @"DmControllerMappingPanel";
}

// A row's menu: Clear, Add Input…, and in the keyboard's view the mouse's four directions (added to the row's inputs); a motion row's has only Clear and the directions
- (NSMenu *)menuFor:(int)t {
    NSMenu *m = [NSMenu new];
    NSMenuItem *none = [m addItemWithTitle:@"Clear" action:@selector(clearKey:) keyEquivalent:@""]; none.target = self; none.tag = t;
    if (!km_is_motion(t)) { NSMenuItem *add = [m addItemWithTitle:@"Add Input\u2026" action:@selector(addKey:) keyEquivalent:@""]; add.target = self; add.tag = t; }
    if (kp_view() == KM_DEV_CONTROLLER) return m;
    [m addItem:NSMenuItem.separatorItem];
    for (int d = 0; d < KM_MAXIS_N; d++) {
        char l[64]; NSMenuItem *it = [m addItemWithTitle:@(km_slot_label(KM_MAXIS + d, l, sizeof l)) action:@selector(mouseDir:) keyEquivalent:@""];
        it.target = self; it.tag = t * KM_MAXIS_N + d;
    }
    return m;
}

- (void)refresh {
    int v = kp_view();
    for (NSNumber *k in _buttons) {
        int t = k.intValue; _buttons[k].title = g_kp_capture == t ? (v == KM_DEV_KEYBOARD ? @"Press a key\u2026" : @"Press a button\u2026") : kp_keys(t);
        _buttons[k].menu = [self menuFor:t]; _rows[k].hidden = v == KM_DEV_CONTROLLER && km_is_motion(t);
    }
    for (NSView *mv in _mouseViews) mv.hidden = v == KM_DEV_CONTROLLER;
    _player.selectedSegment = g_kp_player; _device.selectedSegment = v; _device.enabled = g_kp_player == 0;
    int dest = km_mouse_dest(g_kp_map);
    _mouse.itemArray[0].title = dest == -1 ? @"None" : dest == -2 ? @"Custom" : @(km_out_labels[dest]);
    for (int o = 0; o < KM_OUTS; o++) {
        _tune[o].hidden = v == KM_DEV_CONTROLLER || !km_mouse_moves(g_kp_map, o); _invRow[o].hidden = v == KM_DEV_CONTROLLER || dest != o;
        _speed[o].doubleValue = g_kp_map->mouse_speed[o]; _speedValue[o].stringValue = [NSString stringWithFormat:@"%.1f", g_kp_map->mouse_speed[o]];
        _invert[o].state = km_mouse_inverted(g_kp_map, o) ? NSControlStateValueOn : NSControlStateValueOff;
        _invert[o].enabled = dest == o;
    }
    int active = kp_active();
    _presets.itemArray[0].title = [NSString stringWithFormat:@"Preset: %s", active >= 0 ? g_kp_presets[active].name : "Custom"];
    _note.stringValue = kp_fixed() == 1 ? @"DM_KEYMAP is set by an env file: changes last until the game quits." : kp_fixed() ? @"Saved choices are off (DM_SAVED_CHOICES=0): changes last until the game quits." :
                        v == KM_DEV_CONTROLLER ? @"Changes are saved for the next start. A controller's buttons are named for where they are, as on any controller." : @"Changes are saved for the next start.";
}

- (void)playerPick:(NSSegmentedControl *)p { [self stopCapture]; g_kp_player = (int)p.selectedSegment; _status.stringValue = @""; [self refresh]; }
- (void)devicePick:(NSSegmentedControl *)c { [self stopCapture]; g_kp_device = (int)c.selectedSegment; _status.stringValue = @""; [self refresh]; }

- (void)show {
    ml_release();   // the pointer free for the panel
    if (!_panel) [self make];
    [_panel orderFront:nil];
    [self refresh];
}

- (void)changed:(NSString *)status {
    if (g_kp_changed) g_kp_changed();
    if (!kp_fixed()) {
        keymap d; km_default(&d); NSUserDefaults *u = NSUserDefaults.standardUserDefaults;
        if (km_same(&d, g_kp_map)) [u removeObjectForKey:@"launcher.DM_KEYMAP"];
        else {
            static char s[KM_FORMAT_MAX];
            if (km_format(g_kp_map, s, sizeof s) < (int)sizeof s) [u setObject:@(s) forKey:@"launcher.DM_KEYMAP"];
            else { LOG("[RED] front end: controller mapping too long to save (%d bytes at most): not saved", KM_FORMAT_MAX - 1); status = @"The map is too long to save; it lasts until the game quits."; }
        }
    }
    static char s[KM_FORMAT_MAX]; km_format(g_kp_map, s, sizeof s); LOG("front end: controller mapping changed in the panel: %s", s);
    _status.stringValue = status;
    [self refresh];
}

- (void)pick:(NSButton *)b {
    int t = (int)b.tag;
    if (km_is_motion(t)) { [self stopCapture]; [NSMenu popUpContextMenu:b.menu withEvent:NSApp.currentEvent forView:b]; return; }   // mouse movement only: its menu
    if (g_kp_capture == t) { [self cancelCapture]; return; }
    [self startCapture:t add:0];
    _status.stringValue = [self waitText:t add:0];
    [self refresh];
}
- (NSString *)waitText:(int)t add:(int)add {   // what the wait for an input says
    if (kp_view() == KM_DEV_KEYBOARD) return [NSString stringWithFormat:@"Press %s key or click a mouse button for %s (Esc stops).", add ? "another" : "a", km_targets[t].label];
    return [NSString stringWithFormat:@"Press %s button or push a stick on player %d's controller for %s (Esc stops).", add ? "another" : "a", g_kp_player + 1, km_targets[t].label];
}

- (void)addKey:(NSMenuItem *)it {
    int t = (int)it.tag; [self startCapture:t add:1];
    _status.stringValue = [self waitText:t add:1];
    [self refresh];
}

- (void)clearKey:(NSMenuItem *)it {
    [self stopCapture];
    km_view_clear(g_kp_map, kp_view(), g_kp_player, (int)it.tag);
    [self changed:[NSString stringWithFormat:@"%s has no input.", km_targets[it.tag].label]];
}

- (void)mouseDir:(NSMenuItem *)it {   // a mouse direction added to the row's inputs (taken from whatever had it)
    [self stopCapture];
    int t = (int)it.tag / KM_MAXIS_N, slot = KM_MAXIS + (int)it.tag % KM_MAXIS_N, was = km_get(g_kp_map, 0, slot);
    km_bind(g_kp_map, 0, t, slot);
    char l[64]; NSString *dir = @(km_slot_label(slot, l, sizeof l));
    [self changed:was != KM_NONE && was != t ? [NSString stringWithFormat:@"%@ is %s now, no longer %s; click the game to capture the pointer.", dir, km_targets[t].label, km_targets[was].label]
                                             : [NSString stringWithFormat:@"%@ is %s too; click the game to capture the pointer.", dir, km_targets[t].label]];
}

- (void)mouseUse:(NSMenuItem *)it {   // the mouse's four directions on one output, or none
    [self stopCapture];
    int o = (int)it.tag; km_mouse_use(g_kp_map, o);
    if (!km_mouse_on(g_kp_map)) ml_release();
    [self changed:o < 0 ? @"The mouse moves nothing." : [NSString stringWithFormat:@"The mouse moves the %s; click the game to capture the pointer.", km_out_labels[o]]];
}
- (void)mouseSpeed:(NSSlider *)s {   // while dragging the value is shown and used, let go it is saved
    int o = (int)s.tag; float v = (float)(round(s.doubleValue * 10) / 10);
    g_kp_map->mouse_speed[o] = v; _speedValue[o].stringValue = [NSString stringWithFormat:@"%.1f", v];
    if (NSApp.currentEvent.type != NSEventTypeLeftMouseDragged) [self changed:[NSString stringWithFormat:@"%s: mouse sensitivity %.1f.", km_out_labels[o], v]];
}
- (void)mouseInvert:(NSButton *)b {   // mouse up and down swapped on the output
    int o = (int)b.tag; km_mouse_invert(g_kp_map, o, b.state == NSControlStateValueOn);
    [self changed:[NSString stringWithFormat:@"%s: Invert Y axis %@.", km_out_labels[o], km_mouse_inverted(g_kp_map, o) ? @"on" : @"off"]];
}

- (void)menuNeedsUpdate:(NSMenu *)menu {   // the view's device's presets: Default and the preset files, then saving and the folder
    int active = kp_active();
    [menu removeAllItems];
    [menu addItemWithTitle:[NSString stringWithFormat:@"Preset: %s", active >= 0 ? g_kp_presets[active].name : "Custom"] action:nil keyEquivalent:@""];   // a pull-down's first item is its title
    for (int i = 0; i < g_kp_npresets; i++) {
        NSMenuItem *it = [menu addItemWithTitle:@(g_kp_presets[i].name) action:@selector(preset:) keyEquivalent:@""]; it.target = self; it.tag = i;
        if (i == active) it.state = NSControlStateValueOn;   // the preset the view is
    }
    [menu addItem:NSMenuItem.separatorItem];
    [menu addItemWithTitle:@"Save as Preset\u2026" action:@selector(savePreset:) keyEquivalent:@""].target = self;
    [menu addItemWithTitle:@"Show Presets Folder" action:@selector(showFolder:) keyEquivalent:@""].target = self;
}

- (void)preset:(NSMenuItem *)it {
    if (it.tag < 0 || it.tag >= g_kp_npresets) return;
    [self stopCapture];
    km_preset_apply(g_kp_map, &g_kp_presets[it.tag].map, kp_view(), g_kp_player);
    [self changed:[NSString stringWithFormat:@"%s %s layout.", g_kp_presets[it.tag].name, kp_view() == KM_DEV_KEYBOARD ? "keyboard" : "controller"]];
}

// The view as a preset of its device, under a name the player types (a file of that name is replaced). The question takes the keyboard from the game until it is answered
- (void)savePreset:(id)sender {
    (void)sender; [self stopCapture]; [self refresh];
    NSAlert *a = [NSAlert new];
    a.messageText = kp_view() == KM_DEV_KEYBOARD ? @"Save Keyboard Preset" : @"Save Controller Preset"; a.informativeText = @"A preset in the presets folder, for every game. A preset of the same name is replaced.";
    NSTextField *f = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 260, 24)]; f.placeholderString = @"Name";
    a.accessoryView = f; [a addButtonWithTitle:@"Save"]; [a addButtonWithTitle:@"Cancel"];
    a.window.initialFirstResponder = f;
    NSModalResponse r = [a runModal];
    NSString *name = [f.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
    if (r != NSAlertFirstButtonReturn || !name.length) return;
    char path[1024] = "";
    if (km_preset_save(g_kp_map, kp_view(), g_kp_player, name.UTF8String, path, sizeof path)) { _status.stringValue = [NSString stringWithFormat:@"Could not save the preset%s%s: %s", *path ? " " : "", path, strerror(errno)]; return; }
    LOG("front end: controls saved as preset '%s': %s", name.UTF8String, path);
    _status.stringValue = [NSString stringWithFormat:@"Saved as %@ (%@).", name, @(path).lastPathComponent];
}

- (void)showFolder:(id)sender {
    (void)sender; char dir[1024]; if (!km_preset_dir(dir, sizeof dir)) return;
    [NSFileManager.defaultManager createDirectoryAtPath:@(dir) withIntermediateDirectories:YES attributes:nil error:nil];
    [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:@(dir)]];
}

- (void)bindKey:(int)slot {   // a key or a chord (input_map.h: layer * KM_KEYS + key code), or a controller's input (KM_PAD + source)
    int t = g_kp_capture, add = g_kp_add, v = kp_view(); [self stopCapture];
    int was = t < 0 ? -2 : km_view_bind(g_kp_map, v, g_kp_player, t, slot, add);
    if (was == -2) { NSBeep(); return; }
    char k[64]; NSString *key = @(km_slot_label(slot, k, sizeof k));
    NSString *s = [NSString stringWithFormat:add ? @"%@ is %s too." : @"%@ is %s.", key, km_targets[t].label];
    if (was >= 0) {
        int in[KM_SLOTS], left = km_view_inputs(g_kp_map, v, g_kp_player, was, in, KM_SLOTS);
        s = [NSString stringWithFormat:@"%@ is %s now; %s %s.", key, km_targets[t].label, km_targets[was].label, left ? "keeps its other inputs" : "has no input"];
    }
    [self changed:s];
}

// The wait for an input: a key or a mouse button (kp_take_key, kp_click), or a controller's input newly held (the host's raw state, read 60 times a second: one held already
// when the wait began binds only once let go and pressed again)
- (void)startCapture:(int)t add:(int)add {
    [self stopCapture];
    g_kp_capture = t; g_kp_add = add;
    if (kp_view() != KM_DEV_CONTROLLER) return;   // the keyboard's view: kp_take_key and kp_click
    int p = g_kp_player; g_kp_pad_held = dm_pad_raw_sources(p);   // the player's own controllers
    g_kp_pad_timer = [NSTimer timerWithTimeInterval:1.0 / 60 repeats:YES block:^(NSTimer *tm) { (void)tm;
        uint32_t now = dm_pad_raw_sources(p), fresh = now & ~g_kp_pad_held; g_kp_pad_held &= now;
        if (fresh && g_kp_capture >= 0) [g_kp bindKey:KM_PAD + __builtin_ctz(fresh)];
    }];
    [NSRunLoop.mainRunLoop addTimer:g_kp_pad_timer forMode:NSRunLoopCommonModes];
}
- (void)stopCapture { g_kp_capture = -1; g_kp_add = 0; [g_kp_pad_timer invalidate]; g_kp_pad_timer = nil; }
- (void)cancelCapture { [self stopCapture]; _status.stringValue = @""; [self refresh]; }

- (BOOL)windowShouldClose:(NSWindow *)w { (void)w; [self stopCapture]; [_panel orderOut:nil]; return NO; }
@end

// kb_on_key: while the panel waits for a key, the keys pressed are the panel's, and so are their releases. A key with a modifier held binds the chord (mods, KM_MOD_*);
// a modifier pressed and let go with no key between binds the modifier itself. Returns whether the key was taken
static uint8_t g_kp_taken[KM_KEYS];   // the keys the panel took, whose releases the game must not see either
static int g_kp_pending = -1;         // a modifier pressed while waiting: bound alone if let go first
static void kp_forget(void) { memset(g_kp_taken, 0, sizeof g_kp_taken); g_kp_pending = -1; }   // input let go (focus lost: a release may never come): no release is swallowed later
static int kp_take_key(int code, int down, int mods) {
    if (code < 0 || code >= KM_KEYS) return 0;
    if (!down) {
        if (code == g_kp_pending && g_kp_capture >= 0) [g_kp bindKey:code];
        if (code == g_kp_pending) g_kp_pending = -1;
        if (g_kp_taken[code]) { g_kp_taken[code] = 0; return 1; }
        return 0;
    }
    if (g_kp_capture < 0) return 0;
    g_kp_taken[code] = 1;
    if (kp_view() == KM_DEV_CONTROLLER) { if (code == 53 && !mods) [g_kp cancelCapture]; return 1; }   // a controller's view: Esc stops, no key binds
    if (km_is_modifier(code)) { g_kp_pending = code; return 1; }
    g_kp_pending = -1;
    int slot = km_layer(mods) * KM_KEYS + code;
    if (code == 53 && !mods) [g_kp cancelCapture];
    else if (km_slot_bindable(slot)) [g_kp bindKey:slot];
    else NSBeep();
    return 1;
}

// While the panel waits for a key, what a mouse press is (mouselook_mac.h): 1 the input to bind (anywhere in a window: the waiting button too, as in a game's keybinding
// screen), -1 on a window's frame (title bar, close button, edges: AppKit's); -2 the panel does not wait
static int kp_click(NSEvent *e) {
    if (g_kp_capture < 0 || !e.window || kp_view() == KM_DEV_CONTROLLER) return -2;
    NSView *cv = e.window.contentView;
    return [cv hitTest:cv.superview ? [cv.superview convertPoint:e.locationInWindow fromView:nil] : e.locationInWindow] ? 1 : -1;
}
static void kp_init(keymap *m, void (*changed)(void)) { g_kp_map = m; g_kp_changed = changed; }
static void kp_show(void) { if (!g_kp) g_kp = [DmKeymapPanel new]; [g_kp show]; }

@interface DmKeymapMenuTarget : NSObject @end
@implementation DmKeymapMenuTarget
- (void)show:(id)sender { (void)sender; kp_show(); }
@end
