// Virtual gamepad (Nintendo button positions), physical controllers and keyboards (GameController), handed to the host through dm_input_set and dm_pad_set_player (hle_hid.c, bit layout in dm_input.h).
//   One unified virtual gamepad layout (Pro Controller style), plus Tap mode in handheld mode, configured in the in-game menu (GameMenu.swift); choices are kept in NSUserDefaults (each game is its own app, so per game); the first launch starts in Tap when the game profile sets pad_layout touch (DM_GAME_PAD_LAYOUT == 2).
//   The menu button starts at the top centre and can be dragged within the safe area (saved per game; dropping near top centre snaps back to default). DM_MENU_BUTTON selects its idle behaviour (startup-only):
//     dim (default) dims to 25% after three idle seconds and brightens when touched; fade hides to 0% after three idle seconds until any touch reveals it (without opening the menu); off hides it completely.
//   Tap (touch): no control but the menu button, every other touch goes to the game's local touch viewport; offered only while the game is in handheld mode, the only one in which it reads the touch screen (Balatro, played by touch).
//   Virtual gamepad: top corners ZL above L (one column), ZR above R likewise, teardrops with the tip toward the screen corner; − and + side by side at the top centre; L3 / R3 (small round keys in the top row, inward of ZL / ZR);
//     the left stick in the bottom-left corner (fixed ring, tilt measured from the ring centre, small dead zone), the D-pad inward of and below the left stick (8-way; when the left stick is hidden in Touch controls, the D-pad moves into the bottom-left thumb spot and expands to match the left stick's size),
//     the A (right) B (bottom) X (top) Y (left) diamond in the bottom-right corner (sliding a finger between keys switches keys), and a right stick that is not drawn (a touch landing in the right third of the screen on no control holds it: centred where it lands, the centre dragged along once the finger passes the stick radius).
//     Left stick, D-pad, Right stick and L3 / R3 are all on by default and individually toggleable in the in-game Touch controls menu.
//   A standing phone (a portrait split) lays the unified gamepad out in two rows instead: the left stick and the ABXY diamond in the upper row, the D-pad and the drawn right stick in the lower one, each in its own column, at 50 % and 80 % of the band.
//     Its keys are a quarter larger than the overlay's and its D-pad reaches as far as the diamond's keys, so the two rows read as one size.
//   Touch-down ownership: the menu button where it is nearer than a locked key (a view of its own, DmMenuButton), locked keys next (shoulders, − / +, L3 / R3), then whichever of the diamond, the D-pad and the left stick has the smallest distance / grab radius (the left stick's grab circle borders the D-pad),
//     then the right stick for a touch in the right third.
#import <UIKit/UIKit.h>
#import <GameController/GameController.h>
#import <CoreMotion/CoreMotion.h>
#import <CoreText/CoreText.h>
#include <pthread.h>
#include "dm.h"
#include "dm_input.h"
#include "stick_deadzone.h"
#include "front.h"
#include "game_profile.h"
#include "haptics_apple.h"
#include "motion_apple.h"
#include "motion_fusion.h"
#include "pad_apple.h"
#include "pad_slots.h"
#include "ctrl_prompt.h"
#include "pad_switch2_apple.h"
#include <stdatomic.h>
#import "DmLayout.h"
#import "DmGameMenu.h"

enum { B_A = 0, B_B, B_X, B_Y, B_LS, B_RS, B_L, B_R, B_ZL, B_ZR, B_PLUS, B_MINUS, B_LEFT, B_UP, B_RIGHT, B_DOWN, B_N };
enum { C_NONE = 0, C_STICK, C_DPAD, C_FACE, C_BTN, C_GAME };   // which control a touch holds; C_GAME: none, the touch goes to the game's touch screen (finger slot << 8)

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_touch_btn, g_shake_btn, g_kbd_btn;
static int g_kbd_w, g_kbd_a, g_kbd_s, g_kbd_d;
static int g_kbd_rl, g_kbd_ru, g_kbd_rr, g_kbd_rd;   // arrow keys pressed with Shift held: right stick (released as right stick regardless of Shift state)
static int32_t g_touch_lx, g_touch_ly, g_touch_rx, g_touch_ry;
static int32_t axis_pick(int32_t a, int32_t b) { return abs(b) > abs(a) ? b : a; }
static void publish(void) {   // touch gamepad, physical keyboard and shake; the host ORs them with player 1's controller and takes whichever stick is deflected more (hle_hid.c)
    pthread_mutex_lock(&g_mu);
    int32_t klx = (g_kbd_d - g_kbd_a) * DM_STICK_MAX, kly = (g_kbd_w - g_kbd_s) * DM_STICK_MAX;
    int32_t krx = (g_kbd_rr - g_kbd_rl) * DM_STICK_MAX, kry = (g_kbd_ru - g_kbd_rd) * DM_STICK_MAX;
    dm_input_set(g_touch_btn | g_shake_btn | g_kbd_btn,
                 axis_pick(g_touch_lx, klx), axis_pick(g_touch_ly, kly),
                 axis_pick(g_touch_rx, krx), axis_pick(g_touch_ry, kry));
    pthread_mutex_unlock(&g_mu);
}

// ---- Physical keyboard (GCKeyboard, Mac key map from front_mac.m) ----
static uint64_t kbd_button(GCKeyCode code) {
    if (code == GCKeyCodeKeyJ) return DM_BTN_A;
    if (code == GCKeyCodeKeyK) return DM_BTN_B;
    if (code == GCKeyCodeKeyU) return DM_BTN_X;
    if (code == GCKeyCodeKeyI) return DM_BTN_Y;
    if (code == GCKeyCodeKeyF) return DM_BTN_LS;
    if (code == GCKeyCodeKeyG) return DM_BTN_RS;
    if (code == GCKeyCodeKeyQ) return DM_BTN_L;
    if (code == GCKeyCodeKeyE) return DM_BTN_R;
    if (code == GCKeyCodeKeyZ) return DM_BTN_ZL;
    if (code == GCKeyCodeKeyC) return DM_BTN_ZR;
    if (code == GCKeyCodeReturnOrEnter) return DM_BTN_PLUS;
    if (code == GCKeyCodeTab) return DM_BTN_MINUS;
    if (code == GCKeyCodeLeftArrow) return DM_BTN_LEFT;
    if (code == GCKeyCodeUpArrow) return DM_BTN_UP;
    if (code == GCKeyCodeRightArrow) return DM_BTN_RIGHT;
    if (code == GCKeyCodeDownArrow) return DM_BTN_DOWN;
    if (code == GCKeyCodeOpenBracket) return DM_BTN_RSL;
    if (code == GCKeyCodeCloseBracket) return DM_BTN_RSR;
    if (code == GCKeyCodeSpacebar) return DM_BTN_SHAKE;
    return 0;
}
static int *kbd_rstick_axis(GCKeyCode code) {
    if (code == GCKeyCodeLeftArrow) return &g_kbd_rl;
    if (code == GCKeyCodeUpArrow) return &g_kbd_ru;
    if (code == GCKeyCodeRightArrow) return &g_kbd_rr;
    if (code == GCKeyCodeDownArrow) return &g_kbd_rd;
    return NULL;
}
static void kbd_key(GCKeyCode code, BOOL pressed, BOOL shift) {
    int down = pressed ? 1 : 0;
    uint64_t button = kbd_button(code);
    int *rs = kbd_rstick_axis(code);
    pthread_mutex_lock(&g_mu);
    if (code == GCKeyCodeKeyW) g_kbd_w = down;
    else if (code == GCKeyCodeKeyA) g_kbd_a = down;
    else if (code == GCKeyCodeKeyS) g_kbd_s = down;
    else if (code == GCKeyCodeKeyD) g_kbd_d = down;
    else if (rs) {
        // Shift + arrow drives the right stick; releasing an arrow clears both right stick and D-pad so modifier transitions never leave either stuck.
        if (down && shift) { *rs = 1; g_kbd_btn &= ~button; }
        else if (down) { *rs = 0; g_kbd_btn |= button; }
        else { *rs = 0; g_kbd_btn &= ~button; }
    } else if (button) {
        g_kbd_btn = down ? (g_kbd_btn | button) : (g_kbd_btn & ~button);
    } else {
        pthread_mutex_unlock(&g_mu);
        return;
    }
    pthread_mutex_unlock(&g_mu);
    publish();
}
static BOOL kbd_clear_locked(void) {
    BOOL had = g_kbd_btn || g_kbd_w || g_kbd_a || g_kbd_s || g_kbd_d || g_kbd_rl || g_kbd_ru || g_kbd_rr || g_kbd_rd;
    g_kbd_btn = 0;
    g_kbd_w = g_kbd_a = g_kbd_s = g_kbd_d = 0;
    g_kbd_rl = g_kbd_ru = g_kbd_rr = g_kbd_rd = 0;
    return had;
}
static void kbd_reset(void) {
    pthread_mutex_lock(&g_mu);
    BOOL had = kbd_clear_locked();
    pthread_mutex_unlock(&g_mu);
    if (had) publish();
}

// ---- Shaking the phone ----
// The accelerometer at 60 Hz (no gyroscope, no permission prompt): gravity is followed by a slow low-pass (about 0.8 s), and a sample whose acceleration beyond it exceeds DM_SHAKE_G
// (1.5 G by default; Documents/env.txt overrides) is a hit. The controller is shaken until 120 ms after the last hit: a flick is one shake (the host finishes it as a whole cycle)
// and shaking on keeps it going. Holding the phone and pressing the screen stays far below the threshold. Each detected shake is logged with its peak
static CMMotionManager *g_motion;
static void motion_start(void) {
    if (g_motion) return;
    g_motion = [CMMotionManager new];
    if (!g_motion.accelerometerAvailable) { LOG("front end: no accelerometer, shaking the phone does nothing"); return; }
    const char *e = getenv("DM_SHAKE_G"); double thr = e && atof(e) > 0 ? atof(e) : 1.5;
    LOG("front end: shaking the phone shakes the controller (threshold %.2f G)", thr);
    g_motion.accelerometerUpdateInterval = 1.0 / 60;
    NSOperationQueue *q = [NSOperationQueue new]; q.maxConcurrentOperationCount = 1;
    __block double gx = 0, gy = 0, gz = 0, last = -1, peak = 0; __block BOOL init = NO;
    [g_motion startAccelerometerUpdatesToQueue:q withHandler:^(CMAccelerometerData *d, NSError *err) {
        (void)err; if (!d) return;
        CMAcceleration a = d.acceleration;
        if (!init) { gx = a.x; gy = a.y; gz = a.z; init = YES; }
        double dx = a.x - gx, dy = a.y - gy, dz = a.z - gz, g = sqrt(dx * dx + dy * dy + dz * dz);
        gx += (a.x - gx) * 0.02; gy += (a.y - gy) * 0.02; gz += (a.z - gz) * 0.02;
        if (g > thr) { if (last < 0) peak = 0; last = d.timestamp; peak = fmax(peak, g); }
        BOOL on = last >= 0 && d.timestamp - last < 0.12;
        if (!on && last >= 0) { LOG("front end: phone shaken (peak %.1f G)", peak); last = -1; }
        uint64_t want = on ? DM_BTN_SHAKE : 0;
        pthread_mutex_lock(&g_mu); BOOL changed = g_shake_btn != want; g_shake_btn = want; pthread_mutex_unlock(&g_mu);
        if (changed) publish();
    }];
}

// ---- The phone's gyro ----
// A controller mounted on the phone (Backbone One, Razer Kishi, GameSir G8) has no motion sensors of its own: the phone in the middle is the console, as a Switch in handheld.
// So the phone's device motion (gyro + accelerometer, CoreMotion's fused gravity and user acceleration, 100 Hz, no permission prompt) drives player 1's six-axis sensor, turned
// into the Switch frame for the screen's orientation (motion_phone_to_switch, motion_fusion.h): x to the right of the picture, y to its top, z toward the player.
// The host keeps phone and controller orientations separately, choosing fresh controller data in auto mode and the phone alone in forced mode.
// DM_PHONE_MOTION: auto (default) while no controller supplies fresh gyro data (a DualSense held apart from the phone uses its own, motion_apple.h), 1 always, 0 never.
// DM_MOTION=0 (all live motion off; the NSP script's --no-motion builds it in) never starts device motion.
// Which frame the samples come in: on iOS 27 and later the pad view (full screen, over the picture) is the motion body (CMMotionManager.deviceMotionBody), so Core Motion delivers
// them in that view's frame for whichever display shows it and however it is turned: x to the right of the picture, y to its top, z toward the player, the Switch frame as it is.
// Before that they come in the hardware frame, turned here by the interface orientation, which holds only where the hardware frame is the screen's portrait frame: not on iPhone
// Duo's inner display, whose picture is a quarter turn from it (up / down and left / right swapped, GitHub issue #569). Open: while the scene is not full screen (Split View on the
// inner display) Core Motion falls back to the hardware frame without saying so, and the samples are then taken as the view's frame
static _Atomic int g_iface_orient = 3;      // UIInterfaceOrientation, updated on layout
static BOOL g_motion_body;                  // samples in the body's frame (iOS 27+)
static void phone_motion_start(UIView *body) {
    const char *e = getenv("DM_MOTION");
    if (e && !atoi(e)) { LOG("front end: motion is off (DM_MOTION=0), the phone's gyro is not used"); return; }
    e = getenv("DM_PHONE_MOTION"); int mode = !e || !strcmp(e, "auto") ? -1 : atoi(e);
    if (!mode) { LOG("front end: the phone's gyro is off (DM_PHONE_MOTION=0)"); return; }
    if (!g_motion.deviceMotionAvailable) { LOG("front end: no device motion, the phone's gyro is not used"); return; }
    LOG("front end: the phone's gyro drives the controller's six-axis sensor %s", mode < 0 ? "while no controller supplies fresh motion" : "always (DM_PHONE_MOTION=1)");
    g_motion.deviceMotionUpdateInterval = 1.0 / 100;
    if (@available(iOS 27.0, *)) { g_motion.deviceMotionBody = body; g_motion_body = YES; LOG("front end: the phone's motion comes in the pad view's frame (deviceMotionBody)"); }
    NSOperationQueue *q = [NSOperationQueue new]; q.maxConcurrentOperationCount = 1;
    [g_motion startDeviceMotionUpdatesToQueue:q withHandler:^(CMDeviceMotion *d, NSError *err) {
        (void)err; if (!d) return;
        float a[3] = {(float)(d.gravity.x + d.userAcceleration.x), (float)(d.gravity.y + d.userAcceleration.y), (float)(d.gravity.z + d.userAcceleration.z)};
        float w[3] = {(float)d.rotationRate.x, (float)d.rotationRate.y, (float)d.rotationRate.z}, as[3], ws[3];
        int o = g_motion_body ? 1 : atomic_load(&g_iface_orient);   // the body's frame is already the picture's: the portrait map, which leaves it as it is
        motion_phone_to_switch(o, a, as); motion_phone_to_switch(o, w, ws);
        dm_motion_set_switch(0, as, ws);
    }];
}

// ---- Layout constants (in u; x measured from the outer edge, the right half mirrors) ----
static const CGFloat
    K_ZL_X = 44, K_ZL_Y = 40, K_ZL_R = 26,          // ZL / ZR: centre from the outer edge and the top, radius
    K_L_X = 44, K_L_Y = 108, K_L_R = 24,            // L / R: same column as ZL / ZR
    K_DROP_TIP = 1.45,                              // teardrop tip distance from the centre (times the radius)
    K_CORNER_IN = 0.5,                              // how far the bottom-corner controls reach into the side safe-area inset (in landscape there is only the rounded screen corner there; the Dynamic Island is mid-edge)
    K_FACE_X = 81, K_PAD_Y = 82,                    // diamond centre from the outer edge; diamond and stick centre from the bottom (B's lower edge about 5 above it)
    K_FACE_GAP = 50, K_FACE_R = 27,                 // diamond: key distance from the centre, key radius
    K_PILL_DX = 52, K_PILL_Y = 22, K_PILL_W = 50, K_PILL_H = 28,   // − / +: centre from the screen's midline (the middle goes to the layout button) and from the top, size
    K_MENU_R = 15,                                  // menu button: top centre, level with − / +; it takes a touch within 1.6 times this (at least 22 points, half of a 44-point target)
    K_STICK_X = 81, K_STICK_R = 77, K_KNOB_R = 30,  // left stick: mirrors the diamond, the ring as large as the whole diamond (key distance + key radius), the knob a little larger than a diamond key
    K_STICK_GRAB = 1.4,                             // how near the ring centre a touch-down grabs a stick (times the ring radius)
    K_FULL = 0.8,                                   // full tilt at this fraction of the ring radius (the knob still travels to the ring edge)
    K_DEAD = 0.1,                                   // stick dead zone (times the ring radius)
    // D-pad, right stick and the stick clicks (each toggleable in the Touch controls menu)
    K_LOW_X = 231, K_LOW_Y = 64,                    // D-pad centre from the outer edge and the bottom (inward of and below the left stick, as on a Pro Controller)
    K_DPAD_R = 48, K_ARM_W = 17, K_ARM_IN = 11,     // D-pad: arm outer edge from the centre, half-width, tip from the centre
    K_DPAD_GRAB = 1.3,                              // D-pad grab radius (times the outer edge)
    K_RSTICK_R = 60,                                // right stick (not drawn): radius around its centre, the touch-down point
    K_RSWIPE = 1.0 / 3,                             // right stick area: this fraction of the screen width from the right edge (not in u)
    // A standing phone's band: two rows of controls whose sizes and unit are DmLayout.h's (dm_pad_portrait_sizes, dm_pad_portrait_unit), one generation each
    K_SPLIT_SCALE = DM_PAD_SPLIT_SCALE,             // the portrait keys are a quarter larger than the overlay's: a standing phone's band is a third of the screen
    K_TOP_LIFT = 5,                                 // this profile's top row sits this far higher than its margins give it (a device): the shoulders,
                                                    // the stick clicks, the pills, the menu gear and the frame-rate counter under it, standing or lying down
    K_CLICK_X = 102, K_CLICK_R = 17;                // L3 / R3: centre from the outer edge (level with ZL / ZR), radius
static const NSTimeInterval K_MENU_SHOWN = 3;       // seconds at full opacity before dimming / auto-hiding
static const CGFloat K_MENU_IDLE_ALPHA = 0.25;      // idle opacity in Dimmed mode
typedef NS_ENUM(NSInteger, DmMenuMode) { DmMenuModeDim = 0, DmMenuModeFade = 1, DmMenuModeOff = 2 };
static const int k_btns[] = {B_ZL, B_L, B_ZR, B_R, B_MINUS, B_PLUS, B_LS, B_RS};   // keys locked at touch-down
static NSString *const k_layout_key = @"DmPadLayout";   // NSUserDefaults: 2 = Tap, any other value = touch gamepad (keeps earlier 0/1 saves compatible)
static NSString *const k_swap_face_key = @"DmPadSwapFace";   // NSUserDefaults: YES swaps A/B and X/Y on the touch diamond
static NSString *const k_show_key = @"DmPadShow";            // NSUserDefaults: 4 ints [ls, dpad, rs, l3r3], 1 = shown (default), 0 = hidden
static NSString *const k_scale_key = @"DmPadScale";          // NSUserDefaults: 80, 100 (absent), or 120 (percent)
static NSString *const k_opacity_key = @"DmPadOpacity";      // NSUserDefaults: 25, 50, 75, or 100 (absent) (percent)
enum { P_LSTICK = 0, P_DPAD, P_RSTICK, P_L3R3, P_N };        // toggleable touch controls (all on by default)
static NSString *const k_menu_position_key = @"DmMenuPosition";
int dm_opmode(void);   // hle_oe.c: 0 = handheld

@interface DmGamepad : UIView
- (void)arrange:(DmLayout)layout;
- (BOOL)menuTakes:(CGPoint)p;
- (void)menuOpen:(BOOL)open;
- (BOOL)menuRevealedBy:(UIEvent *)e;
- (BOOL)controllerConnected;
@end
// The menu button: a UIButton whose menu is the in-game menu (UIKit draws it and takes the touches while it is open). Its hit circle is larger than the drawn one, and a key nearer
// to the touch wins (− / + sit beside it), so it asks the pad
@interface DmMenuButton : UIButton
@end
@implementation DmMenuButton
- (BOOL)pointInside:(CGPoint)p withEvent:(UIEvent *)e { DmGamepad *pad = (DmGamepad *)self.superview; return ![pad menuRevealedBy:e] && [pad menuTakes:[self convertPoint:p toView:pad]]; }
// Keep the gear visible while its menu is presented (UIControl's context menu delegate methods).
- (void)contextMenuInteraction:(UIContextMenuInteraction *)i willDisplayMenuForConfiguration:(UIContextMenuConfiguration *)c animator:(id<UIContextMenuInteractionAnimating>)a {
    [super contextMenuInteraction:i willDisplayMenuForConfiguration:c animator:a]; [(DmGamepad *)self.superview menuOpen:YES];
}
- (void)contextMenuInteraction:(UIContextMenuInteraction *)i willEndForConfiguration:(UIContextMenuConfiguration *)c animator:(id<UIContextMenuInteractionAnimating>)a {
    [super contextMenuInteraction:i willEndForConfiguration:c animator:a]; [(DmGamepad *)self.superview menuOpen:NO];
}
@end
static __weak DmGamepad *g_view;
static __weak DmGamepad *g_kbd_owner;
static void pads_start(void);   // Physical controllers, below
static int cp_handle_key(GCKeyCode code, BOOL pressed);   // Controller applet prompt, below

@implementation DmGamepad {
    NSMapTable<UITouch *, NSNumber *> *_owner;     // touch → control (with the key for C_BTN or the stick for C_STICK, << 8)
    UITouch *_stick[2]; CGPoint _stickNow[2];      // the touch holding each stick and where it is now (0 left, 1 right)
    CGPoint _rCentre;                              // the right stick's centre: where its touch landed, dragged along past K_RSTICK_R
    uint64_t _faceBits, _dpadBits, _btnBits;
    NSMapTable<UITouch *, NSNumber *> *_faceOf;    // which keys each touch on the diamond currently holds
    CAShapeLayer *_key[B_N]; CATextLayer *_label[B_N];   // one layer per key
    CAShapeLayer *_ring, *_knob, *_rring, *_rknob;   // the sticks; the right one is drawn only where the geometry gives it a place (a standing phone)
    DmMenuButton *_menu;                           // opens the in-game menu (GameMenu.swift)
    DmMenuMode _menuMode;                          // DM_MENU_BUTTON: dim (25% idle), fade (0% until touch), off (hidden)
    BOOL _menuIsOpen, _menuDragging;               // keep the gear visible while it or its menu is in use
    NSTimeInterval _menuRevealedAt;                // timestamp of the touch event that revealed an auto-hidden gear: that touch does not open it
    CGPoint _menuPosition;                         // saved fractions [0, 1] of the safe travel area, independent of drag preview
    BOOL _menuMoved;
    BOOL _ignoreSaved;                           // DM_SAVED_CHOICES=0: start from defaults and leave saved touch preferences alone
    UIImpactFeedbackGenerator *_touchFeedback;       // one short feedback per touch-control press edge
    unsigned _hapticSticks;
    BOOL _stickShown;                              // the left stick was held at the last refresh
    BOOL _tap;                                     // Tap mode (no controls, every touch to the game)
    BOOL _swapFace;                                // A/B and X/Y swapped on the touch diamond
    BOOL _hidden[P_N];                             // hidden touch controls (all shown by default)
    int _padScale, _padOpacity;                    // controls size (80/100/120 %) and opacity (25/50/75/100 %)
    CALayer *_controls;                            // holds every control layer: hidden while a physical controller or keyboard is connected (the view itself stays, for game touches)
    BOOL _padOff;                                  // a physical controller or keyboard is connected: every touch goes to the game
    BOOL _padConnected;                            // a physical controller is connected (GameController or Switch 2 Bluetooth)
    GCKeyboard *_keyboard;                         // coalesced physical keyboard (GameController)
    NSHashTable<id> *_textEditing;                 // active UITextField / UITextView editors; weak so a deallocated field never sticks editing on
    DmLayout _layout;
    UITouch *_game[16];                            // touches on the game's touch screen by finger slot
}

static UIColor *k_idle, *k_on, *k_line, *k_ringFill, *k_text, *k_textOn;
static UIColor *_cIdle, *_cOn, *_cLine, *_cRingFill, *_cText, *_cTextOn;
static CAShapeLayer *shape(CALayer *parent) {
    CAShapeLayer *l = [CAShapeLayer layer];
    l.fillColor = k_idle.CGColor; l.strokeColor = k_line.CGColor; l.lineWidth = 1.5;
    l.shadowColor = UIColor.blackColor.CGColor; l.shadowOpacity = 0.2; l.shadowRadius = 3; l.shadowOffset = CGSizeMake(0, 1);
    [parent addSublayer:l]; return l;
}
static CATextLayer *label(CALayer *parent, NSString *s) {
    CATextLayer *t = [CATextLayer layer];
    t.string = s; t.alignmentMode = kCAAlignmentCenter; t.foregroundColor = k_text.CGColor;
    [parent addSublayer:t]; return t;
}
static BOOL isExactInt(id value, int *out) {
    if (![value isKindOfClass:NSNumber.class] || CFGetTypeID((__bridge CFTypeRef)value) == CFBooleanGetTypeID()) return NO;
    double d = [value doubleValue];
    if (!isfinite(d) || d != trunc(d) || d < INT_MIN || d > INT_MAX) return NO;
    *out = (int)d;
    return YES;
}
static BOOL validScale(int pct) { return pct == 80 || pct == 100 || pct == 120; }
static BOOL validOpacity(int pct) { return pct == 25 || pct == 50 || pct == 75 || pct == 100; }
static BOOL parseMenuPosition(NSString *value, CGPoint *out) {
    if (!value.length) return NO;
    double x = 0, y = 0; char extra = 0;
    if (sscanf(value.UTF8String, "{%lf, %lf}%c", &x, &y, &extra) != 2) return NO;
    if (!isfinite(x) || !isfinite(y) || x < 0 || x > 1 || y < 0 || y > 1) return NO;
    *out = CGPointMake(x, y);
    return YES;
}

- (instancetype)initWithFrame:(CGRect)f {
    if ((self = [super initWithFrame:f])) {
        _layout = dm_layout(self.bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);   // until the front end arranges it
        [self registerForTraitChanges:@[UITraitDisplayScale.class] withHandler:^(id<UITraitEnvironment> environment, UITraitCollection *previous) {
            [(UIView *)environment setNeedsLayout];
        }];
        self.multipleTouchEnabled = YES; self.opaque = NO; self.backgroundColor = UIColor.clearColor;
        const char *feedback = getenv("DM_TOUCH_HAPTICS");
        if (!feedback || atoi(feedback)) {
            _touchFeedback = [[UIImpactFeedbackGenerator alloc] initWithStyle:UIImpactFeedbackStyleLight];
            [_touchFeedback prepare];
        }
        _owner = [NSMapTable strongToStrongObjectsMapTable]; _faceOf = [NSMapTable strongToStrongObjectsMapTable];
        _textEditing = [NSHashTable weakObjectsHashTable];
        static dispatch_once_t once;
        dispatch_once(&once, ^{
            // each colour carries its own low opacity instead of lowering the whole view's alpha (that would add an off-screen pass for the full-screen layer)
            k_idle = [UIColor colorWithWhite:1 alpha:0.14]; k_on = [UIColor colorWithWhite:1 alpha:0.45]; k_line = [UIColor colorWithWhite:1 alpha:0.38];
            k_ringFill = [UIColor colorWithWhite:1 alpha:0.06]; k_text = [UIColor colorWithWhite:1 alpha:0.6]; k_textOn = [UIColor colorWithWhite:0 alpha:0.7];
        });
        _controls = [CALayer layer]; [self.layer addSublayer:_controls];
        _ring = shape(_controls); _ring.fillColor = k_ringFill.CGColor;
        _knob = shape(_controls);
        CAShapeLayer *in = [CAShapeLayer layer]; in.fillColor = nil; in.strokeColor = k_line.CGColor; in.lineWidth = 1.5;   // inner ring of the knob
        [_knob addSublayer:in];
        _rring = shape(_controls); _rring.fillColor = k_ringFill.CGColor; _rring.name = @"rightStickRing";   // named for the Duo harness, which checks that it shows with the band
        _rknob = shape(_controls);
        CAShapeLayer *rin = [CAShapeLayer layer]; rin.fillColor = nil; rin.strokeColor = k_line.CGColor; rin.lineWidth = 1.5;
        [_rknob addSublayer:rin];
        static NSString *const names[B_N] = {@"A", @"B", @"X", @"Y", @"L3", @"R3", @"L", @"R", @"ZL", @"ZR", @"+", @"−"};
        for (int b = 0; b < B_N; b++) {
            _key[b] = shape(_controls);
            if (names[b]) _label[b] = label(_key[b], names[b]);   // the D-pad arms carry no label
        }
        _menu = [DmMenuButton buttonWithType:UIButtonTypeCustom];
        _menu.backgroundColor = k_idle; _menu.layer.borderColor = k_line.CGColor; _menu.layer.borderWidth = 1.5;
        _menu.layer.shadowColor = UIColor.blackColor.CGColor; _menu.layer.shadowOpacity = 0.2; _menu.layer.shadowRadius = 3; _menu.layer.shadowOffset = CGSizeMake(0, 1);
        _menu.tintColor = k_text; _menu.accessibilityLabel = @"Menu";
        const char *ignoreSaved = getenv("DM_SAVED_CHOICES");
        _ignoreSaved = ignoreSaved && !strcmp(ignoreSaved, "0");
        _padScale = 100; _padOpacity = 100;
        CGPoint savedPos = CGPointZero;
        if (!_ignoreSaved && parseMenuPosition([NSUserDefaults.standardUserDefaults stringForKey:k_menu_position_key], &savedPos)) {
            _menuPosition = savedPos;
            _menuMoved = YES;
        }
        [self loadCustomPrefs];
        _menu.menu = CFBridgingRelease(dm_game_menu()); _menu.showsMenuAsPrimaryAction = YES;
        UIPanGestureRecognizer *pan = [[UIPanGestureRecognizer alloc] initWithTarget:self action:@selector(dragMenu:)];
        pan.maximumNumberOfTouches = 1;
        [_menu addGestureRecognizer:pan];
        __weak DmGamepad *weakSelf = self;
        [_menu addAction:[UIAction actionWithHandler:^(UIAction *a) { (void)a; [weakSelf showMenu]; }] forControlEvents:UIControlEventTouchDown];
        [_menu addAction:[UIAction actionWithHandler:^(UIAction *a) { (void)a; [weakSelf reset]; kbd_reset(); }] forControlEvents:UIControlEventMenuActionTriggered];   // the menu opens: release every key and touch first
        [self addSubview:_menu];
        const char *menuMode = getenv("DM_MENU_BUTTON");
        if (menuMode && !strcmp(menuMode, "off")) _menuMode = DmMenuModeOff;
        else if (menuMode && !strcmp(menuMode, "fade")) _menuMode = DmMenuModeFade;
        else _menuMode = DmMenuModeDim;
        _menu.hidden = _menuMode == DmMenuModeOff;   // read once per start: the gear is the only way into the in-game menu, so that menu does not offer this switch
        [self showMenu];
        // This profile's layout switch is for the run only: it starts from the profile's own pad_layout and never reads a stored choice.
        NSNumber *saved = [NSUserDefaults.standardUserDefaults objectForKey:k_layout_key];
        int l = saved ? (int)saved.integerValue : DM_GAME_PAD_LAYOUT;
        _tap = l == 2 && dm_opmode() == 0;   // Tap only in handheld mode (env.txt's DM_OPMODE may have changed it)
        [self applyOpacity];
        [self applyLayout];
        NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
        [nc addObserver:self selector:@selector(padsChanged:) name:GCControllerDidConnectNotification object:nil];
        [nc addObserver:self selector:@selector(padsChanged:) name:GCControllerDidDisconnectNotification object:nil];
        [nc addObserver:self selector:@selector(keyboardChanged:) name:GCKeyboardDidConnectNotification object:nil];
        [nc addObserver:self selector:@selector(keyboardChanged:) name:GCKeyboardDidDisconnectNotification object:nil];
        [nc addObserver:self selector:@selector(windowResignedKey:) name:UIWindowDidResignKeyNotification object:nil];
        for (NSNotificationName name in @[UITextFieldTextDidBeginEditingNotification, UITextFieldTextDidEndEditingNotification,
                                           UITextViewTextDidBeginEditingNotification, UITextViewTextDidEndEditingNotification])
            [nc addObserver:self selector:@selector(keyboardTextChanged:) name:name object:nil];
        g_view = self;
        pads_start();
        [self padsChanged:nil];
        [self keyboardChanged:nil];
        motion_start();
        phone_motion_start(self);
    }
    return self;
}
- (void)dealloc {
    if (g_kbd_owner == self) {
        _keyboard.keyboardInput.keyChangedHandler = nil;
        g_kbd_owner = nil;
    }
    [NSNotificationCenter.defaultCenter removeObserver:self];
}
- (BOOL)controlShown:(int)c { return c >= 0 && c < P_N && !_hidden[c]; }
- (BOOL)leftStickOn { return !_hidden[P_LSTICK]; }
- (BOOL)dpadOn { return !_hidden[P_DPAD]; }
- (BOOL)rightStickOn { return !_hidden[P_RSTICK]; }
- (BOOL)stickClicksOn { return !_hidden[P_L3R3]; }
- (BOOL)customOffered { return !_padOff && !_tap; }
- (BOOL)swapFace { return _swapFace; }
- (int)padScale { return _padScale; }
- (int)padOpacity { return _padOpacity; }
- (BOOL)customChanged {
    if (_swapFace || _padScale != 100 || _padOpacity != 100) return YES;
    for (int c = 0; c < P_N; c++) if (_hidden[c]) return YES;
    return NO;
}
- (void)loadCustomPrefs {
    if (_ignoreSaved) return;
    NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
    id swap = [d objectForKey:k_swap_face_key];
    if ([swap isKindOfClass:NSNumber.class]) _swapFace = [swap boolValue];
    id sc = [d objectForKey:k_scale_key];
    int sci = 0;
    if (isExactInt(sc, &sci) && validScale(sci)) _padScale = sci;
    id op = [d objectForKey:k_opacity_key];
    int opi = 0;
    if (isExactInt(op, &opi) && validOpacity(opi)) _padOpacity = opi;
    NSArray *show = [d arrayForKey:k_show_key];
    if (show.count == P_N) {
        BOOL h[P_N] = {NO};
        BOOL ok = YES;
        for (int i = 0; i < P_N; i++) {
            int n = 0;
            if (!isExactInt(show[i], &n) || (n != 0 && n != 1)) { ok = NO; break; }
            h[i] = n == 0;
        }
        if (ok) memcpy(_hidden, h, sizeof _hidden);
    }
}
- (void)saveShowPrefs {
    if (_ignoreSaved) return;
    NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
    NSMutableArray *a = [NSMutableArray arrayWithCapacity:P_N];
    BOOL any = NO;
    for (int c = 0; c < P_N; c++) { [a addObject:@(_hidden[c] ? 0 : 1)]; if (_hidden[c]) any = YES; }
    if (any) [d setObject:a forKey:k_show_key]; else [d removeObjectForKey:k_show_key];
}
- (void)applyOpacity {   // scale each leaf layer's colors directly so _controls.opacity stays 1 (no full-screen off-screen compositing pass)
    CGFloat op = _padOpacity / 100.0;
    _cIdle = [UIColor colorWithWhite:1 alpha:0.14 * op];
    _cOn = [UIColor colorWithWhite:1 alpha:0.45 * op];
    _cLine = [UIColor colorWithWhite:1 alpha:0.38 * op];
    _cRingFill = [UIColor colorWithWhite:1 alpha:0.06 * op];
    _cText = [UIColor colorWithWhite:1 alpha:0.6 * op];
    _cTextOn = [UIColor colorWithWhite:0 alpha:0.7 * op];
    float sh = (float)(0.2 * op);
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    _ring.fillColor = _cRingFill.CGColor; _ring.strokeColor = _cLine.CGColor; _ring.shadowOpacity = sh;
    _knob.strokeColor = _cLine.CGColor; _knob.shadowOpacity = sh;
    ((CAShapeLayer *)_knob.sublayers.firstObject).strokeColor = _cLine.CGColor;
    for (int b = 0; b < B_N; b++) { _key[b].strokeColor = _cLine.CGColor; _key[b].shadowOpacity = sh; }
    [CATransaction commit];
    [self refresh];
}
- (void)setSwapFace:(BOOL)on {
    if (_swapFace == on) return;
    [self reset];
    _swapFace = on;
    if (!_ignoreSaved) {
        NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
        if (on) [d setBool:YES forKey:k_swap_face_key]; else [d removeObjectForKey:k_swap_face_key];
    }
    [self setNeedsLayout];
}
- (void)setControl:(int)c shown:(BOOL)on {
    if (c < 0 || c >= P_N) return;
    BOOL hide = !on;
    if (_hidden[c] == hide) return;
    [self reset];
    _hidden[c] = hide;
    [self saveShowPrefs];
    [self applyLayout]; [self setNeedsLayout];
}
- (void)setPadScale:(int)pct {
    if (!validScale(pct) || _padScale == pct) return;
    [self reset];
    _padScale = pct;
    if (!_ignoreSaved) {
        NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
        if (pct == 100) [d removeObjectForKey:k_scale_key]; else [d setInteger:pct forKey:k_scale_key];
    }
    [self setNeedsLayout];
}
- (void)setPadOpacity:(int)pct {
    if (!validOpacity(pct) || _padOpacity == pct) return;
    _padOpacity = pct;
    if (!_ignoreSaved) {
        NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
        if (pct == 100) [d removeObjectForKey:k_opacity_key]; else [d setInteger:pct forKey:k_opacity_key];
    }
    [self applyOpacity];
}
- (void)resetCustomPrefs {
    [self reset];
    _swapFace = NO;
    memset(_hidden, 0, sizeof _hidden);
    _padScale = 100; _padOpacity = 100;
    if (!_ignoreSaved) {
        NSUserDefaults *d = NSUserDefaults.standardUserDefaults;
        for (NSString *k in @[k_swap_face_key, k_show_key, k_scale_key, k_opacity_key]) [d removeObjectForKey:k];
    }
    [self applyOpacity]; [self applyLayout]; [self setNeedsLayout];
}
- (void)applyLayout {   // show / hide controls for Tap mode and per-control toggles
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    for (int b = 0; b < B_N; b++) _key[b].hidden = _tap || (b >= B_LEFT ? !self.dpadOn : (isClick(b) && !self.stickClicksOn));
    _ring.hidden = _knob.hidden = _tap || !self.leftStickOn;
    [CATransaction commit];
}
- (BOOL)tapMode { return _tap; }
- (void)setTapMode:(BOOL)on {   // the in-game menu's pick: release every touch first (no key stays held), save, lay out again
    BOOL want = on && dm_opmode() == 0;
    [self reset];
    _tap = want;
    [NSUserDefaults.standardUserDefaults setObject:@(want ? 2 : 1) forKey:k_layout_key];
    [self applyLayout]; [self setNeedsLayout];
}
- (void)opmodeChanged {   // docked: Tap goes (the game reads no touch screen then), unsaved, so handheld mode at the next start brings it back
    if (!_tap || dm_opmode() == 0) return;
    [self reset]; _tap = NO; [self applyLayout]; [self setNeedsLayout];
}
- (void)willMoveToSuperview:(UIView *)newSuperview {
    [super willMoveToSuperview:newSuperview];
    if (!newSuperview) [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(fadeMenu) object:nil];
}
- (void)showMenu {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(fadeMenu) object:nil];
    if (_menu.hidden) return;
    if (_menu.alpha < 1) [UIView animateWithDuration:0.15 delay:0 options:UIViewAnimationOptionAllowUserInteraction | UIViewAnimationOptionBeginFromCurrentState
                                        animations:^{ self->_menu.alpha = 1; } completion:nil];
    if (!_menuIsOpen && !_menuDragging) [self performSelector:@selector(fadeMenu) withObject:nil afterDelay:K_MENU_SHOWN];
}
- (void)fadeMenu {   // dim to 25% in Dimmed mode; fade to 0% in Auto-hide mode (UIKit hit-testing skips alpha 0)
    if (_menu.hidden || _menuIsOpen || _menuDragging) return;
    CGFloat target = _menuMode == DmMenuModeFade ? 0 : K_MENU_IDLE_ALPHA;
    [UIView animateWithDuration:0.4 delay:0 options:UIViewAnimationOptionAllowUserInteraction | UIViewAnimationOptionBeginFromCurrentState
                     animations:^{ self->_menu.alpha = target; } completion:nil];
}
- (BOOL)menuRevealedBy:(UIEvent *)e { return e && _menuRevealedAt > 0 && e.timestamp == _menuRevealedAt; }
- (void)menuOpen:(BOOL)open { _menuIsOpen = open; if (open) kbd_reset(); [self showMenu]; }
- (void)setTouchFeedback:(BOOL)on {
    if (!on) { _touchFeedback = nil; return; }
    if (!_touchFeedback) { _touchFeedback = [[UIImpactFeedbackGenerator alloc] initWithStyle:UIImpactFeedbackStyleLight]; [_touchFeedback prepare]; }
}

// ---- Layout (points; computed inside the safe area) ----
- (void)arrange:(DmLayout)layout {
    if (CGRectEqualToRect(_layout.controls, layout.controls) && CGRectEqualToRect(_layout.game, layout.game) && _layout.separated == layout.separated && _layout.topSafeOnly == layout.topSafeOnly && _layout.customPicture == layout.customPicture) return;
    [self reset];   // A finger held across a pose change must not leave a key or game touch stuck.
    _layout = layout;
    [self setNeedsLayout];
}
- (CGRect)safe { return CGRectIntersection(_layout.controls, UIEdgeInsetsInsetRect(self.bounds, dm_game_safe_insets(self.bounds, self.safeAreaInsets, _layout.topSafeOnly))); }
- (CGRect)corner { if (_layout.separated) return self.safe; UIEdgeInsets i = self.safeAreaInsets; i.left *= K_CORNER_IN; i.right *= K_CORNER_IN; return UIEdgeInsetsInsetRect(self.bounds, i); }   // the rectangle the bottom-corner controls use
- (CGFloat)u { if (self.spacedPortrait) return self.portraitUnit; CGRect s = self.safe; return MIN(MIN(s.size.height / 430.0, s.size.width / 700.0), 1.3) * (_padScale / 100.0); }   // the standing phone's unit (DmLayout.h); 1 = 430 points tall at 100%
static CGPoint side(CGRect s, int right, CGFloat dx, CGFloat y) { return CGPointMake(right ? CGRectGetMaxX(s) - dx : CGRectGetMinX(s) + dx, y); }
static CGFloat dist(CGPoint a, CGPoint b) { return hypot(a.x - b.x, a.y - b.y); }
// A standing screen's band: the first generation's single row for every device; the later generation's rows are a phone's (`portrait_pad spaced`).
- (BOOL)portraitControls { return _layout.separated && self.bounds.size.height > self.bounds.size.width; }
// The standing phone's pad at its later generation: the keys spaced for their size, the D-pad sized from them
// (DM_GAME_PORTRAIT_PAD, the profile's portrait_pad row). A profile without it keeps the first generation.
static BOOL g_padSpaced = DM_GAME_PORTRAIT_PAD;
// The later generation is a phone's pad (`portrait_pad spaced`): an iPad keeps the first generation's pad in both orientations.
- (BOOL)spaced { return g_padSpaced && UIDevice.currentDevice.userInterfaceIdiom == UIUserInterfaceIdiomPhone; }
- (BOOL)spacedPortrait { return self.spaced && self.portraitControls; }
// The unit of a standing phone's controls: the gap between the two rows, so every device gets the largest size its rows allow (DmLayout.h).
- (CGFloat)portraitUnit { return dm_pad_portrait_unit(self.safe, YES) * (_padScale / 100.0); }   // the two rows of the unified pad share one unit (DmLayout.h)
- (DmPadPortraitSizes)portraitSizes { return dm_pad_portrait_sizes(YES); }

- (CGPoint)portraitThumbCenter:(BOOL)right {
    if (!self.spacedPortrait) {   // the first generation: the band's single row
        CGRect s = self.safe;
        return CGPointMake(CGRectGetMinX(s) + s.size.width * (right ? 0.72 : 0.28),
                           CGRectGetMinY(s) + s.size.height * 0.58);
    }
    CGPoint c = dm_pad_portrait_column(self.safe, right);
    CGPoint r = dm_pad_portrait_row(self.safe, NO, YES);   // both columns' first control sits in the upper row
    return CGPointMake(c.x, r.y);
}
- (CGPoint)faceCenter { CGRect s = self.corner; CGFloat u = self.u;
    if (self.portraitControls) return [self portraitThumbCenter:YES];
    if (self.spaced) {   // the diamond's outer edge keeps the shoulders' margin, on the stick's own line
        CGFloat reach = (DM_PAD_SPACED_EDGE_X_U + K_FACE_GAP + K_FACE_R) * u;
        return side(s, 1, reach, CGRectGetMaxY(s) - (DM_PAD_SPACED_EDGE_Y_U + K_FACE_GAP + K_FACE_R) * u);
    }
    CGFloat edge = _layout.separated ? self.faceGap + self.faceHitR : 0;
    return side(s, 1, MAX(K_FACE_X * u, edge), CGRectGetMaxY(s) - MAX(K_PAD_Y * u, edge)); }
- (CGFloat)faceGap { return (self.spacedPortrait ? [self portraitSizes].faceGap : K_FACE_GAP) * self.u; }
- (CGFloat)faceR { return (self.spacedPortrait ? [self portraitSizes].faceR : K_FACE_R) * self.u; }
// The hit circle is a quarter larger than the drawn key (half of a 44-point target at the smallest sizes), and in a split it reaches the midpoint
// between two keys -- where both count -- and stops short of a neighbour's centre, so a key's centre selects that key alone.
- (CGFloat)faceHitR { CGFloat r = self.faceR * 1.25; if (self.spacedPortrait) return MIN(MAX(r, self.faceGap * 0.75), 1.2 * self.faceGap); return MAX(r, _layout.separated ? 22 : 0); }
- (CGPoint)facePos:(int)b { CGPoint c = self.faceCenter; CGFloat g = self.faceGap;
    switch (b) { case B_A: return CGPointMake(c.x + g, c.y); case B_B: return CGPointMake(c.x, c.y + g); case B_X: return CGPointMake(c.x, c.y - g); default: return CGPointMake(c.x - g, c.y); } }
- (CGPoint)stickHome {
    if (self.portraitControls) {
        CGPoint p = [self portraitThumbCenter:NO];
        return p;
    }
    CGRect s = self.corner;
    if (self.spaced) return side(s, 0, (DM_PAD_SPACED_EDGE_X_U + K_STICK_R) * self.u, CGRectGetMaxY(s) - (DM_PAD_SPACED_EDGE_Y_U + K_STICK_R) * self.u);
    return side(s, 0, K_STICK_X * self.u, CGRectGetMaxY(s) - K_PAD_Y * self.u);
}
// The drawn right stick is a little under the left one (DM_PAD_DPAD_SCALE, the D-pad's own measure), so the lower row reads as one size.
- (CGFloat)stickR:(int)i { return (i ? (self.rightStickDrawn ? DM_PAD_DPAD_SCALE * K_STICK_R : K_RSTICK_R) : K_STICK_R) * self.u; }
// A standing phone's right stick has a place of its own, so it is drawn and pressed there (in the lower row with the D-pad). A lying phone has none, so
// its right stick stays undrawn: a touch in the right third holds it.
- (BOOL)rightStickDrawn { return self.spacedPortrait; }
- (CGPoint)rightStickHome {
    CGPoint c = dm_pad_portrait_column(self.safe, YES); CGPoint r = dm_pad_portrait_row(self.safe, YES, YES);
    return CGPointMake(c.x, r.y);
}
- (BOOL)inRightArea:(CGPoint)p {
    if (self.rightStickDrawn) return dist(p, self.rightStickHome) <= MAX([self stickR:1], 22);
    CGRect b = _layout.controls; return p.x >= CGRectGetMaxX(b) - b.size.width * K_RSWIPE;
}
- (CGPoint)dpadCenter {
    if (self.spacedPortrait) {
        CGPoint c = dm_pad_portrait_column(self.safe, NO); CGPoint r = dm_pad_portrait_row(self.safe, YES, YES);
        return CGPointMake(c.x, r.y);
    }
    if (self.portraitControls) {   // the first generation's single row: the D-pad inward of the stick
        CGPoint p = [self portraitThumbCenter:NO];
        if (self.leftStickOn) p.x += [self stickR:0] + 6 * self.u;
        return p;
    }
    CGRect s = self.corner; CGFloat u = self.u;
    if (self.spaced) return side(s, 0, DM_PAD_SPACED_LOW_X_U * u, CGRectGetMaxY(s) - (DM_PAD_SPACED_EDGE_Y_U + K_STICK_R) * u);   // on the stick's and the diamond's line
    return side(s, 0, K_LOW_X * u, CGRectGetMaxY(s) - K_LOW_Y * u);
}
- (CGFloat)dpadR {
    if (self.spacedPortrait) return [self portraitSizes].dpadR * self.u;
    return (self.spaced ? DM_PAD_DPAD_SCALE * K_STICK_R : K_DPAD_R) * self.u;
}
- (CGFloat)armW {
    if (self.spacedPortrait) return [self portraitSizes].armW * self.u;
    if (self.spaced) return self.dpadR * DM_PAD_DPAD_ARM_RATIO;   // the later generation keeps the arms' 17:48 proportion at its larger reach
    return K_ARM_W * self.u;
}
- (CGFloat)armIn {
    if (self.spacedPortrait) return [self portraitSizes].armIn * self.u;
    return K_ARM_IN * self.u;
}
static BOOL isDrop(int b) { return b == B_ZL || b == B_L || b == B_ZR || b == B_R; }
static BOOL isClick(int b) { return b == B_LS || b == B_RS; }
// A standing phone's band is a third of the screen, so the later generation's keys are drawn a quarter larger than the overlay's: the shoulder
// teardrops, the L3 / R3 clicks and the stick's knob. The band is for the thumb, not for the art; an iPad keeps the first generation's sizes.
- (CGFloat)splitScale { return self.spacedPortrait ? K_SPLIT_SCALE : 1; }
- (CGPoint)dropCenter:(int)b { CGRect s = self.safe; CGFloat u = self.u; BOOL z = b == B_ZL || b == B_ZR;
    CGFloat edge = _layout.separated ? 22 : 0;
    if (self.spaced) {
        // The later generation draws each shoulder at the ABXY key's radius, and its circle keeps the margin it had: the centre moves by however much
        // the radius changed. A standing phone's column also sits in from the edge and down from the band's top, and the two keys of a column stay the
        // gap apart they had (ten points on a standing phone, a key and a half on a lying one).
        CGFloat rNew = [self dropR:B_ZL], rOld = K_ZL_R * u * self.splitScale;
        CGFloat x = MAX(K_ZL_X * u, edge) + (rNew - rOld), y = MAX(K_ZL_Y * u, edge) + (rNew - rOld);
        if (self.portraitControls) { x += s.size.width * DM_PAD_PORTRAIT_SHOULDER_SHIFT; y += s.size.height * DM_PAD_PORTRAIT_SHOULDER_SHIFT; }
        if (!z) y += 2 * rNew + (self.portraitControls ? DM_PAD_PORTRAIT_GAP_U * u : (K_L_Y - K_ZL_Y - K_ZL_R - K_L_R) * u);
        return side(s, b == B_ZR || b == B_R, x, CGRectGetMinY(s) + y - K_TOP_LIFT);
    }
    return side(s, b == B_ZR || b == B_R, MAX((z ? K_ZL_X : K_L_X) * u, edge), CGRectGetMinY(s) + MAX((z ? K_ZL_Y : K_L_Y) * u, edge)); }
// The later generation draws every shoulder at the ABXY key's own radius, so the top row and the diamond read as one size.
- (CGFloat)dropR:(int)b { return (self.spaced ? K_FACE_R : (b == B_ZL || b == B_ZR ? K_ZL_R : K_L_R) * self.splitScale) * self.u; }
- (CGPoint)clickCenter:(int)b { CGRect s = self.safe; CGFloat u = self.u; CGFloat edge = _layout.separated ? 22 : 0;
    if (self.spaced && !self.portraitControls)   // the landscape layout's clicks go to the line between the column's two shoulders
        return side(s, b == B_RS, MAX(K_CLICK_X * u, edge), CGRectGetMinY(s) + MAX((K_ZL_Y + K_L_Y) / 2 * u, edge));
    if (self.spaced && self.portraitControls) {
        // On the line between the column's two shoulders, a gap from each: their radii differ, so the distance that clears the larger one wins and
        // the other keeps a little more room.
        CGPoint zl = [self dropCenter:B_ZL], l = [self dropCenter:B_L];
        CGFloat mid = (zl.y + l.y) / 2, r3 = [self clickR], gap = DM_PAD_PORTRAIT_GAP_U * u;
        CGFloat need = MAX(r3 + [self dropR:B_ZL] + gap, r3 + [self dropR:B_L] + gap);
        CGFloat dx = sqrt(MAX(need * need - (mid - zl.y) * (mid - zl.y), 0));
        return side(s, b == B_RS, MAX(K_ZL_X * u, edge) + s.size.width * DM_PAD_PORTRAIT_SHOULDER_SHIFT + dx, mid);
    }
    return side(s, b == B_RS, MAX(K_CLICK_X * u, edge), CGRectGetMinY(s) + MAX(K_ZL_Y * u, edge)); }
- (CGFloat)clickR { return K_CLICK_R * self.u * self.splitScale; }
// The top row's centre: − / + and the menu gear. The later pad's row keeps the margin the shoulders' circles keep to the edge, so the pills' top
// edge sits on the shoulders' top edge; another profile keeps the overlay's row.
- (CGFloat)topRowCenter {
    CGRect s = self.safe; CGFloat u = self.u;
    if (!self.spaced) return CGRectGetMinY(s) + MAX(K_PILL_Y * u, _layout.separated ? 14 : 0);
    CGFloat margin = MAX(K_ZL_Y * u, _layout.separated ? 22 : 0)
                   + (self.portraitControls ? s.size.height * DM_PAD_PORTRAIT_SHOULDER_SHIFT : 0)
                   - K_ZL_R * u * self.splitScale;
    return CGRectGetMinY(s) + margin + K_PILL_H / 2 * u - K_TOP_LIFT;
}
- (CGRect)pillRect:(int)b { CGRect s = self.safe; CGFloat u = self.u, w = K_PILL_W * u, h = K_PILL_H * u;
    CGPoint c = CGPointMake(CGRectGetMidX(s) + (b == B_PLUS ? K_PILL_DX : -K_PILL_DX) * u, [self topRowCenter]);   // − on the left, + on the right
    return CGRectMake(c.x - w / 2, c.y - h / 2, w, h); }
- (CGPoint)defaultMenuCenter { CGRect s = self.safe; return CGPointMake(CGRectGetMidX(s), CGRectGetMinY(s) + MAX(K_PILL_Y * self.u, _layout.separated ? 14 : 0)); }
- (CGFloat)menuHitRadius { return MAX(K_MENU_R * self.u * 1.6, 22); }
- (CGRect)menuTravelArea {   // inset by the drawn button radius so the gear stays inside safe and top-centre remains reachable
    CGRect safe = self.safe;
    if (CGRectIsNull(safe) || CGRectIsEmpty(safe)) return CGRectZero;
    CGFloat margin = MIN(K_MENU_R * self.u, MIN(safe.size.width, safe.size.height) / 2);
    return CGRectInset(safe, margin, margin);
}

static CGFloat rectDist(CGPoint p, CGRect r) {
    CGFloat dx = MAX(MAX(CGRectGetMinX(r) - p.x, 0), p.x - CGRectGetMaxX(r));
    CGFloat dy = MAX(MAX(CGRectGetMinY(r) - p.y, 0), p.y - CGRectGetMaxY(r));
    return hypot(dx, dy);
}
- (BOOL)menuPositionLeavesControlsFree:(CGPoint)p {   // keep the gear's hit area off every visible control's footprint
    if (_tap || _padOff) return YES;
    CGFloat u = self.u, mr = K_MENU_R * u, hr = self.menuHitRadius;
    if (dist(p, self.stickHome) <= [self stickR:0] + hr) return NO;
    if (self.dpadOn && dist(p, self.dpadCenter) <= self.dpadR + hr) return NO;
    if (dist(p, self.faceCenter) <= self.faceGap + mr) return NO;
    for (int b = B_A; b <= B_Y; b++) if (dist(p, [self facePos:b]) <= self.faceR + hr) return NO;
    for (int i = 0; i < (int)(sizeof k_btns / sizeof *k_btns); i++) {
        int b = k_btns[i];
        if (isClick(b) && !self.stickClicksOn) continue;
        if (isDrop(b)) { if (dist(p, [self dropCenter:b]) <= [self dropR:b] + hr) return NO; }
        else if (isClick(b)) { if (dist(p, [self clickCenter:b]) <= K_CLICK_R * u + hr) return NO; }
        else { if (rectDist(p, [self pillRect:b]) <= mr + 4 * u) return NO; }
    }
    return YES;
}
- (CGPoint)menuCenter {
    CGRect area = self.menuTravelArea;
    if (_menuMoved && !CGRectIsEmpty(area)) {
        CGPoint p = CGPointMake(area.origin.x + _menuPosition.x * area.size.width,
                                area.origin.y + _menuPosition.y * area.size.height);
        if ([self menuPositionLeavesControlsFree:p]) return p;
    }
    return self.defaultMenuCenter;
}
// Where the menu gear is drawn: the front end puts the frame-rate counter under it, so it keeps clear of the top row.
- (CGRect)menuRect { CGPoint c = self.menuCenter; CGFloat r = K_MENU_R * self.u; return CGRectMake(c.x - r, c.y - r, 2 * r, 2 * r); }
- (void)dragMenu:(UIPanGestureRecognizer *)pan {
    UIGestureRecognizerState state = pan.state;
    _menuDragging = state == UIGestureRecognizerStateBegan || state == UIGestureRecognizerStateChanged;
    [self showMenu];
    CGRect area = self.menuTravelArea;
    if (state == UIGestureRecognizerStateCancelled || state == UIGestureRecognizerStateFailed || CGRectIsEmpty(area)) {
        _menu.center = self.menuCenter;
        return;
    }
    CGPoint delta = [pan translationInView:self];
    [pan setTranslation:CGPointZero inView:self];
    CGPoint center = _menu.center;
    CGPoint target = CGPointMake(MIN(CGRectGetMaxX(area), MAX(CGRectGetMinX(area), center.x + delta.x)),
                                 MIN(CGRectGetMaxY(area), MAX(CGRectGetMinY(area), center.y + delta.y)));
    if (_menuDragging) {
        _menu.center = target;
        return;
    }
    if (state == UIGestureRecognizerStateEnded) {
        if (dist(target, self.defaultMenuCenter) <= K_MENU_R * self.u) {
            _menuMoved = NO;
            [NSUserDefaults.standardUserDefaults removeObjectForKey:k_menu_position_key];
        } else if ([self menuPositionLeavesControlsFree:target]) {
            _menuPosition = CGPointMake((target.x - area.origin.x) / area.size.width,
                                        (target.y - area.origin.y) / area.size.height);
            _menuMoved = YES;
            [NSUserDefaults.standardUserDefaults setObject:NSStringFromCGPoint(_menuPosition) forKey:k_menu_position_key];
        }
    }
    _menu.center = self.menuCenter;
}
- (CGFloat)buttonDistance:(int)b point:(CGPoint)p {
    CGFloat u = self.u;
    if (isDrop(b)) return dist(p, [self dropCenter:b]) / MAX([self dropR:b] * 1.35, _layout.separated ? 22 : 0);
    if (isClick(b)) return dist(p, [self clickCenter:b]) / MAX(self.clickR * 1.35, _layout.separated ? 22 : 0);
    CGRect r = CGRectInset([self pillRect:b], -8 * u, -8 * u);
    if (!_layout.separated && !CGRectContainsPoint(r, p)) return CGFLOAT_MAX;
    CGFloat w = MAX(r.size.width, _layout.separated ? 28 : 0), h = MAX(r.size.height, _layout.separated ? 28 : 0);
    return MAX(fabs(p.x - CGRectGetMidX(r)) / (w / 2), fabs(p.y - CGRectGetMidY(r)) / (h / 2));
}
- (int)btnAt:(CGPoint)p {   // Locked at touch-down; nearest normalized target wins overlapping separated-layout hits.
    int best = -1; CGFloat distance = 1;
    for (int i = 0; i < (int)(sizeof k_btns / sizeof *k_btns); i++) { int b = k_btns[i];
        if (isClick(b) && !self.stickClicksOn) continue;
        CGFloat d = [self buttonDistance:b point:p];
        if (d <= 1 && (best < 0 || d < distance)) {
            best = b; distance = d;
            if (!_layout.separated) return b;
        }
    }
    return best;
}
- (BOOL)menuTakes:(CGPoint)p {   // the menu button takes a touch in its hit circle unless a locked key's target is nearer (the drawn keys are hidden in Tap and with a controller)
    if (_menu.hidden || _menuDragging) return NO;
    CGFloat distance = dist(p, _menu.center), radius = self.menuHitRadius;
    if (distance > radius) return NO;
    if (_tap || _padOff || (_layout.separated && !CGRectContainsPoint(_layout.controls, p))) return YES;
    int hit = [self btnAt:p];
    return hit < 0 || distance / radius < [self buttonDistance:hit point:p];
}
- (uint64_t)faceAt:(CGPoint)p {   // keys under the finger in the diamond (between two keys both count)
    uint64_t m = 0; CGFloat r = self.faceHitR;
    for (int b = B_A; b <= B_Y; b++) if (dist(p, [self facePos:b]) <= r) m |= 1ull << b;
    return m;
}
- (uint64_t)dpadAt:(CGPoint)p {   // 8 directions: 45° each, diagonals press two keys; a small centre circle counts as none
    CGPoint c = self.dpadCenter; CGFloat dx = p.x - c.x, dy = p.y - c.y;
    if (hypot(dx, dy) < self.dpadR * 0.25) return 0;
    double a = atan2(-dy, dx) * 180 / M_PI; uint64_t m = 0;
    if (a > -67.5 && a < 67.5) m |= 1ull << B_RIGHT;
    if (a > 22.5 && a < 157.5) m |= 1ull << B_UP;
    if (a > 112.5 || a < -112.5) m |= 1ull << B_LEFT;
    if (a < -22.5 && a > -157.5) m |= 1ull << B_DOWN;
    return m;
}
// The knob's offset from the stick's centre, clamped to the stick's radius. The drawn right stick reads the finger's place in its ring, as the
// left stick does; the undrawn one follows the finger, so its offset is the finger's distance from where the touch landed.
- (CGPoint)knobOffset:(int)i {
    if (!_stick[i]) return CGPointZero;
    CGPoint o = i != 1 ? self.stickHome : (self.rightStickDrawn ? self.rightStickHome : _rCentre);
    CGFloat dx = _stickNow[i].x - o.x, dy = _stickNow[i].y - o.y, d = hypot(dx, dy), R = [self stickR:i];
    if (d > R) { dx *= R / d; dy *= R / d; }
    return CGPointMake(dx, dy);
}

// ---- Touch ----
- (void)recompute {
    uint64_t face = 0; for (UITouch *t in _faceOf) face |= [_faceOf objectForKey:t].unsignedLongLongValue;
    uint64_t btn = 0, dpad = 0;
    for (UITouch *t in _owner) { uint64_t v = [_owner objectForKey:t].unsignedLongLongValue; int c = (int)(v & 0xff);
        if (c == C_BTN) btn |= 1ull << (v >> 8);
        else if (c == C_DPAD) dpad |= [self dpadAt:[t locationInView:self]]; }
    int32_t ax[4] = {0};
    for (int i = 0; i < 2; i++) {
        CGPoint o = [self knobOffset:i]; CGFloat R = [self stickR:i], d = hypot(o.x, o.y), dz = R * K_DEAD;
        if (d <= dz) continue;
        CGFloat m = fmin((d - dz) / (R * K_FULL - dz), 1) / d;   // outside the dead zone: 0 rising to full at the full-tilt radius
        ax[i * 2] = (int32_t)lrint(o.x * m * 32767); ax[i * 2 + 1] = (int32_t)lrint(-o.y * m * 32767);   // host: up is positive; rounded so full tilt is exactly 32767
    }
    BOOL changed = face != _faceBits || dpad != _dpadBits || btn != _btnBits;
    uint64_t pressed = (face | dpad | btn) & ~(_faceBits | _dpadBits | _btnBits);
    unsigned gripping = (_stick[0] ? 1u : 0) | (_stick[1] ? 2u : 0);
    if (pressed || (gripping & ~_hapticSticks)) {
        [_touchFeedback impactOccurredWithIntensity:0.6]; [_touchFeedback prepare];
    }
    _hapticSticks = gripping;
    _faceBits = face; _dpadBits = dpad; _btnBits = btn;
    pthread_mutex_lock(&g_mu);
    g_touch_btn = face | dpad | btn; g_touch_lx = ax[0]; g_touch_ly = ax[1]; g_touch_rx = ax[2]; g_touch_ry = ax[3];
    pthread_mutex_unlock(&g_mu);
    publish();
    BOOL stick = _stick[0] != nil || (self.rightStickDrawn && _stick[1] != nil);   // the standing phone draws the right stick too
    if (changed || stick || _stickShown) [self refresh];   // also refresh on the stick release so the knob returns to the centre
    _stickShown = stick;
}
// Touches no control takes go to the game's touch screen, normalized on front_ios.m's actual 16:9 viewport (including portrait and tabletop splits): Super Mario Galaxy's pointer in handheld mode (profile op_mode). The host reports them only in handheld mode, as on the Switch (hle_hid.c touch_read)
- (void)pushGame {
    CGRect b = _layout.game;
    if (b.size.width <= 0 || b.size.height <= 0) { dm_touch_set(NULL, 0); return; }
    dm_touch t[16]; int n = 0;
    for (int i = 0; i < 16; i++) if (_game[i]) {
        CGPoint p = dm_game_touch_point(b, [_game[i] locationInView:self]);
        t[n++] = (dm_touch){(uint32_t)i, (float)p.x, (float)p.y};
    }
    dm_touch_set(t, n);
}
- (BOOL)gameBegin:(UITouch *)t {
    if (!dm_game_touch_begins(_layout, [t locationInView:self])) return NO;
    for (int i = 0; i < 16; i++) if (!_game[i]) { _game[i] = t; [_owner setObject:@(C_GAME | (uint64_t)i << 8) forKey:t]; return YES; }
    return NO;
}
// While an offline HTML page is shown over the picture (web_apple.m front_web_touch), a touch no control would take goes to the page instead of the game's touch screen:
// the gamepad lets it through. The same tests as touchesBegan
int front_web_touch(void);
- (BOOL)controlAt:(CGPoint)p {
    if (_padOff || (_layout.separated && !CGRectContainsPoint(_layout.controls, p))) return NO;
    if (_tap) return NO;
    if ([self btnAt:p] >= 0) return YES;
    if (dist(p, self.faceCenter) / (self.faceGap + MAX(self.faceR * 1.6, self.faceHitR)) <= 1) return YES;
    if (self.dpadOn && dist(p, self.dpadCenter) / MAX(self.dpadR * K_DPAD_GRAB, _layout.separated ? 22 : 0) < 1) return YES;
    if (self.leftStickOn && !_stick[0] && dist(p, self.stickHome) / MAX([self stickR:0] * K_STICK_GRAB, _layout.separated ? 22 : 0) < 1) return YES;
    return self.rightStickOn && !_stick[1] && [self inRightArea:p];
}
- (UIView *)hitTest:(CGPoint)p withEvent:(UIEvent *)e {
    UIView *v = [super hitTest:p withEvent:e];   // before showMenu: an auto-hidden button (alpha 0) is skipped, so the touch that brings it back does not open it
    if (_menuMode == DmMenuModeFade && e && e.type == UIEventTypeTouches) {   // every touch, also one a web view below takes (nil)
        if (_menu.alpha == 0) _menuRevealedAt = e.timestamp;
        [self showMenu];
    }
    return v == self && front_web_touch() && ![self controlAt:p] ? nil : v;   // an offline HTML page over the picture
}
- (void)touchesBegan:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    BOOL game = NO;
    if (_menuMode == DmMenuModeFade) [self showMenu];
    for (UITouch *t in ts) {
        if (_padOff) { game |= [self gameBegin:t]; continue; }
        CGPoint p = [t locationInView:self];
        if (_layout.separated && !CGRectContainsPoint(_layout.controls, p)) { game |= [self gameBegin:t]; continue; }
        int hit = _tap ? -1 : [self btnAt:p];   // the menu button took its own touches (menuTakes)
        if (hit >= 0) { [_owner setObject:@(C_BTN | (uint64_t)hit << 8) forKey:t]; continue; }
        if (_tap) { game |= [self gameBegin:t]; continue; }
        // diamond, D-pad, left stick: take the one with the smallest distance / grab radius, if it is <= 1
        CGFloat best = 1; int kind = C_NONE, idx = 0;
        CGFloat f = dist(p, self.faceCenter) / (self.faceGap + MAX(self.faceR * 1.6, self.faceHitR)); if (f <= best) { best = f; kind = C_FACE; }
        if (self.dpadOn) { CGFloat d = dist(p, self.dpadCenter) / MAX(self.dpadR * K_DPAD_GRAB, _layout.separated ? 22 : 0); if (d < best) { best = d; kind = C_DPAD; } }
        if (self.leftStickOn && !_stick[0]) { CGFloat s = dist(p, self.stickHome) / MAX([self stickR:0] * K_STICK_GRAB, _layout.separated ? 22 : 0); if (s < best) { best = s; kind = C_STICK; } }
        if (kind == C_NONE && self.rightStickOn && !_stick[1] && [self inRightArea:p]) { kind = C_STICK; idx = 1; _rCentre = p; }   // the right stick: centred where the touch lands
        if (kind == C_FACE) { [_owner setObject:@(C_FACE) forKey:t]; [_faceOf setObject:@([self faceAt:p]) forKey:t]; }
        else if (kind == C_DPAD) [_owner setObject:@(C_DPAD) forKey:t];
        else if (kind == C_STICK) { [_owner setObject:@(C_STICK | (uint64_t)idx << 8) forKey:t]; _stick[idx] = t; _stickNow[idx] = p; }
        else game |= [self gameBegin:t];   // no control took it: the game's touch screen does
    }
    if (game) [self pushGame];
    [self recompute];
}
- (void)touchesMoved:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e {
    BOOL game = NO;
    for (UITouch *t in ts) {
        uint64_t v = [_owner objectForKey:t].unsignedLongLongValue; int c = (int)(v & 0xff); CGPoint p = [t locationInView:self];
        if (c == C_FACE) [_faceOf setObject:@([self faceAt:p]) forKey:t];
        else if (c == C_STICK) { _stickNow[v >> 8] = p;
            if ((v >> 8) == 1 && !self.rightStickDrawn) { CGFloat d = dist(p, _rCentre), R = [self stickR:1];   // the undrawn right stick's centre follows a finger past its radius, so turning back responds at once
                if (d > R) _rCentre = CGPointMake(p.x - (p.x - _rCentre.x) * R / d, p.y - (p.y - _rCentre.y) * R / d); } }
        else if (c == C_GAME) game = YES;
    }
    if (game) [self pushGame];
    [self recompute];
}
- (void)endTouches:(NSSet<UITouch *> *)ts tapped:(BOOL)ended {
    BOOL game = NO;
    for (UITouch *t in ts) {
        uint64_t v = [_owner objectForKey:t].unsignedLongLongValue;
        if ((v & 0xff) == C_GAME && (v >> 8) < 16) { _game[v >> 8] = nil; game = YES; }
        [_owner removeObjectForKey:t]; [_faceOf removeObjectForKey:t]; for (int i = 0; i < 2; i++) if (t == _stick[i]) _stick[i] = nil;
    }
    if (game) [self pushGame];
    [self recompute];
}
- (void)touchesEnded:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e { [self endTouches:ts tapped:YES]; }
- (void)touchesCancelled:(NSSet<UITouch *> *)ts withEvent:(UIEvent *)e { [self endTouches:ts tapped:NO]; }
- (void)reset { [_owner removeAllObjects]; [_faceOf removeAllObjects]; _stick[0] = _stick[1] = nil; for (int i = 0; i < 16; i++) _game[i] = nil; [self pushGame]; [self recompute]; }

// ---- Shapes ----
static CGPathRef circlePath(CGPoint c, CGFloat r) { return CGPathCreateWithEllipseInRect(CGRectMake(c.x - r, c.y - r, 2 * r, 2 * r), NULL); }
static CGPathRef dropPath(CGPoint c, CGFloat r, CGFloat tipAngle, CGFloat round) {   // teardrop: circle + two tangents meeting at the tip, tip slightly rounded
    CGFloat d = r * K_DROP_TIP, th = acos(r / d);
    CGPoint tip = CGPointMake(c.x + d * cos(tipAngle), c.y + d * sin(tipAngle));
    CGPoint p1 = CGPointMake(c.x + r * cos(tipAngle + th), c.y + r * sin(tipAngle + th)), p2 = CGPointMake(c.x + r * cos(tipAngle - th), c.y + r * sin(tipAngle - th));
    CGMutablePathRef p = CGPathCreateMutable();
    CGPathMoveToPoint(p, NULL, p2.x, p2.y);
    CGPathAddArcToPoint(p, NULL, tip.x, tip.y, p1.x, p1.y, round);
    CGPathAddArc(p, NULL, c.x, c.y, r, tipAngle + th, tipAngle - th + 2 * M_PI, false);
    CGPathCloseSubpath(p); return p;
}
static CGPathRef armPath(CGPoint c, CGFloat R, CGFloat w, CGFloat in, CGFloat angle, CGFloat round) {   // one D-pad arm: an upward pentagon (tip toward the centre) rotated by angle around the centre
    CGPoint v[5] = {{-w, -R}, {w, -R}, {w, -(in + w)}, {0, -in}, {-w, -(in + w)}};
    CGFloat cs = cos(angle), sn = sin(angle);
    for (int i = 0; i < 5; i++) v[i] = CGPointMake(c.x + v[i].x * cs - v[i].y * sn, c.y + v[i].x * sn + v[i].y * cs);
    CGMutablePathRef p = CGPathCreateMutable();
    CGPathMoveToPoint(p, NULL, (v[4].x + v[0].x) / 2, (v[4].y + v[0].y) / 2);
    for (int i = 0; i < 5; i++) CGPathAddArcToPoint(p, NULL, v[i].x, v[i].y, v[(i + 1) % 5].x, v[(i + 1) % 5].y, round);
    CGPathCloseSubpath(p); return p;
}
static void setPath(CAShapeLayer *l, CGPathRef p) { l.path = p; l.shadowPath = p; CGPathRelease(p); }
static void placeLabel(CATextLayer *t, CGPoint c, CGFloat fs) {
    CTFontRef f = CTFontCreateUIFontForLanguage(kCTFontUIFontEmphasizedSystem, fs, NULL);
    t.font = f; t.fontSize = fs;
    CGFloat h = CTFontGetAscent(f) + CTFontGetDescent(f) + CTFontGetLeading(f), w = fs * 3;
    t.frame = CGRectMake(c.x - w / 2, c.y - h / 2, w, h);
    CFRelease(f);
}

- (void)layoutSubviews {
    [super layoutSubviews];
    UIWindowScene *ws = self.window.windowScene; if (ws) atomic_store(&g_iface_orient, (int)ws.effectiveGeometry.interfaceOrientation);
    CGFloat u = self.u;
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    CGFloat scale = MAX(self.traitCollection.displayScale, 1);
    for (int b = 0; b < B_N; b++) if (_label[b] && _label[b].contentsScale != scale) {
        _label[b].contentsScale = scale; [_label[b] setNeedsDisplay];
    }
    _controls.frame = self.layer.bounds;
    for (int b = B_A; b <= B_Y; b++) { CGPoint c = [self facePos:b]; setPath(_key[b], circlePath(c, self.faceR)); placeLabel(_label[b], c, 20 * u); }
    for (int i = 0; i < (int)(sizeof k_btns / sizeof *k_btns); i++) { int b = k_btns[i];
        if (isDrop(b)) {
            BOOL right = b == B_ZR || b == B_R; CGPoint c = [self dropCenter:b];
            setPath(_key[b], dropPath(c, [self dropR:b], right ? -M_PI_4 : -3 * M_PI_4, 4 * u)); placeLabel(_label[b], c, 16 * u);   // tip toward the near top corner
        } else if (isClick(b)) {
            CGPoint c = [self clickCenter:b]; setPath(_key[b], circlePath(c, self.clickR)); placeLabel(_label[b], c, 13 * u);
        } else {
            CGRect rc = [self pillRect:b];
            setPath(_key[b], CGPathCreateWithRoundedRect(rc, rc.size.height / 2, rc.size.height / 2, NULL)); placeLabel(_label[b], CGPointMake(CGRectGetMidX(rc), CGRectGetMidY(rc)), 18 * u);
        }
    }
    static const struct { int b; CGFloat angle; } arms[] = {{B_UP, 0}, {B_RIGHT, M_PI_2}, {B_DOWN, M_PI}, {B_LEFT, -M_PI_2}};   // the same arm in 90° steps
    for (int i = 0; i < 4; i++) setPath(_key[arms[i].b], armPath(self.dpadCenter, self.dpadR, self.armW, self.armIn, arms[i].angle, 6 * u));
    CGFloat mr = K_MENU_R * u; CGPoint mc = self.menuCenter;
    if (_menuDragging) {
        CGRect area = self.menuTravelArea;
        if (!CGRectIsEmpty(area))
            mc = CGPointMake(MIN(CGRectGetMaxX(area), MAX(CGRectGetMinX(area), _menu.center.x)),
                             MIN(CGRectGetMaxY(area), MAX(CGRectGetMinY(area), _menu.center.y)));
    }
    _menu.frame = CGRectMake(mc.x - mr, mc.y - mr, 2 * mr, 2 * mr); _menu.layer.cornerRadius = mr;
    _menu.layer.shadowPath = [UIBezierPath bezierPathWithOvalInRect:_menu.bounds].CGPath;
    [_menu setImage:[UIImage systemImageNamed:@"gearshape.fill" withConfiguration:[UIImageSymbolConfiguration configurationWithPointSize:13 * u weight:UIImageSymbolWeightSemibold]] forState:UIControlStateNormal];
    setPath(_ring, circlePath(self.stickHome, [self stickR:0]));
    _rring.hidden = _rknob.hidden = _tap || !self.rightStickDrawn;   // derived here, so a rotation that turns the band on shows the ring with it
    CGFloat k = K_KNOB_R * u * self.splitScale; _knob.bounds = CGRectMake(0, 0, 2 * k, 2 * k);
    setPath(_knob, circlePath(CGPointMake(k, k), k));
    CAShapeLayer *in = (CAShapeLayer *)_knob.sublayers.firstObject; CGPathRef ip = circlePath(CGPointMake(k, k), k * 0.62);
    in.frame = _knob.bounds; in.path = ip; CGPathRelease(ip);
    if (self.rightStickDrawn) {   // the standing phone's right stick, drawn like the left one at the D-pad's scale
        CGFloat rk = k * DM_PAD_DPAD_SCALE;
        setPath(_rring, circlePath(self.rightStickHome, [self stickR:1]));
        _rknob.bounds = CGRectMake(0, 0, 2 * rk, 2 * rk);
        setPath(_rknob, circlePath(CGPointMake(rk, rk), rk));
        CAShapeLayer *rin = (CAShapeLayer *)_rknob.sublayers.firstObject; CGPathRef rp = circlePath(CGPointMake(rk, rk), rk * 0.62);
        rin.frame = _rknob.bounds; rin.path = rp; CGPathRelease(rp);
    }
    [CATransaction commit];
    [self refresh];
}
- (void)safeAreaInsetsDidChange { [super safeAreaInsetsDidChange]; [self setNeedsLayout]; }
- (void)refresh {   // pressed state → fill, sticks → knob position
    uint64_t all = _faceBits | _dpadBits | _btnBits;
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    for (int b = 0; b < B_N; b++) { BOOL on = (all >> b) & 1;
        _key[b].fillColor = (on ? _cOn : _cIdle).CGColor; _label[b].foregroundColor = (on ? _cTextOn : _cText).CGColor; }
    CGPoint h = self.stickHome, o = [self knobOffset:0];
    _knob.position = CGPointMake(h.x + o.x, h.y + o.y); _knob.fillColor = (_stick[0] ? _cOn : _cIdle).CGColor;
    if (self.rightStickDrawn) { CGPoint rh = self.rightStickHome, ro = [self knobOffset:1];
        _rknob.position = CGPointMake(rh.x + ro.x, rh.y + ro.y); _rknob.fillColor = (_stick[1] ? _cOn : _cIdle).CGColor; }
    [CATransaction commit];
}

- (void)updateControlsVisibility {
    BOOL hidden = _padConnected || _keyboard != nil;
    if (_padOff == hidden) return;
    _padOff = hidden;
    _controls.hidden = hidden;
    [self reset];
    [self setNeedsLayout];   // recheck the movable gear against visible/hidden controls
}
- (BOOL)keyboardAllowed {
    if (UIApplication.sharedApplication.applicationState != UIApplicationStateActive) return NO;
    UIWindow *window = self.window;
    if (!window || !window.isKeyWindow) return NO;
    UIWindowScene *scene = window.windowScene;
    if (!scene || scene.activationState != UISceneActivationStateForegroundActive) return NO;
    if (window.rootViewController.presentedViewController) return NO;
    if (_menuIsOpen || _textEditing.anyObject != nil) return NO;
    return YES;
}
- (void)handleKeyboard:(GCKeyboardInput *)keyboard keyCode:(GCKeyCode)keyCode pressed:(BOOL)pressed {
    if (![self keyboardAllowed]) { kbd_reset(); return; }
    if (cp_handle_key(keyCode, pressed)) return;
    BOOL cmd = [keyboard buttonForKeyCode:GCKeyCodeLeftGUI].isPressed || [keyboard buttonForKeyCode:GCKeyCodeRightGUI].isPressed;
    if (pressed && (cmd || keyCode == GCKeyCodeLeftGUI || keyCode == GCKeyCodeRightGUI)) return;
    BOOL shift = [keyboard buttonForKeyCode:GCKeyCodeLeftShift].isPressed || [keyboard buttonForKeyCode:GCKeyCodeRightShift].isPressed;
    kbd_key(keyCode, pressed, shift);
}
- (void)keyboardChanged:(NSNotification *)note {
    if (!NSThread.isMainThread) {
        dispatch_async(dispatch_get_main_queue(), ^{ [self keyboardChanged:note]; });
        return;
    }
    if (g_view != self) return;
    GCKeyboard *gone = [note.name isEqualToString:GCKeyboardDidDisconnectNotification] ? note.object : nil;
    GCKeyboard *now = GCKeyboard.coalescedKeyboard;
    if (gone && now == gone) now = nil;
    GCKeyboard *was = _keyboard;
    if (gone && was && gone != was && now == was) return;   // stale disconnect for an earlier keyboard
    if (was && was != now && g_kbd_owner == self) was.keyboardInput.keyChangedHandler = nil;
    _keyboard = now;
    kbd_reset();
    if (now != was) {
        if (now) LOG("front end: physical keyboard connected (%s)", now.vendorName.UTF8String ?: "keyboard");
        else LOG("front end: physical keyboard disconnected");
    }
    if (now) {
        now.handlerQueue = dispatch_get_main_queue();
        g_kbd_owner = self;
        __weak DmGamepad *weakSelf = self;
        now.keyboardInput.keyChangedHandler = ^(GCKeyboardInput *keyboard, GCDeviceButtonInput *key, GCKeyCode keyCode, BOOL pressed) {
            (void)key;
            DmGamepad *view = weakSelf;
            if (!view || g_view != view || keyboard != view->_keyboard.keyboardInput) return;
            [view handleKeyboard:keyboard keyCode:keyCode pressed:pressed];
        };
    } else if (g_kbd_owner == self) {
        g_kbd_owner = nil;
    }
    [self updateControlsVisibility];
}
- (void)keyboardTextChanged:(NSNotification *)note {
    if (g_view != self) return;
    id obj = note.object ?: self;
    BOOL began = [note.name isEqualToString:UITextFieldTextDidBeginEditingNotification] ||
                 [note.name isEqualToString:UITextViewTextDidBeginEditingNotification];
    if (began) [_textEditing addObject:obj];
    else [_textEditing removeObject:obj];
    kbd_reset();
}
- (void)windowResignedKey:(NSNotification *)note {
    if (g_view != self) return;
    if (!note.object || note.object == self.window) kbd_reset();
}

// ---- Physical controllers ----
// Each supported controller is a player of its own, as on the Mac (front_mac.m): it holds a slot (pad_slots.h: player 1 first, a reconnected controller
// gets its player back) and goes to dm_pad_set_player, and hle_hid.c reports player n on its own npad while the slot is held (dm_pad_players). Player 1's controller is ORed
// with the touch gamepad; a one-player game that supports only No1 / Handheld still sees every controller as player 1 (hle_hid.c). Each player has its controller's rumble and
// gyro; the phone's gyro is player 1's. With DM_PAD_MERGE=1 every controller is player 1, as before (the last one moved wins). With DM_PAD_PRESS_TO_JOIN=1 a controller is
// no player until one of its buttons is pressed, then it is the lowest player free (pad_slot_take_lowest), as on the Mac: the players choose their order
static pad_slots g_slots;
static GCController *g_held[DM_PLAYERS];   // the controller of each slot, kept alive while it holds it (the slot table keys on its pointer)
static int g_merge, g_press_to_join;
static const char *pad_name(GCController *c);
static void pad_lights(GCController *c, int p);
static void npad_name(int p, char *out, size_t cap);
static int cp_poll(void);
static int s2pad_player(s2_pad *d);
static void s2pad_read(s2_pad *d);
static int g_merge_s2_rumble;   // DM_PAD_MERGE: player 1's rumble goes to the Switch 2 pads (merge_rumble_to_s2)
static void merge_rumble_to_s2(int on);
static void pad_report(GCController *c, uint64_t m, float lx, float ly, float rx, float ry) {
    int p = g_merge ? 0 : pad_slot_of(&g_slots, (__bridge const void *)c); if (p < 0 && !g_press_to_join) return;
    if (p < 0) {   // DM_PAD_PRESS_TO_JOIN=1: it joins at its first button, a press the game also gets
        char nb[16];
        if (!m) return;
        if ((p = pad_slot_take_lowest(&g_slots, (__bridge const void *)c, pad_name(c))) < 0) { LOG("controller '%s': a button pressed, but all %d players are taken", pad_name(c), DM_PLAYERS); return; }
        g_held[p] = c; pad_lights(c, p); dm_motion_attach(c, p); dm_pad_players(pad_slot_mask(&g_slots));
        npad_name(p, nb, sizeof nb); LOG("controller '%s': a button pressed: player %d (npad %s)", pad_name(c), p + 1, nb);
    }
    if (cp_poll()) return;   // the controller applet's prompt has the controllers (front_ctrl_support)
    if (g_merge_s2_rumble && m) merge_rumble_to_s2(0);   // DM_PAD_MERGE: a button on this controller takes player 1's rumble back from a Switch 2 pad
    dm_haptics_apple_controller(p, c);
    int left_side = !c.extendedGamepad && [c.productCategory isEqualToString:@"Nintendo Switch Joy-Con (R)"] ? 1 : 0;
    int32_t st[4];
    stick_deadzone_stick_f(lx, ly, stick_deadzone_for(left_side, STICK_DEADZONE_GC_DEFAULT), &st[0], &st[1]);
    stick_deadzone_stick_f(rx, ry, stick_deadzone_for(1, STICK_DEADZONE_GC_DEFAULT), &st[2], &st[3]);
    dm_pad_set_player(p, m, st[0], st[1], st[2], st[3]);
}
// iOS presents a lone Joy-Con sideways through live input, with no extended gamepad (#2971).
// Its direction pad is the stick and the face buttons go by position, as in SDL's Apple mapping.
static GCControllerLiveInput *pad_live_input(GCController *c) {
    NSString *category = c.productCategory;
    if ([category isEqualToString:@"Nintendo Switch Joy-Con (L)"] || [category isEqualToString:@"Nintendo Switch Joy-Con (R)"]) return c.input;
    return nil;
}
static id<GCDirectionPadElement> pad_live_stick(GCControllerLiveInput *input) {
    return input.dpads[GCInputLeftThumbstick] ?: input.dpads[GCInputDirectionPad];
}
static BOOL pad_usable(GCController *c) {
    if (c.extendedGamepad) return YES;
    GCControllerLiveInput *input = pad_live_input(c);
    return pad_live_stick(input) || input.buttons[GCInputButtonA] || input.buttons[GCInputButtonX];
}
static uint64_t pad_live_buttons(GCControllerLiveInput *input) {
    uint64_t m = 0;
    #define K(name, bit) if (input.buttons[name].pressedInput.pressed) m |= 1ull << bit
    K(GCInputButtonX, B_A); K(GCInputButtonA, B_B); K(GCInputButtonY, B_X); K(GCInputButtonB, B_Y);
    K(GCInputLeftShoulder, B_L); K(GCInputRightShoulder, B_R); K(GCInputLeftTrigger, B_ZL); K(GCInputRightTrigger, B_ZR);
    K(GCInputButtonMenu, B_PLUS); K(GCInputButtonOptions, B_MINUS); K(GCInputLeftThumbstickButton, B_LS);
    #undef K
    return m;
}
static void read_pad(GCController *c) {
    GCExtendedGamepad *g = c.extendedGamepad;
    if (!g) {
        GCControllerLiveInput *input = pad_live_input(c);
        if (!input) return;
        id<GCDirectionPadElement> stick = pad_live_stick(input);
        pad_report(c, pad_live_buttons(input), stick.xAxis.value, stick.yAxis.value, 0, 0);
        return;
    }
    _Static_assert(DM_BTN_A == 1u << B_A && DM_BTN_B == 1u << B_B && DM_BTN_X == 1u << B_X && DM_BTN_Y == 1u << B_Y, "face button bits");
    uint64_t m = dm_pad_face(g);   // by position, a Nintendo pad by its labels
    #define K(btn, bit) if (btn.isPressed) m |= 1ull << bit
    K(g.leftShoulder, B_L); K(g.rightShoulder, B_R); K(g.leftTrigger, B_ZL); K(g.rightTrigger, B_ZR);
    K(g.buttonMenu, B_PLUS); if (g.buttonOptions) K(g.buttonOptions, B_MINUS);
    if (g.leftThumbstickButton) K(g.leftThumbstickButton, B_LS); if (g.rightThumbstickButton) K(g.rightThumbstickButton, B_RS);
    K(g.dpad.left, B_LEFT); K(g.dpad.up, B_UP); K(g.dpad.right, B_RIGHT); K(g.dpad.down, B_DOWN);
    #undef K
    pad_report(c, m, g.leftThumbstick.xAxis.value, g.leftThumbstick.yAxis.value, g.rightThumbstick.xAxis.value, g.rightThumbstick.yAxis.value);
}
// Returns YES on first registration, so a controller waiting to join is logged once.
static int s2pad_blocked(void);
static BOOL pad_listen(GCController *c) {
    GCExtendedGamepad *g = c.extendedGamepad;
    if (g) {
        for (NSString *b in @[GCInputButtonHome, GCInputButtonShare]) c.physicalInputProfile.buttons[b].preferredSystemGestureState = GCSystemGestureStateDisabled;
        // Capture / Share takes a clean in-game screenshot (front_ios.m front_screenshot_take) in place of the system gesture
        GCControllerButtonInput *share = c.physicalInputProfile.buttons[GCInputButtonShare];
        if (share && !share.pressedChangedHandler) share.pressedChangedHandler = ^(GCControllerButtonInput *b, float v, BOOL down) {
            (void)b; (void)v;
            if (down) dispatch_async(dispatch_get_main_queue(), ^{ if (!s2pad_blocked()) front_screenshot_take(); });
        };
        if (g.valueChangedHandler) return NO;
        g.valueChangedHandler = ^(GCExtendedGamepad *profile, GCControllerElement *el) {
            (void)el;
            if (profile.valueChangedHandler) read_pad(profile.controller);
        };
    } else {
        // The system keeps Home and Capture for a lone Joy-Con, as before it had a game input route.
        GCControllerLiveInput *input = c.input;
        if (input.elementValueDidChangeHandler) return NO;
        __weak GCController *weak = c;
        input.elementValueDidChangeHandler = ^(id<GCDevicePhysicalInput> state, id<GCPhysicalInputElement> el) {
            (void)el;
            GCController *controller = weak;
            if (controller && state.elementValueDidChangeHandler) read_pad(controller);
        };
    }
    return YES;
}
static void pad_unlisten(GCController *c) {
    if (c.extendedGamepad) {
        c.extendedGamepad.valueChangedHandler = nil;
        c.physicalInputProfile.buttons[GCInputButtonShare].pressedChangedHandler = nil;
    } else pad_live_input(c).elementValueDidChangeHandler = nil;
}
static const char *pad_name(GCController *c) { return c.vendorName.UTF8String ?: "?"; }
// Player lights of player p (pad_apple.h), and a log line when it has a player
static void pad_lights(GCController *c, int p) {
    if (dm_pad_lights(c, p)) LOG("controller '%s': player lights %d", pad_name(c), p + 1);
    else if (p >= 0) LOG("controller '%s': player lights off (only players 1-4 have them)", pad_name(c));
}
static void npad_name(int p, char *out, size_t cap) { uint32_t id = dm_player_npad(p); if (id == 0x20) snprintf(out, cap, "handheld"); else snprintf(out, cap, "%u", id); }
// Switch 2 controllers over Bluetooth LE (pad_switch2_apple.h, shared with the Mac front end): a pad is a player's controller as a GameController one is, in the same slots.
// iOS cannot give the transport this device's Bluetooth address, so a controller is used without bonding: hold Sync on it after each start of the game
static const dm_switch2_front g_s2front;
static int g_s2_off;   // the app is in the background or resigning: no Switch 2 input reaches the game
static void pads_start(void) {
    const char *e = getenv("DM_PAD_MERGE"); g_merge = e && atoi(e);
    e = getenv("DM_PAD_PRESS_TO_JOIN"); g_press_to_join = !g_merge && e && atoi(e);
    LOG("front end: %s", g_merge ? "every controller is player 1 (DM_PAD_MERGE)" : "each controller is a player of its own, the touch gamepad plays with player 1");
    if (g_press_to_join) LOG("front end: a controller becomes a player at its first button press, the lowest player free (DM_PAD_PRESS_TO_JOIN)");
    { int dzl = stick_deadzone_env(0), dzr = stick_deadzone_env(1);
      if (dzl >= 0 || dzr >= 0) LOG("front end: controller stick deadzone override: L=%d%% R=%d%% (-1 keeps backend default)", dzl, dzr); }
    if (dm_switch2_start(&g_s2front)) LOG("front end: Switch 2 controllers: hold Sync on one to use it (no bonding on iOS: again after each start)");
}
static BOOL merge_pads_left(GCController *gone) {
    if (dm_switch2_pads()) return YES;
    for (GCController *c in GCController.controllers) if (c != gone && pad_usable(c)) return YES;
    return NO;
}
// Called at start and on every connect / disconnect (gone: the controller that was just removed, nil otherwise); returns whether a controller is in use
static BOOL pads_merged(GCController *gone) {
    if (gone) { pad_lights(gone, -1); dm_motion_detach(gone, 0); }
    BOOL any_gc = NO; int motion = 0;
    for (GCController *c in GCController.controllers) if (c != gone && pad_usable(c)) {
        if (c.motion.hasRotationRate) motion = 1;
        any_gc = YES; if (pad_listen(c)) pad_lights(c, 0);
        dm_motion_attach(c, 0);   // every controller is player 1: the last one moved drives its six-axis sensor
        read_pad(c);
    }
    if (!any_gc || !motion) dm_motion_clear(0);   // the phone's gyro (if on) takes over from its next sample
    if (!any_gc) dm_haptics_apple_controller(0, nil);
    BOOL any = any_gc || dm_switch2_pads() != NULL;
    if (!any) dm_pad_set(0, 0, 0, 0, 0);
    return any;
}
static BOOL pads_slotted(GCController *gone) {
    NSArray<GCController *> *now = GCController.controllers; char nb[16]; BOOL waiting = NO;
    for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p] && (g_held[p] == gone || ![now containsObject:g_held[p]])) {
        npad_name(p, nb, sizeof nb); LOG("controller '%s' disconnected: player %d (npad %s) is free", pad_name(g_held[p]), p + 1, nb);
        pad_unlisten(g_held[p]); pad_lights(g_held[p], -1);
        dm_motion_detach(g_held[p], p);   // player 1's: the phone's gyro (if on) takes over from its next sample
        dm_haptics_apple_controller(p, nil);
        pad_slot_free(&g_slots, (__bridge const void *)g_held[p]); g_held[p] = nil;
        dm_pad_set_player(p, 0, 0, 0, 0, 0);   // nothing stays pressed
    }
    for (GCController *c in now) if (c != gone && pad_usable(c) && pad_slot_of(&g_slots, (__bridge const void *)c) < 0) {
        if (g_press_to_join) {   // a player at its first button (read_pad)
            waiting = YES;
            if (pad_listen(c)) {
                if (c.playerIndex != GCControllerPlayerIndexUnset) pad_lights(c, -1);
                LOG("controller '%s' connected: press a button to play (DM_PAD_PRESS_TO_JOIN)", pad_name(c));
            }
            continue;
        }
        int p = pad_slot_take(&g_slots, (__bridge const void *)c, pad_name(c));
        if (p < 0) {
            if (c.playerIndex != GCControllerPlayerIndexUnset) pad_lights(c, -1);
            LOG("controller '%s' connected: all %d players are taken, not used", pad_name(c), DM_PLAYERS);
            continue;
        }
        g_held[p] = c; pad_listen(c); pad_lights(c, p);
        dm_motion_attach(c, p);
        npad_name(p, nb, sizeof nb); LOG("controller '%s' connected: player %d (npad %s)%s", pad_name(c), p + 1, nb, c.motion.hasRotationRate ? ", with motion (gyro)" : "");
        read_pad(c);
    }
    for (s2_pad *d = dm_switch2_pads(); d; d = d->next) if (pad_slot_of(&g_slots, d) < 0) waiting = YES;
    dm_pad_players(pad_slot_mask(&g_slots));
    dispatch_async(dispatch_get_main_queue(), ^{ cp_poll(); });   // a controller came or went while the controller applet's prompt is up
    return waiting || pad_slot_mask(&g_slots) != 0;   // a controller waiting for its first press hides the touch gamepad too
}
// Nothing the controllers pressed stays pressed (resign active, user picker, controller prompt open); main queue
static void pads_release(void) {
    if (g_merge) { if (merge_pads_left(nil)) dm_pad_set(0, 0, 0, 0, 0); return; }
    for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p]) dm_pad_set_player(p, 0, 0, 0, 0, 0);
    for (s2_pad *d = dm_switch2_pads(); d; d = d->next) { int p = s2pad_player(d); if (p >= 0) { dm_pad_set_player(p, 0, 0, 0, 0, 0); dm_joy_set(p, 0, 0, 0, 0); dm_joy_set(p, 1, 0, 0, 0); } }
}
// Each controller read as it is now (controller prompt closed); main queue
static void pads_reread(void) {
    if (g_merge) { for (GCController *c in GCController.controllers) if (pad_usable(c)) read_pad(c); }
    else for (int p = 0; p < DM_PLAYERS; p++) if (g_held[p]) read_pad(g_held[p]);
    for (s2_pad *d = dm_switch2_pads(); d; d = d->next) s2pad_read(d);
}
- (void)padsChanged:(NSNotification *)note {
    GCController *c = note.object, *gone = [note.name isEqual:GCControllerDidDisconnectNotification] ? c : nil;
    if (gone) pad_unlisten(gone);   // even a controller still waiting for its first press can have a handler
    if (c) {
        BOOL usable = pad_usable(c);
        if (!usable || g_merge) LOG("controller %s: %s%s", gone ? "disconnected" : "connected", pad_name(c), usable ? "" : " (no supported gamepad profile: not used)");
    }
    BOOL any = g_merge ? pads_merged(gone) : pads_slotted(gone);
    dispatch_async(dispatch_get_main_queue(), ^{ self->_padConnected = any; [self updateControlsVisibility]; });   // the touch gamepad hides while any controller or keyboard is in use; recheck the gear when controls return
}
- (BOOL)controllerConnected { return _padOff; }
@end

// The controller applet's prompt (front.h front_ctrl_support, ctrl_prompt.h; GitHub issue #1640), as the Mac's (front_mac.m): the game asked for more players than it sees, and
// the game's thread waits while a card is up over the game. A controller that joins meanwhile is a player at once (its first button with DM_PAD_PRESS_TO_JOIN, its connection
// without) and the count follows. A and B are GameController's buttonA and buttonB on an extended pad, or the mapped A and B of a lone Joy-Con (the joining press does not count); the card's
// Done and Cancel buttons take touches, and its scrim keeps every other touch from the game and the touch gamepad. The game gets no controller input while it is up, nor
// until the A or B that closed it is let go. A front end passes the texts in the player's language as DM_CTRL_PROMPT_TEXT (cp_text). Main thread
static ctrl_prompt g_cp; static int g_cp_confirm, g_cp_cancel, g_cp_ok;
static UIView *g_cp_view; static UILabel *g_cp_count; static UIButton *g_cp_done_btn; static dispatch_semaphore_t g_cp_done;
@interface DmCtrlPrompt : NSObject @end
@implementation DmCtrlPrompt
- (void)done { g_cp_confirm = 1; cp_poll(); }
- (void)cancel { g_cp_cancel = 1; cp_poll(); }
@end
static DmCtrlPrompt *g_cp_target;
static void cp_buttons(int *a, int *b) {
    *a = *b = 0;
    for (GCController *c in GCController.controllers) {
        GCExtendedGamepad *g = c.extendedGamepad;
        if (g) { *a |= g.buttonA.isPressed; *b |= g.buttonB.isPressed; }
        else if (pad_usable(c)) {
            uint64_t m = pad_live_buttons(c.input);
            *a |= (m & DM_BTN_A) != 0; *b |= (m & DM_BTN_B) != 0;
        }
    }
    for (s2_pad *d = dm_switch2_pads(); d; d = d->next) s2_pad_ab(&d->st, a, b);   // Switch 2 controllers (pad_switch2_apple.h)
}
static int cp_waiting(void) {   // connected controllers that are no player yet
    int n = 0;
    if (!g_merge) for (GCController *c in GCController.controllers) if (pad_usable(c) && pad_slot_of(&g_slots, (__bridge const void *)c) < 0) n++;
    if (!g_merge) for (s2_pad *d = dm_switch2_pads(); d; d = d->next) if (pad_slot_of(&g_slots, d) < 0) n++;
    return n;
}
static UILabel *cp_label(const char *text, CGFloat size, UIFontWeight w, CGFloat alpha) {
    UILabel *l = [UILabel new]; l.text = @(text); l.font = [UIFont systemFontOfSize:size weight:w]; l.textColor = [UIColor colorWithWhite:1 alpha:alpha];
    l.numberOfLines = 0; l.textAlignment = NSTextAlignmentCenter; return l;
}
static UIButton *cp_button(const char *title, SEL action, int primary) {
    UIButtonConfiguration *cfg = primary ? UIButtonConfiguration.filledButtonConfiguration : UIButtonConfiguration.grayButtonConfiguration;
    cfg.title = @(title); cfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule; cfg.buttonSize = UIButtonConfigurationSizeLarge;
    UIButton *b = [UIButton buttonWithConfiguration:cfg primaryAction:nil];
    [b addTarget:g_cp_target action:action forControlEvents:UIControlEventTouchUpInside]; return b;
}
static void cp_show(void) {   // the card once per prompt; its count and its Done button follow each step
    const char *env = getenv("DM_CTRL_PROMPT_TEXT"); char t[CP_TEXTS][256];
    for (int i = 0; i < CP_TEXTS; i++) cp_text(env, i, &g_cp, t[i], sizeof t[i]);
    if (!g_cp_view) {
        UIWindow *w = g_view.window;
        if (!w) for (UIScene *sc in UIApplication.sharedApplication.connectedScenes) if ([sc isKindOfClass:UIWindowScene.class]) for (UIWindow *x in ((UIWindowScene *)sc).windows) if (x.isKeyWindow) w = x;
        if (!w) return;
        if (!g_cp_target) g_cp_target = [DmCtrlPrompt new];
        UIView *scrim = [[UIView alloc] initWithFrame:w.bounds]; scrim.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        scrim.backgroundColor = [UIColor colorWithWhite:0 alpha:0.6];
        g_cp_count = cp_label(t[CP_TEXT_COUNT], 20, UIFontWeightSemibold, 0.9);
        g_cp_done_btn = cp_button(t[CP_TEXT_DONE], @selector(done), 1);
        UIStackView *actions = [[UIStackView alloc] initWithArrangedSubviews:@[g_cp_done_btn, cp_button(t[CP_TEXT_CANCEL], @selector(cancel), 0)]];
        actions.spacing = 16; actions.distribution = UIStackViewDistributionFillEqually;
        UIStackView *card = [[UIStackView alloc] initWithArrangedSubviews:@[cp_label(t[CP_TEXT_TITLE], 26, UIFontWeightBold, 1), cp_label(t[CP_TEXT_HINT], 17, UIFontWeightRegular, 0.6), g_cp_count, actions]];
        card.axis = UILayoutConstraintAxisVertical; card.spacing = 14; [card setCustomSpacing:28 afterView:g_cp_count];
        card.layoutMargins = UIEdgeInsetsMake(32, 36, 28, 36); card.layoutMarginsRelativeArrangement = YES;
        card.backgroundColor = [UIColor colorWithRed:0.10 green:0.10 blue:0.11 alpha:1]; card.layer.cornerRadius = 28;
        card.translatesAutoresizingMaskIntoConstraints = NO;
        [scrim addSubview:card];
        NSLayoutConstraint *wide = [card.widthAnchor constraintEqualToConstant:520]; wide.priority = UILayoutPriorityDefaultHigh;   // narrower on a narrow screen
        [NSLayoutConstraint activateConstraints:@[[card.centerXAnchor constraintEqualToAnchor:scrim.centerXAnchor], [card.centerYAnchor constraintEqualToAnchor:scrim.centerYAnchor],
            [card.widthAnchor constraintLessThanOrEqualToAnchor:scrim.widthAnchor constant:-32], wide]];
        [w addSubview:scrim]; g_cp_view = scrim;
    }
    g_cp_count.text = @(t[CP_TEXT_COUNT]);
    g_cp_done_btn.enabled = cp_can_confirm(&g_cp);
}
// One step of the prompt (a button, a touch on the card, a controller joining, coming or going); returns whether it keeps the game's input
static int cp_poll(void) {
    if (g_cp.phase == CP_IDLE) return 0;
    int a, b, joined = dm_players_reported(); cp_buttons(&a, &b);
    int confirm = g_cp_confirm, cancel = g_cp_cancel; g_cp_confirm = g_cp_cancel = 0;
    cp_phase was = g_cp.phase, ph = cp_step(&g_cp, joined, cp_waiting(), a, b, confirm, cancel);
    if (was == CP_OPEN && ph == CP_OPEN) cp_show();
    if (was == CP_OPEN && ph != CP_OPEN) {
        [g_cp_view removeFromSuperview]; g_cp_view = nil; g_cp_count = nil; g_cp_done_btn = nil;
        LOG("front end: controller prompt closed: %d players (%s)", joined, g_cp.ok ? "done" : "canceled");
        g_cp_ok = g_cp.ok; dispatch_semaphore_signal(g_cp_done);
        ph = cp_step(&g_cp, joined, 0, a, b, 0, 0);   // nothing held: the game has its input at once
    }
    if (ph == CP_IDLE) { pads_reread(); return 0; }   // each controller read as it is now
    return 1;
}
static int cp_handle_key(GCKeyCode code, BOOL pressed) {
    if (!cp_blocks_input(g_cp.phase)) return 0;
    kbd_reset();
    if (pressed && g_cp.phase == CP_OPEN) {
        if (code == GCKeyCodeEscape || code == GCKeyCodeKeyK) { g_cp_cancel = 1; cp_poll(); }
        else if (code == GCKeyCodeReturnOrEnter || code == GCKeyCodeKeyJ) { g_cp_confirm = 1; cp_poll(); }
    }
    return 1;
}
int front_ctrl_support(int min, int max) {
    if (!front_metal_layer()) return -1;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        [g_view reset]; kbd_reset(); dm_touch_set(NULL, 0);   // nothing the game held stays pressed while the prompt has the input
        pads_release();
        int a, b; cp_buttons(&a, &b);
        g_cp_done = done; cp_open(&g_cp, min, max, dm_players_reported(), a, b);
        LOG("front end: controller prompt open: %d to %d players wanted, %d in, %d controllers waiting to join", min, max, g_cp.joined, cp_waiting());
        cp_show(); cp_poll();
    });
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    return g_cp_ok;
}
static int s2pad_player(s2_pad *d) { return g_merge ? 0 : pad_slot_of(&g_slots, d); }
// DM_PAD_MERGE: player 1's rumble follows the controller last used, as pad_report hands it to a GameController one (as front_mac.m)
static void merge_rumble_to_s2(int on) {
    if (!g_merge || g_merge_s2_rumble == on) return;
    g_merge_s2_rumble = on; dm_haptics_apple_set_sink(0, on ? dm_switch2_rumble : NULL);
}
static int g_s2_cap_held;
static int s2_capture_down(void) {
    for (s2_pad *x = dm_switch2_pads(); x; x = x->next) if (s2_pad_capture(&x->st)) return 1;
    return 0;
}
static int s2pad_blocked(void) { return g_s2_off || cp_blocks_input(g_cp.phase); }   // no input to the game (in the background, or the controller prompt up)
static void s2pad_read(s2_pad *d) {
    if (g_s2_off) return;
    int cap = s2_capture_down();
    if (cap && !g_s2_cap_held && !cp_blocks_input(g_cp.phase)) front_screenshot_take();
    g_s2_cap_held = cap;
    int p = s2pad_player(d);
    uint64_t m; int32_t st[4]; if (!s2_pad_input(&d->st, &m, st)) return;
    if (p < 0) {   // DM_PAD_PRESS_TO_JOIN=1: it joins at its first button, as a GameController one does (pad_report)
        char nb[16];
        if (!g_press_to_join || !m) return;
        if ((p = pad_slot_take_lowest(&g_slots, d, d->name)) < 0) { LOG("controller '%s' (Bluetooth): a button pressed, but all %d players are taken", d->name, DM_PLAYERS); return; }
        dm_pad_players(pad_slot_mask(&g_slots)); dm_haptics_apple_set_sink(p, dm_switch2_rumble);   // its rumble goes over Bluetooth, not to a Core Haptics engine
        npad_name(p, nb, sizeof nb); LOG("controller '%s' (Bluetooth): a button pressed: player %d (npad %s)", d->name, p + 1, nb);
        [g_view padsChanged:nil];   // the touch gamepad hides
    }
    if (cp_poll()) return;   // the controller applet's prompt has the controllers (front_ctrl_support)
    if (m) merge_rumble_to_s2(1);
    if (g_merge) dm_pad_set(m, st[0], st[1], st[2], st[3]); else dm_pad_set_player(p, m, st[0], st[1], st[2], st[3]);
}
static int s2pad_attach(s2_pad *d) {   // 1: kept (a player, or waiting for its first button press); 0: no free player (pad_switch2_apple.h)
    if (g_press_to_join && !g_merge) { LOG("controller '%s' (Bluetooth) connected: press a button to play (DM_PAD_PRESS_TO_JOIN)", d->name); [g_view padsChanged:nil]; cp_poll(); return 1; }
    int p = g_merge ? 0 : pad_slot_take(&g_slots, d, d->name); char nb[16];
    if (p < 0) { LOG("controller '%s' (Bluetooth) connected: all %d players are taken, not used", d->name, DM_PLAYERS); return 0; }
    npad_name(p, nb, sizeof nb); LOG("controller '%s' (Bluetooth) connected: player %d (npad %s)", d->name, p + 1, nb);
    if (!g_merge) { dm_pad_players(pad_slot_mask(&g_slots)); dm_haptics_apple_set_sink(p, dm_switch2_rumble); }   // its rumble goes over Bluetooth, not to a Core Haptics engine
    [g_view padsChanged:nil];   // the touch gamepad hides
    cp_poll();   // one controller fewer to wait for
    return 1;
}
static void s2pad_detach(s2_pad *d) {   // d is already off the transport's list
    g_s2_cap_held = s2_capture_down();
    if (g_merge) {
        LOG("controller '%s' (Bluetooth) disconnected", d->name);
        if (!dm_switch2_pads()) merge_rumble_to_s2(0);
        if (!merge_pads_left(nil)) dm_pad_set(0, 0, 0, 0, 0);
        [g_view padsChanged:nil];
        return;
    }
    int p = pad_slot_free(&g_slots, d); char nb[16]; if (p < 0) { [g_view padsChanged:nil]; cp_poll(); return; }   // one that had not joined: one fewer waiting
    dm_haptics_apple_set_sink(p, NULL);
    npad_name(p, nb, sizeof nb); LOG("controller '%s' (Bluetooth) disconnected: player %d (npad %s) is free", d->name, p + 1, nb);
    dm_pad_set_player(p, 0, 0, 0, 0, 0);
    dm_pad_players(pad_slot_mask(&g_slots));
    [g_view padsChanged:nil];
    cp_poll();   // one player fewer
}
static const dm_switch2_front g_s2front = {s2pad_attach, s2pad_detach, s2pad_read, s2pad_player, s2pad_blocked};

CGRect dm_gamepad_menu_rect(UIView *view) { return g_view ? [(DmGamepad *)g_view menuRect] : CGRectZero; }
UIView *dm_gamepad_view(CGRect frame) { DmGamepad *v = [[DmGamepad alloc] initWithFrame:frame]; g_view = v; return v; }
int dm_gamepad_controller_connected(void) { return g_view && [g_view controllerConnected] ? 1 : 0; }
void dm_gamepad_arrange(UIView *view, DmLayout layout) { [(DmGamepad *)view arrange:layout]; }
void dm_gamepad_opmode_changed(void) { [g_view opmodeChanged]; }
void dm_gamepad_touch_feedback(bool on) { [g_view setTouchFeedback:on]; }
bool dm_pad_tap(void) { return g_view && [g_view tapMode]; }
bool dm_pad_tap_offered(void) { return dm_opmode() == 0; }
void dm_pad_tap_set(bool on) { [g_view setTapMode:on]; }
bool dm_pad_custom_offered(void) { return g_view && [g_view customOffered]; }
bool dm_pad_swap_face(void) { return g_view && [g_view swapFace]; }
void dm_pad_swap_face_set(bool on) { [g_view setSwapFace:on]; }
bool dm_pad_control_shown(int control) { return g_view && [g_view controlShown:control]; }
void dm_pad_control_set(int control, bool on) { [g_view setControl:control shown:on]; }
int dm_pad_scale(void) { return g_view ? [g_view padScale] : 100; }
void dm_pad_scale_set(int pct) { [g_view setPadScale:pct]; }
int dm_pad_opacity(void) { return g_view ? [g_view padOpacity] : 100; }
void dm_pad_opacity_set(int pct) { [g_view setPadOpacity:pct]; }
bool dm_pad_custom_changed(void) { return g_view && [g_view customChanged]; }
void dm_pad_custom_reset(void) { [g_view resetCustomPrefs]; }
void dm_gamepad_active(void) {   // On become active: motion_apple.h, Switch 2 transport
    dispatch_async(dispatch_get_main_queue(), ^{
        for (GCController *c in GCController.controllers) dm_motion_rearm(c);
        g_s2_off = 0; dm_switch2_active(1);
        for (s2_pad *d = dm_switch2_pads(); d; d = d->next) s2pad_read(d);
    });
}
void dm_gamepad_inactive(void) {   // On resign active: pause Switch 2 input until become active, and release everything held
    dispatch_async(dispatch_get_main_queue(), ^{ g_s2_off = 1; g_s2_cap_held = 0; dm_switch2_active(0); [g_view reset]; pads_release(); });
    pthread_mutex_lock(&g_mu); kbd_clear_locked(); g_shake_btn = 0; pthread_mutex_unlock(&g_mu); publish();
}
void dm_gamepad_reset(void) {   // Release everything held (e.g. an in-app alert such as front_user_select, which does not resign active)
    dispatch_async(dispatch_get_main_queue(), ^{ [g_view reset]; pads_release(); });
    pthread_mutex_lock(&g_mu); kbd_clear_locked(); g_shake_btn = 0; pthread_mutex_unlock(&g_mu); publish();
}
