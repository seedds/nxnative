// AppKit overlay view for the controller On-Screen Keyboard (swkbd_osk.h), matching home_quit_mac.h's
// dark surface / cream accent style. Supports live caret rendering, focus ring + press pulse,
// 3-state Shift/Caps & live dakuten styling, Min/Max status pill, direct mouse clicking, and
// optional subtle NSSound cues.
#pragma once
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#include "swkbd_osk.h"
#include "home_quit_mac.h"

@interface SwkbdOskView : HqScrim
@property (nonatomic, strong) NSView *card;
@property (nonatomic, strong) NSTextField *titleLabel;
@property (nonatomic, strong) NSTextField *infoLabel;
@property (nonatomic, strong) NSTextField *badgeLabel;
@property (nonatomic, strong) NSTextField *inputLabel;
@property (nonatomic, strong) NSTextField *statusLabel;
@property (nonatomic, strong) NSTextField *countLabel;
@property (nonatomic, strong) NSArray<NSArray<NSView *> *> *rowTiles;
@property (nonatomic, strong) NSArray<NSArray<NSTextField *> *> *rowLabels;
@property (nonatomic, strong) NSTextField *hintModLabel;
@property (nonatomic, assign) CGFloat scale;
@property (nonatomic, assign) osk_layout shownLayout;
@property (nonatomic, copy) void (^onKeyClick)(int row, int col);
- (instancetype)initWithFrame:(NSRect)frame
                        title:(NSString *)title
                         info:(NSString *)info
                      symbols:(NSDictionary<NSString *, NSString *> *)symbols;
- (void)updateWithState:(swkbd_osk *)osk;
@end

static inline NSView *osk_hint_item(NSString *symbol, NSString *fallback, NSString *text, CGFloat k, NSTextField **outLabel) {
    NSColor *fg = [NSColor colorWithWhite:1 alpha:0.78];
    NSImageView *icon = hq_glyph(symbol, fallback, 17 * k, fg);
    NSTextField *lbl = hq_label(text, 13 * k, NSFontWeightMedium, fg, 0);
    if (outLabel) *outLabel = lbl;
    NSStackView *row = [NSStackView stackViewWithViews:@[icon, lbl]];
    row.spacing = 5 * k;
    row.translatesAutoresizingMaskIntoConstraints = NO;
    return row;
}

static inline void osk_play_sound(uint32_t ev) {
    if (!ev) return;
    NSString *name = nil;
    if (ev & OSK_EV_BLOCKED) name = @"Basso";
    else if (ev & OSK_EV_OK) name = @"Glass";
    else if (ev & OSK_EV_CANCEL) name = @"Funk";
    else if (ev & (OSK_EV_TYPE | OSK_EV_DEL | OSK_EV_MODE)) name = @"Pop";
    else if (ev & OSK_EV_MOVE) name = @"Tink";
    if (!name) return;
    // soundNamed: returns a shared singleton whose play is a no-op while already playing;
    // keep a small round-robin pool of copies so rapid taps never drop ticks.
    enum { OSK_SND_POOL = 4 };
    static NSMutableDictionary<NSString *, NSMutableArray<NSSound *> *> *pools;
    static NSMutableDictionary<NSString *, NSNumber *> *cursors;
    if (!pools) { pools = [NSMutableDictionary dictionary]; cursors = [NSMutableDictionary dictionary]; }
    NSMutableArray<NSSound *> *pool = pools[name];
    if (!pool) {
        NSSound *base = [NSSound soundNamed:name];
        if (!base) return;
        pool = [NSMutableArray arrayWithCapacity:OSK_SND_POOL];
        for (int i = 0; i < OSK_SND_POOL; i++) {
            NSSound *copy = [base copy];
            if (copy) [pool addObject:copy];
        }
        if (!pool.count) return;
        pools[name] = pool;
    }
    NSUInteger idx = cursors[name].unsignedIntegerValue % pool.count;
    cursors[name] = @((idx + 1) % pool.count);
    NSSound *s = pool[idx];
    if (s.isPlaying) [s stop];
    s.currentTime = 0;
    s.volume = (ev & OSK_EV_MOVE) ? 0.08f : 0.14f;
    [s play];
}

static inline void osk_pulse_tile(NSView *tile) {
    CALayer *layer = tile.layer;
    if (!layer) return;
    if (!CGPointEqualToPoint(layer.anchorPoint, CGPointMake(0.5, 0.5))) {
        CGRect b = layer.bounds;
        layer.anchorPoint = CGPointMake(0.5, 0.5);
        layer.position = CGPointMake(NSMidX(tile.frame), NSMidY(tile.frame));
        layer.bounds = b;
    }
    CABasicAnimation *a = [CABasicAnimation animationWithKeyPath:@"transform.scale"];
    a.fromValue = @(0.93);
    a.toValue = @(1.0);
    a.duration = 0.09;
    a.timingFunction = [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseOut];
    [layer addAnimation:a forKey:@"oskPulse"];
}

@implementation SwkbdOskView

- (instancetype)initWithFrame:(NSRect)frame
                        title:(NSString *)title
                         info:(NSString *)info
                      symbols:(NSDictionary<NSString *, NSString *> *)symbols {
    self = [super initWithFrame:frame];
    if (!self) return nil;
    self.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.wantsLayer = YES;
    self.layer.backgroundColor = [NSColor colorWithWhite:0 alpha:0.64].CGColor;

    CGFloat k = hq_scale(frame.size);
    _scale = k;
    _shownLayout = (osk_layout)-1;

    CGFloat cardW = 880 * k;
    if (cardW > frame.size.width - 40) cardW = frame.size.width - 40;
    CGFloat pad = 28 * k;
    CGFloat innerW = cardW - 2 * pad;

    _card = [NSView new];
    _card.translatesAutoresizingMaskIntoConstraints = NO;
    _card.wantsLayer = YES;
    _card.layer.backgroundColor = HQ_SURFACE.CGColor;
    _card.layer.cornerRadius = 24 * k;
    _card.layer.borderWidth = 1;
    _card.layer.borderColor = [NSColor colorWithWhite:1 alpha:0.12].CGColor;
    [self addSubview:_card];

    _titleLabel = hq_label(title.length ? title : @"Input", 24 * k, NSFontWeightBold, NSColor.whiteColor, 0);
    _titleLabel.alignment = NSTextAlignmentLeft;
    _titleLabel.lineBreakMode = NSLineBreakByTruncatingTail;

    _badgeLabel = hq_label(@"EN", 14 * k, NSFontWeightBold, HQ_BACKGROUND, 0);
    NSView *badge = [NSView new];
    badge.translatesAutoresizingMaskIntoConstraints = NO;
    badge.wantsLayer = YES;
    badge.layer.backgroundColor = HQ_CREAM.CGColor;
    badge.layer.cornerRadius = 11 * k;
    [badge addSubview:_badgeLabel];
    [NSLayoutConstraint activateConstraints:@[
        [badge.widthAnchor constraintEqualToConstant:52 * k],
        [badge.heightAnchor constraintEqualToConstant:26 * k],
        [_badgeLabel.centerXAnchor constraintEqualToAnchor:badge.centerXAnchor],
        [_badgeLabel.centerYAnchor constraintEqualToAnchor:badge.centerYAnchor],
    ]];

    NSStackView *header = [NSStackView stackViewWithViews:@[_titleLabel, badge]];
    header.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    header.distribution = NSStackViewDistributionFill;
    header.spacing = 12 * k;
    header.translatesAutoresizingMaskIntoConstraints = NO;
    [_titleLabel setContentHuggingPriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];

    _infoLabel = hq_label(info ?: @"", 14 * k, NSFontWeightRegular, [NSColor colorWithWhite:1 alpha:0.62], 0);
    _infoLabel.alignment = NSTextAlignmentLeft;
    _infoLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    _infoLabel.hidden = info.length == 0;

    // Text input bar with live caret + status pill + length counter
    NSView *inputBox = [NSView new];
    inputBox.translatesAutoresizingMaskIntoConstraints = NO;
    inputBox.wantsLayer = YES;
    inputBox.layer.backgroundColor = HQ_BACKGROUND.CGColor;
    inputBox.layer.cornerRadius = 12 * k;
    inputBox.layer.borderWidth = 1;
    inputBox.layer.borderColor = [NSColor colorWithWhite:1 alpha:0.18].CGColor;

    _inputLabel = hq_label(@"", 26 * k, NSFontWeightSemibold, NSColor.whiteColor, 0);
    _inputLabel.alignment = NSTextAlignmentLeft;
    _inputLabel.lineBreakMode = NSLineBreakByTruncatingHead;
    _statusLabel = hq_label(@"", 12 * k, NSFontWeightSemibold, hq_color(1.0, 0.72, 0.42, 0.95), 0);
    _statusLabel.alignment = NSTextAlignmentRight;
    _countLabel = hq_label(@"", 14 * k, NSFontWeightMedium, [NSColor colorWithWhite:1 alpha:0.55], 0);
    _countLabel.alignment = NSTextAlignmentRight;
    [_statusLabel setContentHuggingPriority:NSLayoutPriorityRequired forOrientation:NSLayoutConstraintOrientationHorizontal];
    [_countLabel setContentHuggingPriority:NSLayoutPriorityRequired forOrientation:NSLayoutConstraintOrientationHorizontal];
    [_inputLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];

    [inputBox addSubview:_inputLabel];
    [inputBox addSubview:_statusLabel];
    [inputBox addSubview:_countLabel];
    [NSLayoutConstraint activateConstraints:@[
        [inputBox.heightAnchor constraintEqualToConstant:54 * k],
        [_inputLabel.leadingAnchor constraintEqualToAnchor:inputBox.leadingAnchor constant:16 * k],
        [_inputLabel.trailingAnchor constraintEqualToAnchor:_statusLabel.leadingAnchor constant:-10 * k],
        [_inputLabel.centerYAnchor constraintEqualToAnchor:inputBox.centerYAnchor],
        [_statusLabel.trailingAnchor constraintEqualToAnchor:_countLabel.leadingAnchor constant:-10 * k],
        [_statusLabel.centerYAnchor constraintEqualToAnchor:inputBox.centerYAnchor],
        [_countLabel.trailingAnchor constraintEqualToAnchor:inputBox.trailingAnchor constant:-16 * k],
        [_countLabel.centerYAnchor constraintEqualToAnchor:inputBox.centerYAnchor],
    ]];

    // Key grid rows (reusable across all layouts)
    CGFloat gap = 6 * k;
    CGFloat keyH = 48 * k;
    NSMutableArray *allRows = [NSMutableArray arrayWithCapacity:OSK_ROWS];
    NSMutableArray *allTiles = [NSMutableArray arrayWithCapacity:OSK_ROWS];
    NSMutableArray *allLabels = [NSMutableArray arrayWithCapacity:OSK_ROWS];
    const osk_row *defRows = osk_rows(OSK_LAYOUT_EN_LOWER);

    for (int r = 0; r < OSK_ROWS; r++) {
        int count = defRows[r].count;
        int totalWeight = 0;
        for (int c = 0; c < count; c++) totalWeight += defRows[r].keys[c].weight;
        NSView *rowView = [NSView new];
        rowView.translatesAutoresizingMaskIntoConstraints = NO;
        [rowView.heightAnchor constraintEqualToConstant:keyH].active = YES;

        CGFloat usableW = innerW - gap * (count - 1);
        CGFloat x = 0;
        NSMutableArray *tiles = [NSMutableArray arrayWithCapacity:(NSUInteger)count];
        NSMutableArray *labels = [NSMutableArray arrayWithCapacity:(NSUInteger)count];
        for (int c = 0; c < count; c++) {
            CGFloat w = floor(usableW * defRows[r].keys[c].weight / totalWeight);
            if (c == count - 1) w = innerW - x;
            NSView *tile = [[NSView alloc] initWithFrame:NSMakeRect(x, 0, w, keyH)];
            tile.wantsLayer = YES;
            tile.layer.cornerRadius = 10 * k;
            tile.layer.backgroundColor = hq_color(0.18, 0.18, 0.20, 1).CGColor;

            NSTextField *lbl = hq_label(@(defRows[r].keys[c].label), (r == OSK_ROWS - 1 ? 14 : 21) * k, NSFontWeightSemibold, NSColor.whiteColor, 0);
            lbl.translatesAutoresizingMaskIntoConstraints = NO;
            [tile addSubview:lbl];
            [NSLayoutConstraint activateConstraints:@[
                [lbl.centerXAnchor constraintEqualToAnchor:tile.centerXAnchor],
                [lbl.centerYAnchor constraintEqualToAnchor:tile.centerYAnchor],
                [lbl.widthAnchor constraintLessThanOrEqualToConstant:w - 6 * k],
            ]];
            [rowView addSubview:tile];
            [tiles addObject:tile];
            [labels addObject:lbl];
            x += w + gap;
        }
        [allRows addObject:rowView];
        [allTiles addObject:tiles];
        [allLabels addObject:labels];
    }
    _rowTiles = allTiles;
    _rowLabels = allLabels;

    NSStackView *grid = [NSStackView stackViewWithViews:allRows];
    grid.orientation = NSUserInterfaceLayoutOrientationVertical;
    grid.alignment = NSLayoutAttributeLeading;
    grid.spacing = gap;
    grid.translatesAutoresizingMaskIntoConstraints = NO;
    for (NSView *rv in allRows) [rv.widthAnchor constraintEqualToConstant:innerW].active = YES;

    // Bottom controller hint bar
    NSTextField *modHint = nil;
    NSStackView *hints = [NSStackView stackViewWithViews:@[
        osk_hint_item(symbols[@"A"], @"a.circle", @"Select", k, nil),
        osk_hint_item(symbols[@"B"], @"b.circle", @"Delete", k, nil),
        osk_hint_item(symbols[@"X"], @"x.circle", @"Space", k, nil),
        osk_hint_item(symbols[@"Y"], @"y.circle", @"Shift", k, &modHint),
        osk_hint_item(symbols[@"L"], @"l.rectangle.roundedbottom", @"Caret", k, nil),
        osk_hint_item(symbols[@"-"], @"minus.circle", @"Lang", k, nil),
        osk_hint_item(symbols[@"+"], @"plus.circle", @"OK", k, nil),
    ]];
    _hintModLabel = modHint;
    hints.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    hints.spacing = 15 * k;
    hints.translatesAutoresizingMaskIntoConstraints = NO;

    NSStackView *body = [NSStackView stackViewWithViews:@[header, _infoLabel, inputBox, grid, hints]];
    body.orientation = NSUserInterfaceLayoutOrientationVertical;
    body.alignment = NSLayoutAttributeLeading;
    body.spacing = 10 * k;
    [body setCustomSpacing:14 * k afterView:inputBox];
    [body setCustomSpacing:14 * k afterView:grid];
    body.translatesAutoresizingMaskIntoConstraints = NO;

    [_card addSubview:body];
    [NSLayoutConstraint activateConstraints:@[
        [_card.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [_card.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [_card.widthAnchor constraintEqualToConstant:cardW],
        [body.topAnchor constraintEqualToAnchor:_card.topAnchor constant:pad],
        [body.bottomAnchor constraintEqualToAnchor:_card.bottomAnchor constant:-pad],
        [body.leadingAnchor constraintEqualToAnchor:_card.leadingAnchor constant:pad],
        [body.trailingAnchor constraintEqualToAnchor:_card.trailingAnchor constant:-pad],
        [header.widthAnchor constraintEqualToConstant:innerW],
        [_infoLabel.widthAnchor constraintEqualToConstant:innerW],
        [inputBox.widthAnchor constraintEqualToConstant:innerW],
        [grid.widthAnchor constraintEqualToConstant:innerW],
        [hints.centerXAnchor constraintEqualToAnchor:body.centerXAnchor],
    ]];

    self.accessibilityElement = YES;
    self.accessibilityRole = NSAccessibilityGroupRole;
    self.accessibilityLabel = title.length ? title : @"On-screen keyboard";
    return self;
}

- (void)mouseDown:(NSEvent *)e {
    if (!self.onKeyClick) return;
    NSPoint p = [self convertPoint:e.locationInWindow fromView:nil];
    for (int r = 0; r < OSK_ROWS; r++) {
        NSArray<NSView *> *tiles = _rowTiles[(NSUInteger)r];
        for (int c = 0; c < (int)tiles.count; c++) {
            NSView *tile = tiles[(NSUInteger)c];
            NSPoint tp = [tile convertPoint:p fromView:self];
            if (NSPointInRect(tp, tile.bounds)) {
                self.onKeyClick(r, c);
                return;
            }
        }
    }
}

- (void)updateWithState:(swkbd_osk *)osk {
    // Render real caret at osk->caret
    size_t tlen = strlen(osk->text);
    int caret = osk->caret;
    if (caret < 0) caret = 0;
    if ((size_t)caret > tlen) caret = (int)tlen;
    NSString *before = [[NSString alloc] initWithBytes:osk->text length:(NSUInteger)caret encoding:NSUTF8StringEncoding] ?: @"";
    NSString *after = [[NSString alloc] initWithBytes:osk->text + caret length:tlen - (NSUInteger)caret encoding:NSUTF8StringEncoding] ?: @"";

    NSMutableAttributedString *attr = [[NSMutableAttributedString alloc] init];
    NSDictionary *textAttrs = @{
        NSFontAttributeName: [NSFont systemFontOfSize:26 * _scale weight:NSFontWeightSemibold],
        NSForegroundColorAttributeName: NSColor.whiteColor,
    };
    NSDictionary *caretAttrs = @{
        NSFontAttributeName: [NSFont systemFontOfSize:26 * _scale weight:NSFontWeightBold],
        NSForegroundColorAttributeName: HQ_CREAM,
    };
    [attr appendAttributedString:[[NSAttributedString alloc] initWithString:before attributes:textAttrs]];
    [attr appendAttributedString:[[NSAttributedString alloc] initWithString:@"|" attributes:caretAttrs]];
    [attr appendAttributedString:[[NSAttributedString alloc] initWithString:after attributes:textAttrs]];
    _inputLabel.attributedStringValue = attr;

    // Count + Min/Max status pill
    int len = osk_utf16_len(osk->text);
    if (osk->max_chars > 0) _countLabel.stringValue = [NSString stringWithFormat:@"%d / %d", len, osk->max_chars];
    else _countLabel.stringValue = [NSString stringWithFormat:@"%d", len];

    BOOL underMin = (osk->min_chars > 0 && len < osk->min_chars);
    BOOL atMax = (osk->max_chars > 0 && len >= osk->max_chars);
    if (underMin) _statusLabel.stringValue = [NSString stringWithFormat:@"Min %d chars", osk->min_chars];
    else if (atMax && osk->blocked_hint) _statusLabel.stringValue = @"Max reached";
    else _statusLabel.stringValue = @"";
    _countLabel.textColor = underMin ? hq_color(1.0, 0.72, 0.42, 0.95) : [NSColor colorWithWhite:1 alpha:0.55];

    const osk_row *rows = osk_rows(osk->layout);
    int relabel = (_shownLayout != osk->layout);
    _shownLayout = osk->layout;
    if (relabel) {
        _badgeLabel.stringValue = @(osk_layout_name(osk->layout));
        _hintModLabel.stringValue = (osk->layout == OSK_LAYOUT_HIRA || osk->layout == OSK_LAYOUT_KATA)
            ? @"\xE3\x82\x9B\xE3\x82\x9C\xE5\xB0\x8F"
            : (osk->layout == OSK_LAYOUT_SYM ? @"ABC" : @"Shift");
    }

    int canOk = osk_can_confirm(osk);
    int canKana = osk_can_mod_kana(osk);
    int isEn = (osk->layout == OSK_LAYOUT_EN_LOWER || osk->layout == OSK_LAYOUT_EN_UPPER);
    int isKana = (osk->layout == OSK_LAYOUT_HIRA || osk->layout == OSK_LAYOUT_KATA);

    for (int r = 0; r < OSK_ROWS; r++) {
        for (int c = 0; c < rows[r].count; c++) {
            const osk_key *k = &rows[r].keys[c];
            NSView *tile = _rowTiles[(NSUInteger)r][(NSUInteger)c];
            NSTextField *lbl = _rowLabels[(NSUInteger)r][(NSUInteger)c];
            if (relabel) lbl.stringValue = @(k->label);
            if (k->kind == OSK_KEY_MOD && isEn) {
                if (osk->shift == OSK_SHIFT_LOCK) lbl.stringValue = @"CAPS";
                else if (osk->shift == OSK_SHIFT_ONCE) lbl.stringValue = @"SHIFT";
                else lbl.stringValue = @"Shift";
            }

            int focused = (r == osk->row && c == osk->col);
            tile.layer.borderWidth = focused ? 2.0 * _scale : 0.0;
            tile.layer.borderColor = focused ? NSColor.whiteColor.CGColor : NSColor.clearColor.CGColor;

            if (focused) {
                tile.layer.backgroundColor = HQ_CREAM.CGColor;
                lbl.textColor = HQ_BACKGROUND;
            } else if (k->kind == OSK_KEY_OK) {
                tile.layer.backgroundColor = canOk ? hq_color(0.24, 0.48, 0.34, 1).CGColor : hq_color(0.16, 0.16, 0.18, 1).CGColor;
                lbl.textColor = canOk ? NSColor.whiteColor : [NSColor colorWithWhite:1 alpha:0.35];
            } else if (k->kind == OSK_KEY_MOD && isEn && osk->shift != OSK_SHIFT_OFF) {
                tile.layer.backgroundColor = (osk->shift == OSK_SHIFT_LOCK)
                    ? hq_color(0.32, 0.44, 0.62, 1).CGColor
                    : hq_color(0.26, 0.32, 0.44, 1).CGColor;
                lbl.textColor = NSColor.whiteColor;
            } else if (k->kind == OSK_KEY_MOD && isKana) {
                tile.layer.backgroundColor = canKana ? hq_color(0.26, 0.38, 0.50, 1).CGColor : hq_color(0.16, 0.16, 0.18, 1).CGColor;
                lbl.textColor = canKana ? NSColor.whiteColor : [NSColor colorWithWhite:1 alpha:0.35];
            } else if (k->kind != OSK_KEY_TEXT) {
                tile.layer.backgroundColor = hq_color(0.22, 0.22, 0.26, 1).CGColor;
                lbl.textColor = [NSColor colorWithWhite:1 alpha:0.90];
            } else {
                tile.layer.backgroundColor = hq_color(0.16, 0.16, 0.18, 1).CGColor;
                lbl.textColor = NSColor.whiteColor;
            }
        }
    }

    if (osk->flash_row >= 0 && osk->flash_row < OSK_ROWS && osk->flash_col >= 0 && osk->flash_col < rows[osk->flash_row].count) {
        osk_pulse_tile(_rowTiles[(NSUInteger)osk->flash_row][(NSUInteger)osk->flash_col]);
        osk->flash_row = -1;
        osk->flash_col = -1;
    }

    if (osk->events) {
        osk_play_sound(osk->events);
        osk->events = OSK_EV_NONE;
    }
}

@end
