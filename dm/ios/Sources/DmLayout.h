// Where the iOS front end puts the game's picture and the touch controls (front_ios.m lays the views out, DmGamepad.m its controls): pure functions of the view's bounds,
// its safe area and an iPhone Duo's fold (UIKit's division region, which includes its interactive margins), so the Duo harness tests them without a device (dm/ios/tests/duo).
#pragma once
#import <UIKit/UIKit.h>
#include "game_profile.h"   // DM_GAME_SCREEN_UNION: the one device dm_picture_shape_auto follows beyond main's range

NS_ASSUME_NONNULL_BEGIN

// game: the picture. controls: the pad's area, which in a split is the band under the picture. Zero and unused where separated is NO. DmGamepad.m owns
// the band's hit testing: a touch on one of its controls presses it, and any other touch goes to the game's touch screen.
typedef struct { CGRect game, controls; BOOL separated, topSafeOnly, customPicture; } DmLayout;

// Rotation (DM_ROTATION, a launcher and in-game menu setting): auto, landscape or portrait. auto gives `automatic`: every orientation for the view controllers, so the app's own list
// decides, and for the app (front_ios_app_orientations) its Info.plist list for the device: the phone's two landscapes, the iPad's four. landscape locks the two landscapes, portrait
// upright (upside down too where the device has it: an iPad, not a Face ID iPhone)
static inline UIInterfaceOrientationMask dm_rotation_mask(const char *_Nullable value, UIInterfaceOrientationMask automatic) {
    if (value && !strcmp(value, "landscape")) return UIInterfaceOrientationMaskLandscape;
    if (value && !strcmp(value, "portrait")) return UIInterfaceOrientationMaskPortrait | UIInterfaceOrientationMaskPortraitUpsideDown;
    return automatic;
}

static inline UIEdgeInsets dm_game_safe_insets(CGRect bounds, UIEdgeInsets insets, BOOL duo) {
    return duo && bounds.size.height > bounds.size.width ? UIEdgeInsetsMake(insets.top, 0, 0, 0) : insets;
}

// The picture's width / height before the game's first present (front.h front_picture_shape gives the real one: a taller shape under DM_SCREEN_ASPECT, 1920x2088 at 0.92)
#define DM_PICTURE_16_9 (16.0 / 9.0)

// The largest centered rectangle of the picture's shape (aspect = width / height) in b
static inline CGRect dm_aspect_fit(CGRect b, CGFloat aspect) {
    CGFloat w = b.size.width, h = b.size.height;
    if (w <= 0 || h <= 0 || aspect <= 0) return CGRectZero;
    if (w / h > aspect) w = h * aspect; else h = w / aspect;
    return CGRectMake(floor(CGRectGetMidX(b) - w / 2), floor(CGRectGetMidY(b) - h / 2), w, h);
}

// Picture shape "auto" (the launcher's Match screen): for the one device the adapter follows beyond main's taller-screen range, a 19.5:9 phone,
// the shape of the area the picture fills. Standing up that is the upper half's shape (twice the screen's width / its height: 0.92); lying down
// the screen's own wide shape (2.17). Every other window keeps main's answer, the screen's long side over its short one from 1.3 to 1.77 (an
// iPad's 4:3, an unfolded Duo's 1.43). The bands are loader.c's. 0 = 16:9.
static inline float dm_picture_shape_auto(CGSize window) {
#if DM_GAME_SCREEN_UNION
    if (window.height > window.width) {
        double half = 2 * window.width / MAX(window.height, 1);   // standing up: the upper half's shape
        if (half >= 0.91 && half < 0.93) return (float)half;
    } else {
        double wide = MAX(window.width, window.height) / MAX(MIN(window.width, window.height), 1);
        if (wide >= 2.15 && wide < 2.19) return (float)wide;
    }
#endif
    double r = MAX(window.width, window.height) / MAX(MIN(window.width, window.height), 1);   // main's shape: a screen taller than 16:9
    return r >= 1.3 && r < 1.77 ? (float)r : 0.0f;
}

// Whether the picture's shape changes as the phone turns: only the 19.5:9 phone's two shapes above.
static inline BOOL dm_picture_shape_follows(CGSize window) {
    float r = dm_picture_shape_auto(window);
    return (r >= 0.91f && r < 0.93f) || (r >= 2.15f && r < 2.19f);
}

static inline CGRect dm_horizontal_division(CGRect b, CGRect division) {
    if (CGRectIsNull(division) || division.size.width <= division.size.height) return CGRectNull;
    // Preserve zero-height inactive folds and clip regions during display handoff.
    CGFloat x = MAX(CGRectGetMinX(b), CGRectGetMinX(division));
    CGFloat y = MAX(CGRectGetMinY(b), CGRectGetMinY(division));
    CGFloat right = MIN(CGRectGetMaxX(b), CGRectGetMaxX(division));
    CGFloat bottom = MIN(CGRectGetMaxY(b), CGRectGetMaxY(division));
    if (right - x < b.size.width * 0.9 || bottom < y ||
        y <= CGRectGetMinY(b) || bottom >= CGRectGetMaxY(b)) return CGRectNull;
    return CGRectMake(x, y, right - x, bottom - y);
}

static inline DmLayout dm_layout(CGRect b, UIEdgeInsets insets, BOOL partiallyOpen, CGRect division, CGFloat aspect) {
    DmLayout l = { dm_aspect_fit(b, aspect), b, NO, NO, NO };
    if (CGRectIsEmpty(b)) return l;
    division = dm_horizontal_division(b, division);
    BOOL portrait = b.size.height > b.size.width;
    if (!portrait && (!partiallyOpen || CGRectIsNull(division))) return l;
    // A phone standing up with no fold splits the screen at its midpoint: the picture takes the upper half, the panel the lower half. Picture shape
    // "auto" asks for that half's own shape, so the fitted picture fills it exactly; a shape that does not match (a manual DM_SCREEN_ASPECT) keeps its
    // whole picture and leaves bars instead of cropping it. A fold sets both edges within the safe area.
    BOOL folded = !CGRectIsNull(division);
    CGRect safe = UIEdgeInsetsInsetRect(b, insets);
    // Where the picture's part ends and the band begins. A phone standing up with no fold splits at the midpoint, so the picture takes the upper half
    // and the band the lower one; with "auto" the picture's shape is that half's, so it fills it with no bars. A fold sets both edges.
    CGFloat upperBottom = folded ? CGRectGetMinY(division) : CGRectGetMidY(b);
    CGFloat bandTop = folded ? CGRectGetMaxY(division) : upperBottom;
    CGRect upper = folded ? CGRectMake(CGRectGetMinX(safe), CGRectGetMinY(safe), safe.size.width, upperBottom - CGRectGetMinY(safe))
                          : CGRectMake(CGRectGetMinX(b), CGRectGetMinY(b), b.size.width, upperBottom - CGRectGetMinY(b));
    CGRect lower = CGRectMake(CGRectGetMinX(b), bandTop, b.size.width, CGRectGetMaxY(b) - bandTop);
    if (upper.size.height <= 0 || CGRectGetMaxY(safe) <= CGRectGetMinY(lower)) return l;
    // The picture keeps its whole shape: with "auto" that shape is the upper half's, so the fitted rectangle fills it exactly. Nothing is stretched.
    l.game = dm_aspect_fit(upper, aspect);
    l.controls = lower; l.separated = YES;
    return l;
}

// The picture is on a TV (front_ios.m DmTVSceneDelegate): the controls take the whole view and no touch goes to the game's touch screen (the game is docked there).
static inline DmLayout dm_layout_pad_only(CGRect b) { return (DmLayout){ CGRectZero, b, NO, NO, NO }; }

// Custom landscape viewport (DM_VIEWPORT_CUSTOM): scales the fitted landscape picture to 60–100% and moves it within b by signed
// fractions of the available travel on each axis (-1 left/top, 0 center, 1 right/bottom), keeping its aspect ratio and the overlay controls in place.
// Portrait, tabletop/fold splits and TV pad-only layouts stay fitted.
static inline DmLayout dm_layout_custom_picture(DmLayout l, CGRect b, CGFloat scale, CGFloat x, CGFloat y) {
    if (l.separated || b.size.width <= b.size.height || CGRectIsEmpty(l.game)) return l;
    scale = isfinite(scale) ? fmin(fmax(scale, 0.6), 1) : 1;
    x = isfinite(x) ? fmin(fmax(x, -1), 1) : 0;
    y = isfinite(y) ? fmin(fmax(y, -1), 1) : 0;
    CGFloat w = l.game.size.width * scale, h = l.game.size.height * scale;
    CGFloat left = CGRectGetMinX(b), top = CGRectGetMinY(b);
    CGFloat freeX = fmax(b.size.width - w, 0), freeY = fmax(b.size.height - h, 0);
    l.game = CGRectMake(left + freeX * (1 + x) / 2, top + freeY * (1 + y) / 2, w, h);
    l.customPicture = YES;
    return l;
}

// Whether a touch at p can begin a game touch-screen contact: separated and custom-viewport layouts restrict starts to the picture rectangle
// so touches in the surrounding control margin do not send clamped edge touches to the game.
static inline BOOL dm_game_touch_begins(DmLayout l, CGPoint p) {
    return !CGRectIsEmpty(l.game) && (!(l.separated || l.customPicture) || CGRectContainsPoint(l.game, p));
}

// A point in the view as the game's touch screen sees it: normalized on the game rectangle. Clamped to [0, 0.999].
static inline CGPoint dm_game_touch_point(CGRect game, CGPoint p) {
    CGFloat w = game.size.width, h = game.size.height;
    if (w <= 0 || h <= 0) return CGPointZero;
    return CGPointMake(fmin(fmax((p.x - CGRectGetMinX(game)) / w, 0), 0.999), fmin(fmax((p.y - CGRectGetMinY(game)) / h, 0), 0.999));
}

UIView *dm_gamepad_view(CGRect frame);
void dm_gamepad_arrange(UIView *view, DmLayout layout);
void dm_gamepad_reset(void);
void dm_gamepad_opmode_changed(void);   // the console mode changed (the in-game menu, a TV): the Tap layout exists only in handheld mode
CGRect dm_gamepad_menu_rect(UIView *view);   // the menu gear's rectangle in the pad's own unit: the frame-rate counter sits under it
int dm_gamepad_controller_connected(void);   // a physical controller is in use: the touch gamepad is off (DmGamepad.m padsChanged)

NS_ASSUME_NONNULL_END
