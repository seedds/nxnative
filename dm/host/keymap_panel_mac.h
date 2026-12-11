// The in-game Controller Mapping panel (Window › Controller Mapping…, ⌘⇧K): the key bindings (input_map.h) while the game runs, one device at a time (the device menu): the
// keyboard and mouse, a connected controller (the default mapping until a change gives it its own; Preset › Default drops it) or the mapping of a controller not connected. A key pressed, or a button on a controller that is a player, while the panel waits for no input, shows that device.
// Each button, stick direction and motion turn with its inputs; click one, then press a key (or hold Shift, Control or Option and press a key for a chord) or click a mouse
// button, or press a button or push a stick on that controller (Esc stops). Each kind of device has its own presets. A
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

static DmKeymapPanel *g_kp;
static int g_kp_add;                 // the input awaited is added to the target's (Add Input…), not in place of them
static int g_kp_capture = -1;         // the target waiting for an input, -1 none

static int g_kp_device;                  // the view: KM_DEV_KEYBOARD, or KM_DEV_CONTROLLER: the controller g_kp_key's
static char g_kp_key[KM_PAD_NAME];       // the controller's key (input_map.h km_pad_key)
static char g_kp_name[64];               // its name as the menu shows it
static NSTimer *g_kp_pad_timer;          // while the panel shows: a button newly pressed on a controller that is a player binds (while waiting) or shows that controller
static uint32_t g_kp_pad_held[DM_PLAYERS];   // each player's controller inputs held (the host's raw state): one held already binds only once let go and pressed again
static int kp_view(void) { return g_kp_device; }
static int kp_pad(void) { return g_kp_device == KM_DEV_CONTROLLER ? km_pad_find(&g_km, g_kp_key) : 0; }   // the controller map shown: the controller's own, else the default
static int kp_own(void) { return g_kp_device == KM_DEV_CONTROLLER && *g_kp_key && km_pad_own(&g_km, g_kp_key) >= 0; }   // the controller shown has a map of its own
// A controller map's key as a name ("xbox-wireless-controller": Xbox Wireless Controller), for a controller not connected
static void kp_key_name(const char *key, char *out, size_t n) {
    size_t k = 0; int up = 1;
    for (const char *c = key; *c && k + 1 < n; c++) { char ch = *c == '-' ? ' ' : *c; out[k++] = up && ch >= 'a' && ch <= 'z' ? (char)(ch - 'a' + 'A') : ch; up = ch == ' '; }
    out[n ? (k < n ? k : n - 1) : 0] = 0;
}

static km_preset g_kp_presets[KM_MAX_PRESETS]; static int g_kp_npresets;   // the view's device's presets, loaded at each refresh

static int kp_active(void) {   // the view's presets read again; the one the view is (its index), else -1: Custom
    char err[2048]; g_kp_npresets = km_presets_load(g_kp_presets, KM_MAX_PRESETS, kp_view(), err, sizeof err);
    static int logged; if (*err && !logged++) LOG("[RED] front end: controller mapping presets: entries skipped: %s", err);   // once: this runs at every refresh
    int active = -1;
    for (int i = 0; i < g_kp_npresets && active < 0; i++) if (km_preset_is(&g_km, &g_kp_presets[i].map, kp_view(), kp_pad())) active = i;
    return active;
}

static NSString *kp_keys(int t) {   // the target's inputs in the view, as the panel shows them
    int in[KM_SLOTS], n = km_view_inputs(&g_km, kp_view(), kp_pad(), t, in, KM_SLOTS);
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
    NSPopUpButton *_device;
    NSSegmentedControl *_tpMode; NSPopUpButton *_hold; NSView *_tpRow, *_holdRow;   // the trackpad's mode (TRACKPAD) and the mode shift's button (MOTIONHOLD), while the mouse is on a stick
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
    NSMutableArray *mrows = [NSMutableArray arrayWithObject:@[@"Moves", _mouse]];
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
    {   // the trackpad's mode and the mode shift, each a row as the others
        _tpMode = [NSSegmentedControl segmentedControlWithLabels:@[@"Stick", @"Swipe"] trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(trackpadMode:)];
        _hold = [[NSPopUpButton alloc] initWithFrame:NSZeroRect pullsDown:NO];
        [_hold addItemWithTitle:@"None"]; _hold.lastItem.tag = -1;
        static const int order[] = {KM_ZR, KM_ZL, KM_R, KM_L, KM_A, KM_B, KM_X, KM_Y, KM_LS, KM_RS, KM_PLUS, KM_MINUS, KM_DLEFT, KM_DUP, KM_DRIGHT, KM_DDOWN};
        for (size_t i = 0; i < sizeof order / sizeof *order; i++) { [_hold addItemWithTitle:@(km_targets[order[i]].label)]; _hold.lastItem.tag = order[i]; }
        _hold.target = self; _hold.action = @selector(motionHold:); [_hold.widthAnchor constraintEqualToConstant:150].active = YES;
        NSArray *ctl = @[_tpMode, _hold], *name = @[@"Trackpad", @"Motion while holding"];
        for (int i = 0; i < 2; i++) {
            NSView *sp = [NSView new]; [sp setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
            NSStackView *r = [NSStackView stackViewWithViews:@[[self label:name[i] bold:NO], sp, ctl[i]]];
            [rows addView:r inGravity:NSStackViewGravityTop]; [r.widthAnchor constraintEqualToAnchor:rows.widthAnchor constant:-28].active = YES;
            if (i) _holdRow = r; else _tpRow = r;
        }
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
    _device = [[NSPopUpButton alloc] initWithFrame:NSZeroRect pullsDown:NO];   // the devices: the items made again at each refresh (fillDevices)
    _device.target = self; _device.action = @selector(devicePick:);
    NSView *gap = [NSView new]; [gap setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *top = [NSStackView stackViewWithViews:@[_device, gap, _presets]];   // the device shown, and its presets
    _status = [self label:@"Press a key or a controller's button to show that device; click a row, then press its input (Shift + a key: a chord)." bold:NO];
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
    [self fillDevices];
    int dest = km_mouse_dest(&g_km);
    _mouse.itemArray[0].title = dest == -1 ? @"None" : dest == -2 ? @"Custom" : @(km_out_labels[dest]);
    int onStick = km_mouse_moves(&g_km, KM_OUT_RSTICK) || km_mouse_moves(&g_km, KM_OUT_LSTICK);
    _tpRow.hidden = _holdRow.hidden = v == KM_DEV_CONTROLLER || !onStick;
    _tpMode.selectedSegment = g_km.tp_mode == KM_TP_SWIPE ? 1 : 0;
    [_hold selectItemWithTag:g_km.motion_hold == KM_NONE ? -1 : g_km.motion_hold];
    for (int o = 0; o < KM_OUTS; o++) {
        _tune[o].hidden = v == KM_DEV_CONTROLLER || !km_mouse_moves(&g_km, o); _invRow[o].hidden = v == KM_DEV_CONTROLLER || dest != o;
        _speed[o].doubleValue = g_km.mouse_speed[o]; _speedValue[o].stringValue = [NSString stringWithFormat:@"%.1f", g_km.mouse_speed[o]];
        _invert[o].state = km_mouse_inverted(&g_km, o) ? NSControlStateValueOn : NSControlStateValueOff;
        _invert[o].enabled = dest == o;
    }
    int active = kp_active();
    _presets.itemArray[0].title = [NSString stringWithFormat:@"Preset: %s", active >= 0 ? g_kp_presets[active].name : "Custom"];
    NSString *whose = v != KM_DEV_CONTROLLER ? @"" : kp_own() ? [NSString stringWithFormat:@"The %s's own mapping (Preset › Default sets it back). ", g_kp_name]
                                                              : [NSString stringWithFormat:@"The %s has the default mapping; a change gives it its own. ", g_kp_name];
    _note.stringValue = [whose stringByAppendingString:kp_fixed() == 1 ? @"DM_KEYMAP is set by an env file: changes last until the game quits." : kp_fixed() ? @"Saved choices are off (DM_SAVED_CHOICES=0): changes last until the game quits." :
                        v == KM_DEV_CONTROLLER ? @"Changes are saved for the next start. A controller's buttons are named for where they are, as on any controller." : @"Changes are saved for the next start."];
}

// The device menu: Keyboard & Mouse, each controller that is a player (by its name, with its player), then the controller maps of controllers not connected.
// An item's represented object: a controller's key; none for the keyboard
- (void)fillDevices {
    [_device removeAllItems];
    NSMenuItem *kb = [_device.menu addItemWithTitle:@"Keyboard & Mouse" action:nil keyEquivalent:@""];
    NSMenuItem *sel = g_kp_device == KM_DEV_KEYBOARD ? kb : nil;
    NSMutableSet *seen = [NSMutableSet set]; char k[KM_PAD_NAME];
    for (int p = 0; p < DM_PLAYERS; p++) {
        const char *n = pad_player_name(p); if (!n || !*km_pad_key(n, k, sizeof k)) continue;
        NSString *key = @(k), *players = [NSString stringWithFormat:@"Player %d", p + 1];
        NSMenuItem *it = nil; for (NSMenuItem *i in _device.itemArray) if ([i.representedObject isEqual:key]) it = i;
        if (it) { it.title = [it.title stringByAppendingFormat:@", %d", p + 1]; continue; }   // two of a kind: one map, both players
        if (!seen.count) [_device.menu addItem:NSMenuItem.separatorItem];
        [seen addObject:key];
        it = [_device.menu addItemWithTitle:[NSString stringWithFormat:@"%s \u2014 %@", n, players] action:nil keyEquivalent:@""]; it.representedObject = key;
        if (g_kp_device == KM_DEV_CONTROLLER && !strcmp(k, g_kp_key)) { sel = it; snprintf(g_kp_name, sizeof g_kp_name, "%s", n); }
    }
    int sep = 0;
    for (int i = 1; i < KM_PADS && g_km.pad_name[i][0]; i++) {   // controller maps of controllers not connected (and the one shown, once it is gone)
        NSString *key = @(g_km.pad_name[i]); if ([seen containsObject:key]) continue;
        if (!sep++) [_device.menu addItem:NSMenuItem.separatorItem];
        char n[64]; kp_key_name(g_km.pad_name[i], n, sizeof n);
        NSMenuItem *it = [_device.menu addItemWithTitle:[NSString stringWithFormat:@"%s (not connected)", n] action:nil keyEquivalent:@""]; it.representedObject = key;
        if (g_kp_device == KM_DEV_CONTROLLER && !strcmp(g_km.pad_name[i], g_kp_key)) { sel = it; snprintf(g_kp_name, sizeof g_kp_name, "%s", n); }
    }
    if (!sel && g_kp_device == KM_DEV_CONTROLLER) {   // a controller gone, with no map of its own: shown until another device is picked
        sel = [_device.menu addItemWithTitle:[NSString stringWithFormat:@"%s (not connected)", g_kp_name] action:nil keyEquivalent:@""]; sel.representedObject = @(g_kp_key);
    }
    [_device selectItem:sel];
}
- (void)devicePick:(NSPopUpButton *)b { [self showDevice:b.selectedItem.representedObject name:b.selectedItem.title]; }
// Show a device: nil the keyboard and the mouse, else a controller's key
- (void)showDevice:(NSString *)key name:(NSString *)name {
    [self stopCapture]; _status.stringValue = @"";
    g_kp_device = key ? KM_DEV_CONTROLLER : KM_DEV_KEYBOARD;
    snprintf(g_kp_key, sizeof g_kp_key, "%s", key ? key.UTF8String : "");
    NSRange r = [name rangeOfString:@" \u2014 "]; if (r.location != NSNotFound) name = [name substringToIndex:r.location];
    snprintf(g_kp_name, sizeof g_kp_name, "%s", name.UTF8String);
    [self refresh];
}
- (BOOL)visible { return _panel.visible; }

- (void)show:(id)sender {   // Window › Controller Mapping… (the menu item's target)
    (void)sender;
    ml_release();   // the pointer free for the panel
    if (!_panel) [self make];
    [_panel orderFront:nil];
    [self refresh];
    if (!g_kp_pad_timer) {   // the controllers' fresh presses, 60 times a second: while an input is awaited on a controller's view, that kind's binds; else one shows its controller
        for (int p = 0; p < DM_PLAYERS; p++) g_kp_pad_held[p] = dm_pad_raw_sources(p);
        g_kp_pad_timer = [NSTimer timerWithTimeInterval:1.0 / 60 repeats:YES block:^(NSTimer *tm) { (void)tm;
            for (int p = 0; p < DM_PLAYERS; p++) {
                uint32_t now = dm_pad_raw_sources(p), fresh = now & ~g_kp_pad_held[p]; g_kp_pad_held[p] = now;
                const char *n = pad_player_name(p); char k[KM_PAD_NAME];
                if (!fresh || !n || !*km_pad_key(n, k, sizeof k)) continue;
                int shown = g_kp_device == KM_DEV_CONTROLLER && !strcmp(k, g_kp_key);
                if (g_kp_capture >= 0) { if (shown) [g_kp bindKey:KM_PAD + __builtin_ctz(fresh)]; }
                else if (!shown) [g_kp showDevice:@(k) name:@(n)];
            }
        }];
        [NSRunLoop.mainRunLoop addTimer:g_kp_pad_timer forMode:NSRunLoopCommonModes];
    }
}
// The controller map a change goes to: the controller's own, made at its first change; -1 (and the status says so) when none is free
- (int)editPad {
    if (g_kp_device != KM_DEV_CONTROLLER) return 0;
    int i = km_pad_add(&g_km, g_kp_key, 0);
    if (i < 0) { NSBeep(); _status.stringValue = [NSString stringWithFormat:@"%d kinds of controller have a mapping of their own already: set one back to Preset \u203a Default first.", KM_PADS - 1]; }
    return i;
}

- (void)changed:(NSString *)status {
    kb_map_changed();
    static char s[KM_FORMAT_MAX]; int n = km_format(&g_km, s, sizeof s);   // "" for the default: the saved choice removed
    if (!kp_fixed()) {
        NSUserDefaults *u = NSUserDefaults.standardUserDefaults;
        if (n >= (int)sizeof s) { LOG("[RED] front end: controller mapping too long to save (%d bytes at most): not saved", KM_FORMAT_MAX - 1); status = @"The map is too long to save; it lasts until the game quits."; }
        else if (!n) [u removeObjectForKey:@"launcher.DM_KEYMAP"];
        else [u setObject:@(s) forKey:@"launcher.DM_KEYMAP"];
    }
    LOG("front end: controller mapping changed in the panel: %s", s);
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
    return [NSString stringWithFormat:@"Press %s button or push a stick on the %s for %s (Esc stops).", add ? "another" : "a", g_kp_name, km_targets[t].label];
}

- (void)addKey:(NSMenuItem *)it {
    int t = (int)it.tag; [self startCapture:t add:1];
    _status.stringValue = [self waitText:t add:1];
    [self refresh];
}

- (void)clearKey:(NSMenuItem *)it {
    [self stopCapture];
    int pad = [self editPad]; if (pad < 0) return;
    km_view_clear(&g_km, kp_view(), pad, (int)it.tag);
    [self changed:[NSString stringWithFormat:@"%s has no input.", km_targets[it.tag].label]];
}

- (void)mouseDir:(NSMenuItem *)it {   // a mouse direction added to the row's inputs (taken from whatever had it)
    [self stopCapture];
    int t = (int)it.tag / KM_MAXIS_N, slot = KM_MAXIS + (int)it.tag % KM_MAXIS_N, was = km_get(&g_km, 0, slot);
    km_bind(&g_km, 0, t, slot);
    char l[64]; NSString *dir = @(km_slot_label(slot, l, sizeof l));
    [self changed:was != KM_NONE && was != t ? [NSString stringWithFormat:@"%@ is %s now, no longer %s; click the game to capture the pointer.", dir, km_targets[t].label, km_targets[was].label]
                                             : [NSString stringWithFormat:@"%@ is %s too; click the game to capture the pointer.", dir, km_targets[t].label]];
}

- (void)mouseUse:(NSMenuItem *)it {   // the mouse's four directions on one output, or none
    [self stopCapture];
    int o = (int)it.tag; km_mouse_use(&g_km, o);
    if (!km_mouse_on(&g_km)) ml_release();
    [self changed:o < 0 ? @"The mouse and the trackpad move nothing." : [NSString stringWithFormat:@"The mouse or a trackpad finger moves the %s; click the game to capture the pointer.", km_out_labels[o]]];
}
- (void)mouseSpeed:(NSSlider *)s {   // while dragging the value is shown and used, let go it is saved
    int o = (int)s.tag; float v = (float)(round(s.doubleValue * 10) / 10);
    g_km.mouse_speed[o] = v; _speedValue[o].stringValue = [NSString stringWithFormat:@"%.1f", v];
    if (NSApp.currentEvent.type != NSEventTypeLeftMouseDragged) [self changed:[NSString stringWithFormat:@"%s: speed %.1f.", km_out_labels[o], v]];
}
- (void)trackpadMode:(NSSegmentedControl *)c {   // a trackpad finger holds the stick (Stick) or moves it by its speed (Swipe)
    g_km.tp_mode = c.selectedSegment == 1 ? KM_TP_SWIPE : KM_TP_STICK;
    [self changed:g_km.tp_mode == KM_TP_SWIPE ? @"A trackpad moves the stick by its speed, as a mouse does." : @"A trackpad finger holds the stick by where it is from where it landed, as a thumb."];
}
- (void)motionHold:(NSPopUpButton *)p {   // the button whose holding turns the mouse and the trackpad to the motion controls
    int t = (int)p.selectedItem.tag; g_km.motion_hold = t < 0 ? KM_NONE : (uint8_t)t;
    [self changed:t < 0 ? @"No button turns the mouse to the motion controls." : [NSString stringWithFormat:@"While %s is held, the mouse and the trackpad turn the motion controls (a game's motion aiming).", km_targets[t].label]];
}
- (void)mouseInvert:(NSButton *)b {   // mouse up and down swapped on the output
    int o = (int)b.tag; km_mouse_invert(&g_km, o, b.state == NSControlStateValueOn);
    [self changed:[NSString stringWithFormat:@"%s: Invert Y axis %@.", km_out_labels[o], km_mouse_inverted(&g_km, o) ? @"on" : @"off"]];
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
    if (it.tag == 0 && kp_view() == KM_DEV_CONTROLLER) km_pad_remove(&g_km, km_pad_own(&g_km, g_kp_key));   // Default: the controller's own mapping dropped
    else { int pad = [self editPad]; if (pad < 0) return; km_preset_apply(&g_km, &g_kp_presets[it.tag].map, kp_view(), pad); }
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
    if (km_preset_save(&g_km, kp_view(), kp_pad(), name.UTF8String, path, sizeof path)) { _status.stringValue = [NSString stringWithFormat:@"Could not save the preset%s%s: %s", *path ? " " : "", path, strerror(errno)]; return; }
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
    int pad = t < 0 ? 0 : [self editPad]; if (pad < 0) return;
    int was = t < 0 ? -2 : km_view_bind(&g_km, v, pad, t, slot, add);
    if (was == -2) { NSBeep(); return; }
    char k[64]; NSString *key = @(km_slot_label(slot, k, sizeof k));
    NSString *s = [NSString stringWithFormat:add ? @"%@ is %s too." : @"%@ is %s.", key, km_targets[t].label];
    if (was >= 0) {
        int in[KM_SLOTS], left = km_view_inputs(&g_km, v, pad, was, in, KM_SLOTS);
        s = [NSString stringWithFormat:@"%@ is %s now; %s %s.", key, km_targets[t].label, km_targets[was].label, left ? "keeps its other inputs" : "has no input"];
    }
    [self changed:s];
}

// The wait for an input: a key or a mouse button (kp_take_key, kp_click), or a controller's input newly held (the panel's controller timer, -show:)
- (void)startCapture:(int)t add:(int)add {
    [self stopCapture];
    g_kp_capture = t; g_kp_add = add;
}
- (void)stopCapture { g_kp_capture = -1; g_kp_add = 0; }
- (void)cancelCapture { [self stopCapture]; _status.stringValue = @""; [self refresh]; }

- (BOOL)windowShouldClose:(NSWindow *)w { (void)w; [self stopCapture]; [g_kp_pad_timer invalidate]; g_kp_pad_timer = nil; [_panel orderOut:nil]; return NO; }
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
    if (g_kp_capture < 0) {   // nothing awaited: the key goes to the game, and a panel showing shows the keyboard
        if (g_kp && g_kp_device != KM_DEV_KEYBOARD && [g_kp visible]) [g_kp showDevice:nil name:@""];
        return 0;
    }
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
