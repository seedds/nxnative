#import <XCTest/XCTest.h>
#import <AVFAudio/AVFAudio.h>
#import <GameController/GameController.h>
#import <QuartzCore/CAMetalLayer.h>
#import <objc/runtime.h>
#if __has_include(<UIKit/UIHingeInteraction.h>)
#import <UIKit/UIHingeInteraction.h>
#import <UIKit/UIViewReservedRegion.h>
#define DUO_HARNESS_HAS_NATIVE_POSE_API 1
#else
#define DUO_HARNESS_HAS_NATIVE_POSE_API 0
#endif
#import "DmLayout.h"
#import "DmGameMenu.h"
#import "DuoHarnessRuntime.h"
#import "DmRotation.h"
#include "dm_input.h"
#include "haptics_apple.h"
#include "hle.h"
#include <math.h>
#include <stdio.h>

// UIKit stores a frame as center + bounds, so reading back a fractional-width frame can differ from the set rect in the last bits
static BOOL DuoRectsMatch(CGRect a, CGRect b) {
    return fabs(a.origin.x - b.origin.x) < 0.001 && fabs(a.origin.y - b.origin.y) < 0.001 &&
           fabs(a.size.width - b.size.width) < 0.001 && fabs(a.size.height - b.size.height) < 0.001;
}
Result swkbd_show(void *out, const void *arg, int (*input)(const char *, const char *, const char *, const char *, int, int, char *, int));   // hle_swkbd.c: ShowKeyboard
void front_picture_shape(int w, int h);   // front_ios.m (dm/host/front.h)
void dm_gamepad_inactive(void);           // DmGamepad.m
int front_text_input(const char *title, const char *sub, const char *guide, const char *initial, int min_chars, int max_chars, char *out, int out_cap);   // front_ios.m (dm/host/front.h)
int front_message(const char *title, const char *text);   // front_ios.m (dm/host/front.h)
void front_ios_focus_event(int ev);       // front_ios.m, called by main.m's scene delegate

static NSArray<GCController *> *gDuoHarnessControllers;
static BOOL gDuoHarnessControllerSwizzleInstalled;
static GCKeyboard *gDuoHarnessKeyboard;
static BOOL gDuoHarnessKeyboardOverride;
static BOOL gDuoHarnessKeyboardSwizzleInstalled;
static UIView *gDuoHarnessReservedRegionView;
static id gDuoHarnessReservedRegion;
static BOOL gDuoHarnessSawIncludeInactiveDivisionQuery;
static NSUInteger gDuoHarnessProbeViewClassSerial;

@interface GCController (DuoHarnessControllerList)
+ (NSArray<GCController *> *)duo_harness_controllers;
@end

@implementation GCController (DuoHarnessControllerList)
+ (NSArray<GCController *> *)duo_harness_controllers {
    @synchronized (GCController.class) {
        if (gDuoHarnessControllers) return gDuoHarnessControllers;
    }
    return [self duo_harness_controllers];
}
@end

@interface GCKeyboard (DuoHarnessKeyboard)
+ (GCKeyboard * _Nullable)duo_harness_coalescedKeyboard;
@end

@implementation GCKeyboard (DuoHarnessKeyboard)
+ (GCKeyboard * _Nullable)duo_harness_coalescedKeyboard {
    @synchronized (GCKeyboard.class) {
        if (gDuoHarnessKeyboardOverride) return gDuoHarnessKeyboard;
    }
    return [self duo_harness_coalescedKeyboard];
}
@end

@interface DuoFakeKeyButton : NSObject
@property (nonatomic, getter=isPressed) BOOL pressed;
@end
@implementation DuoFakeKeyButton
@end

@interface DuoFakeKeyboardInput : NSObject
@property (nonatomic, copy, nullable) GCKeyboardValueChangedHandler keyChangedHandler;
@property (nonatomic, strong) NSMutableDictionary<NSNumber *, DuoFakeKeyButton *> *buttons;
- (DuoFakeKeyButton *)buttonForKeyCode:(GCKeyCode)code;
- (void)setKey:(GCKeyCode)code pressed:(BOOL)pressed;
@end
@implementation DuoFakeKeyboardInput
- (instancetype)init {
    if ((self = [super init])) _buttons = [NSMutableDictionary dictionary];
    return self;
}
- (DuoFakeKeyButton *)buttonForKeyCode:(GCKeyCode)code {
    DuoFakeKeyButton *button = _buttons[@(code)];
    if (!button) { button = [DuoFakeKeyButton new]; _buttons[@(code)] = button; }
    return button;
}
- (void)setKey:(GCKeyCode)code pressed:(BOOL)pressed {
    DuoFakeKeyButton *button = [self buttonForKeyCode:code];
    button.pressed = pressed;
    GCKeyboardValueChangedHandler handler = self.keyChangedHandler;
    if (handler) handler((GCKeyboardInput *)self, (GCDeviceButtonInput *)button, code, pressed);
}
@end

@interface DuoFakeKeyboard : NSObject
@property (nonatomic, strong) dispatch_queue_t handlerQueue;
@property (nonatomic, strong) DuoFakeKeyboardInput *keyboardInput;
@property (nonatomic, copy) NSString *vendorName;
@end
@implementation DuoFakeKeyboard
- (instancetype)init {
    if ((self = [super init])) {
        _keyboardInput = [DuoFakeKeyboardInput new];
        _vendorName = @"Magic Keyboard";
    }
    return self;
}
@end

@interface DuoFakeTouch : NSObject
@property (nonatomic) CGPoint point;
@property (nonatomic) NSTimeInterval timestamp;
@property (nonatomic) UITouchType touchType;
- (CGPoint)locationInView:(UIView *)view;
- (UITouchType)type;
@end

@implementation DuoFakeTouch
- (CGPoint)locationInView:(UIView *)view { (void)view; return self.point; }
- (UITouchType)type { return self.touchType; }
@end

@interface UIView (DuoMenuDragTest)
- (void)dragMenu:(UIPanGestureRecognizer *)pan;
- (void)fadeMenu;
- (void)menuOpen:(BOOL)open;
@end

@interface DuoMenuPan : UIPanGestureRecognizer
@property (nonatomic) CGPoint delta;
@property (nonatomic) UIGestureRecognizerState phase;
@end

@implementation DuoMenuPan
- (UIGestureRecognizerState)state { return self.phase; }
- (CGPoint)translationInView:(UIView *)view { (void)view; return self.delta; }
- (void)setTranslation:(CGPoint)translation inView:(UIView *)view { (void)view; self.delta = translation; }
@end

@interface DuoFakeTouchEvent : UIEvent
@property (nonatomic) NSTimeInterval fakeTime;
@end

@implementation DuoFakeTouchEvent
- (UIEventType)type { return UIEventTypeTouches; }
- (NSTimeInterval)timestamp { return self.fakeTime; }
@end

@interface DuoLiveButton : NSObject
@property (nonatomic, getter=isPressed) BOOL pressed;
- (DuoLiveButton *)pressedInput;
@end
@implementation DuoLiveButton
- (DuoLiveButton *)pressedInput { return self; }
@end

typedef void (^DuoLiveHandler)(id<GCDevicePhysicalInput>, id<GCPhysicalInputElement>);

// Live profiles cannot be constructed through GameController's public snapshot API.
@interface DuoLiveInput : NSObject
@property (nonatomic, copy) DuoLiveHandler elementValueDidChangeHandler;
@property (nonatomic, copy) NSDictionary<NSString *, DuoLiveButton *> *buttons;
@property (nonatomic, copy) NSDictionary<NSString *, GCControllerDirectionPad *> *dpads;
- (void)setPressed:(BOOL)pressed button:(NSString *)name;
- (void)moveX:(float)x y:(float)y;
@end
@implementation DuoLiveInput
- (instancetype)init {
    if ((self = [super init])) {
        NSMutableDictionary *buttons = [NSMutableDictionary dictionary];
        for (NSString *name in @[GCInputButtonA, GCInputButtonB, GCInputButtonX, GCInputButtonY,
                                 GCInputLeftShoulder, GCInputRightShoulder, GCInputButtonMenu, GCInputButtonHome])
            buttons[name] = [DuoLiveButton new];
        _buttons = [buttons copy];
        _dpads = @{ GCInputDirectionPad: [GCController controllerWithExtendedGamepad].extendedGamepad.dpad };
    }
    return self;
}
- (void)setPressed:(BOOL)pressed button:(NSString *)name {
    DuoLiveButton *button = self.buttons[name];
    button.pressed = pressed;
    DuoLiveHandler handler = self.elementValueDidChangeHandler;
    if (handler) handler((id)self, (id)button);
}
- (void)moveX:(float)x y:(float)y {
    GCControllerDirectionPad *stick = self.dpads[GCInputDirectionPad];
    [stick setValueForXAxis:x yAxis:y];
    DuoLiveHandler handler = self.elementValueDidChangeHandler;
    if (handler) handler((id)self, (id)stick);
}
@end

@interface DuoLiveController : NSObject
@property (nonatomic, copy) NSString *productCategory;
@property (nonatomic, readonly) NSString *vendorName;
@property (nonatomic, readonly) GCExtendedGamepad *extendedGamepad;
@property (nonatomic, readonly) GCMotion *motion;
@property (nonatomic, readonly) DuoLiveInput *input;
@property (nonatomic) GCControllerPlayerIndex playerIndex;
- (instancetype)initWithCategory:(NSString *)category;
@end
@implementation DuoLiveController
- (instancetype)initWithCategory:(NSString *)category {
    if ((self = [super init])) {
        _productCategory = [category copy];
        _input = [DuoLiveInput new];
        _playerIndex = GCControllerPlayerIndexUnset;
    }
    return self;
}
- (NSString *)vendorName { return self.productCategory; }
- (GCExtendedGamepad *)extendedGamepad { return nil; }
- (GCMotion *)motion { return nil; }
- (GCDeviceHaptics *)haptics { return nil; }
@end

#if DUO_HARNESS_HAS_NATIVE_POSE_API
@interface DuoFakeHinge : NSObject
@property (nonatomic) NSInteger status;
@property (nonatomic) CGFloat angle;
@end
@implementation DuoFakeHinge
@end

@interface DuoFakeReservedRegion : NSObject
@property (nonatomic) CGRect frame;
@property (nonatomic) UIEdgeInsets margins;
@property (nonatomic, strong) id identifier;
@property (nonatomic, strong) id kind;
@property (nonatomic, getter=isActive) BOOL active;
@end
@implementation DuoFakeReservedRegion
@end

@interface UIViewController (DuoHarnessNativeHingeCallback)
- (void)hingeChanged:(id _Nullable)hinge;
- (void)startGame;
@end

static NSArray<UIViewReservedRegion *> *DuoHarnessReservedRegionsForProbeView(
    id view, SEL selector, UIViewReservedRegionKind *kind, UIViewReservedRegionQueryOptions options) API_AVAILABLE(ios(27.1)) {
    (void)selector;
    (void)kind;
    if (view == gDuoHarnessReservedRegionView) {
        if (options & UIViewReservedRegionQueryOptionsIncludeInactive) {
            gDuoHarnessSawIncludeInactiveDivisionQuery = YES;
            return gDuoHarnessReservedRegion ? @[(UIViewReservedRegion *)gDuoHarnessReservedRegion] : @[];
        }
        return @[];
    }
    return @[];
}

static Class DuoHarnessInstallReservedRegionProbe(UIView *view) API_AVAILABLE(ios(27.1)) {
    Class originalClass = object_getClass(view);
    char className[96];
    snprintf(className, sizeof(className), "DuoHarnessReservedRegionProbe%lu", (unsigned long)++gDuoHarnessProbeViewClassSerial);
    Class probeClass = objc_allocateClassPair(originalClass, className, 0);
    if (!probeClass) return Nil;
    Method queryMethod = class_getInstanceMethod(UIView.class, @selector(reservedRegionsOfKind:options:));
    if (!queryMethod || !class_addMethod(probeClass, @selector(reservedRegionsOfKind:options:),
                                         (IMP)DuoHarnessReservedRegionsForProbeView, method_getTypeEncoding(queryMethod))) {
        objc_disposeClassPair(probeClass);
        return Nil;
    }
    objc_registerClassPair(probeClass);
    object_setClass(view, probeClass);
    return originalClass;
}

#endif

static float gDuoRumble;   // what the vibration output plays for player 1; written on the rumble queue, read after settledRumble has emptied it
static void DuoRumbleSink(const dm_haptic_state *state) { gDuoRumble = state->motor[0].amplitude_low; }

@interface DuoHarnessTests : XCTestCase
@property (nonatomic, strong) id savedLayout;
@property (nonatomic, strong) id savedMenuPosition;
@property (nonatomic, strong) NSDictionary<NSString *, id> *savedPadCustom;
@property (nonatomic) BOOL controllerListOverridden;
@property (nonatomic) BOOL keyboardOverridden;
- (void)setHarnessControllers:(NSArray<GCController *> * _Nullable)controllers notification:(NSNotificationName _Nullable)notification;
- (void)setHarnessKeyboard:(DuoFakeKeyboard * _Nullable)keyboard notification:(NSNotificationName _Nullable)notification object:(id _Nullable)object;
- (UIViewController *)harnessRootViewController;
- (CGPoint)faceAIn:(DmLayout)layout bounds:(CGRect)bounds;
- (void)waitForView:(UIView *)view hidden:(BOOL)hidden;
@end

@implementation DuoHarnessTests
- (void)setUp {
    [super setUp];
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    self.savedLayout = [defaults objectForKey:@"DmPadLayout"];
    self.savedMenuPosition = [defaults objectForKey:@"DmMenuPosition"];
    [defaults removeObjectForKey:@"DmMenuPosition"];
    NSMutableDictionary *savedCustom = [NSMutableDictionary dictionary];
    for (NSString *key in @[@"DmPadSwapFace", @"DmPadShow", @"DmPadScale", @"DmPadOpacity"]) {
        id val = [defaults objectForKey:key];
        if (val) savedCustom[key] = val;
        [defaults removeObjectForKey:key];
    }
    self.savedPadCustom = savedCustom;
    [defaults setObject:@1 forKey:@"DmPadLayout"];
    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
    [self setHarnessKeyboard:nil notification:GCKeyboardDidDisconnectNotification object:nil];
    duo_harness_clear();
}

- (void)tearDown {
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    if (self.savedLayout) [defaults setObject:self.savedLayout forKey:@"DmPadLayout"];
    else [defaults removeObjectForKey:@"DmPadLayout"];
    if (self.savedMenuPosition) [defaults setObject:self.savedMenuPosition forKey:@"DmMenuPosition"];
    else [defaults removeObjectForKey:@"DmMenuPosition"];
    for (NSString *key in @[@"DmPadSwapFace", @"DmPadShow", @"DmPadScale", @"DmPadOpacity"]) {
        id val = self.savedPadCustom[key];
        if (val) [defaults setObject:val forKey:key];
        else [defaults removeObjectForKey:key];
    }
    if (self.keyboardOverridden) {
        @synchronized (GCKeyboard.class) {
            Method original = class_getClassMethod(GCKeyboard.class, @selector(coalescedKeyboard));
            Method replacement = class_getClassMethod(GCKeyboard.class, @selector(duo_harness_coalescedKeyboard));
            method_exchangeImplementations(original, replacement);
            gDuoHarnessKeyboard = nil;
            gDuoHarnessKeyboardOverride = NO;
            gDuoHarnessKeyboardSwizzleInstalled = NO;
        }
        self.keyboardOverridden = NO;
    }
    if (self.controllerListOverridden) {
        @synchronized (GCController.class) {
            Method original = class_getClassMethod(GCController.class, @selector(controllers));
            Method replacement = class_getClassMethod(GCController.class, @selector(duo_harness_controllers));
            method_exchangeImplementations(original, replacement);
            gDuoHarnessControllers = nil;
            gDuoHarnessControllerSwizzleInstalled = NO;
        }
        self.controllerListOverridden = NO;
    }
    [super tearDown];
}

- (void)setHarnessControllers:(NSArray<GCController *> * _Nullable)controllers notification:(NSNotificationName _Nullable)notification {
    @synchronized (GCController.class) {
        if (!gDuoHarnessControllerSwizzleInstalled) {
            Method original = class_getClassMethod(GCController.class, @selector(controllers));
            Method replacement = class_getClassMethod(GCController.class, @selector(duo_harness_controllers));
            method_exchangeImplementations(original, replacement);
            gDuoHarnessControllerSwizzleInstalled = YES;
            self.controllerListOverridden = YES;
        }
        gDuoHarnessControllers = [controllers copy];
    }
    if (notification) [[NSNotificationCenter defaultCenter] postNotificationName:notification object:nil];
}

- (void)setHarnessKeyboard:(DuoFakeKeyboard * _Nullable)keyboard notification:(NSNotificationName _Nullable)notification object:(id _Nullable)object {
    @synchronized (GCKeyboard.class) {
        if (!gDuoHarnessKeyboardSwizzleInstalled) {
            Method original = class_getClassMethod(GCKeyboard.class, @selector(coalescedKeyboard));
            Method replacement = class_getClassMethod(GCKeyboard.class, @selector(duo_harness_coalescedKeyboard));
            method_exchangeImplementations(original, replacement);
            gDuoHarnessKeyboardSwizzleInstalled = YES;
            self.keyboardOverridden = YES;
        }
        gDuoHarnessKeyboard = (GCKeyboard *)keyboard;
        gDuoHarnessKeyboardOverride = YES;
    }
    if (notification) [[NSNotificationCenter defaultCenter] postNotificationName:notification object:object];
}

- (void)waitForView:(UIView *)view hidden:(BOOL)hidden {
    NSPredicate *predicate = [NSPredicate predicateWithBlock:^BOOL(UIView *candidate, NSDictionary *bindings) {
        (void)bindings;
        return candidate.hidden == hidden;
    }];
    XCTNSPredicateExpectation *expectation = [[XCTNSPredicateExpectation alloc] initWithPredicate:predicate object:view];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[expectation] timeout:5.0], XCTWaiterResultCompleted);
}

- (void)deliverSnapshotChangeFor:(GCController *)controller button:(GCControllerButtonInput *)button value:(float)value {
    [button setValue:value];
    GCExtendedGamepad *profile = controller.extendedGamepad;
    GCExtendedGamepadValueChangedHandler handler = profile.valueChangedHandler;
    if (handler) handler(profile, button);
}

- (void)testPortraitSeparatesAcrossHingeStatesAndUsesNativeDivision {
    CGRect landscape = CGRectMake(0, 0, 844, 390);
    DmLayout overlay = dm_layout(landscape, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    XCTAssertFalse(overlay.separated);
    XCTAssertTrue(CGRectEqualToRect(overlay.controls, landscape));
    XCTAssertEqualWithAccuracy(overlay.game.size.width / overlay.game.size.height, 16.0 / 9.0, 0.001);

    CGRect portrait = CGRectMake(0, 0, 390, 844);
    UIEdgeInsets safe = UIEdgeInsetsMake(59, 0, 34, 0);
    CGRect division = CGRectMake(0, 400, 390, 24);
    DmLayout separated = dm_layout(portrait, safe, NO, division, DM_PICTURE_16_9);
    XCTAssertTrue(separated.separated, @"Portrait uses a valid native horizontal division even with no confirmed hinge state");
    XCTAssertEqualWithAccuracy(CGRectGetMinY(separated.game), 119, 1);
    XCTAssertLessThanOrEqual(CGRectGetMaxY(separated.game), CGRectGetMinY(division));
    XCTAssertTrue(CGRectEqualToRect(separated.controls, CGRectMake(0, 424, 390, 420)));
    XCTAssertLessThanOrEqual(CGRectGetMaxY(separated.game), CGRectGetMinY(separated.controls), @"Video and controls must not overlap");

    DmLayout clipped = dm_layout(portrait, safe, NO, CGRectMake(-50, 400, 500, 24), DM_PICTURE_16_9);
    XCTAssertTrue(clipped.separated, @"A division that partially overlaps the view still separates its visible panels");
    XCTAssertEqualWithAccuracy(CGRectGetMinY(clipped.controls), 424, 0.001);
    XCTAssertEqualWithAccuracy(clipped.controls.size.width, portrait.size.width, 0.001);
    DmLayout flat = dm_layout(portrait, safe, NO, CGRectMake(0, 300, 390, 0), DM_PICTURE_16_9);
    XCTAssertTrue(flat.separated, @"A zero-height native division remains a useful split boundary");
    XCTAssertEqualWithAccuracy(CGRectGetMinY(flat.controls), 300, 0.001, @"Prefer a valid native split away from the fallback midpoint");
    XCTAssertLessThanOrEqual(CGRectGetMaxY(flat.game), 300);
    XCTAssertTrue(dm_layout(portrait, safe, YES, division, DM_PICTURE_16_9).separated, @"A partially-open display can use the same portrait split");
    XCTAssertTrue(dm_layout(portrait, safe, NO, CGRectNull, DM_PICTURE_16_9).separated, @"Portrait without a division still uses a midpoint split");
    XCTAssertTrue(dm_layout(portrait, safe, YES, CGRectMake(500, 400, 500, 24), DM_PICTURE_16_9).separated, @"Invalid native regions fall back to a portrait split");
    XCTAssertTrue(dm_layout(portrait, safe, NO, CGRectMake(180, 0, 24, 844), DM_PICTURE_16_9).separated, @"A vertical region falls back to a portrait split");
}

- (void)testPortraitFallbackFitsVideoAndControlsWithinSafeAreasAtNarrowSizes {
    const CGRect sizes[] = {CGRectMake(0, 0, 390, 844), CGRectMake(0, 0, 320, 568)};
    const UIEdgeInsets insets[] = {UIEdgeInsetsMake(59, 0, 34, 0), UIEdgeInsetsMake(50, 0, 24, 0)};
    for (NSUInteger i = 0; i < 2; i++) {
        CGRect bounds = sizes[i];
        CGFloat splitY = CGRectGetMidY(bounds);
        CGRect safe = UIEdgeInsetsInsetRect(bounds, insets[i]);
        DmLayout layout = dm_layout(bounds, insets[i], NO, CGRectNull, DM_PICTURE_16_9);
        XCTAssertTrue(layout.separated);
        XCTAssertTrue(CGRectEqualToRect(layout.controls, CGRectMake(0, splitY, bounds.size.width, bounds.size.height - splitY)));
        XCTAssertEqualWithAccuracy(layout.game.size.width / layout.game.size.height, 16.0 / 9.0, 0.001);
        XCTAssertGreaterThanOrEqual(CGRectGetMinY(layout.game), CGRectGetMinY(safe));
        XCTAssertLessThanOrEqual(CGRectGetMaxY(layout.game), splitY);
        XCTAssertLessThanOrEqual(CGRectGetMaxY(layout.game), CGRectGetMinY(layout.controls), @"The midpoint boundary leaves no video/control overlap");
    }
}

- (void)testLandscapeUsesOverlayExceptForPartiallyOpenNativeDivision {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout overlay = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    XCTAssertFalse(overlay.separated);
    XCTAssertTrue(CGRectEqualToRect(overlay.controls, bounds));
    XCTAssertTrue(CGRectEqualToRect(overlay.game, dm_aspect_fit(bounds, DM_PICTURE_16_9)));
    XCTAssertFalse(dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectMake(0, 180, 844, 24), DM_PICTURE_16_9).separated,
                   @"A fully-open landscape display retains the overlay layout");
    CGRect division = CGRectMake(0, 180, 844, 24);
    DmLayout separated = dm_layout(bounds, UIEdgeInsetsZero, YES, division, DM_PICTURE_16_9);
    XCTAssertTrue(separated.separated,
                  @"A landscape split still requires a partially-open hinge and a valid native division");
    XCTAssertEqualWithAccuracy(CGRectGetMaxY(separated.game), 180, 1);
    XCTAssertEqualWithAccuracy(CGRectGetMinY(separated.controls), 204, 0.001,
                               @"Keep the full reserved gap between video and controls");
    XCTAssertLessThanOrEqual(CGRectGetMaxY(separated.game), CGRectGetMinY(separated.controls));
}

- (void)testPortraitWithoutHingeStatusStillSplitsVideoAboveControls {
    DmLayout layout = dm_layout(CGRectMake(0, 0, 390, 844), UIEdgeInsetsMake(59, 0, 34, 0), NO, CGRectNull, DM_PICTURE_16_9);
    XCTAssertTrue(layout.separated);
    XCTAssertTrue(CGRectEqualToRect(layout.controls, CGRectMake(0, 422, 390, 422)));
    XCTAssertLessThanOrEqual(CGRectGetMaxY(layout.game), CGRectGetMinY(layout.controls));
}

- (void)testPortraitControlsUseAnchoredGroupsWithASeparatedThreeDimensionalLeftPair {
    struct { CGRect bounds; UIEdgeInsets insets; CGRect division; } cases[] = {
        {CGRectMake(0, 0, 669, 951), UIEdgeInsetsMake(62, 0, 34, 0), CGRectMake(0, 455.5, 669, 40)},
        {CGRectMake(0, 0, 390, 844), UIEdgeInsetsMake(59, 0, 34, 0), CGRectNull},
        {CGRectMake(0, 0, 320, 568), UIEdgeInsetsMake(50, 0, 24, 0), CGRectNull},
    };
    for (NSUInteger i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        CGRect bounds = cases[i].bounds;
        DmLayout layout = [self portraitControlLayoutForBounds:bounds insets:cases[i].insets division:cases[i].division];
        XCTAssertTrue(layout.separated, @"Portrait case %lu must expose a controls panel", (unsigned long)i);
        XCTAssertLessThanOrEqual(CGRectGetMaxY(layout.game), CGRectGetMinY(layout.controls),
                                 @"Video and controls must remain disjoint in portrait case %lu", (unsigned long)i);
        UIView *pad = [self padForLayout:layout bounds:bounds];

        CGRect lower = layout.controls;
        CGFloat u = MIN(MIN(lower.size.height / 430.0, lower.size.width / 700.0), 1.3);
        CGPoint leftAnchor = CGPointMake(CGRectGetMinX(lower) + 0.28 * lower.size.width,
                                         CGRectGetMinY(lower) + 0.58 * lower.size.height);
        CGPoint rightAnchor = CGPointMake(CGRectGetMinX(lower) + 0.72 * lower.size.width, leftAnchor.y);
        CGRect stickRing = [self largestShapePathBoundsInLayer:pad.layer];
        CGPoint renderedStick = CGPointMake(CGRectGetMidX(stickRing), CGRectGetMidY(stickRing));
        CGPoint expectedStick = CGPointMake(leftAnchor.x - (48 * u + 6 * u), leftAnchor.y);
        XCTAssertEqualWithAccuracy(renderedStick.x, expectedStick.x, 0.5,
                                   @"The 3D joystick should sit left of the D-pad with their pair centered at the left anchor (case %lu)", (unsigned long)i);
        XCTAssertEqualWithAccuracy(renderedStick.y, expectedStick.y, 0.5);

        CGPoint faces = [self faceDiamondCenterInPad:pad];
        XCTAssertEqualWithAccuracy(faces.x, rightAnchor.x, 0.5,
                                   @"The ABXY diamond should be centered at the right portrait anchor (case %lu)", (unsigned long)i);
        XCTAssertEqualWithAccuracy(faces.y, rightAnchor.y, 0.5);

        CGPoint dpadCenter = CGPointMake(leftAnchor.x + (77 * u + 6 * u), leftAnchor.y);
        CGFloat artGap = dpadCenter.x - 48 * u - CGRectGetMaxX(stickRing);
        XCTAssertEqualWithAccuracy(artGap, 12 * u, 0.5,
                                   @"The rendered joystick and D-pad hit center should preserve a 12 scaled-point gap (case %lu)", (unsigned long)i);
        DuoFakeTouch *right = [self touchAt:CGPointMake(dpadCenter.x + 0.6 * 48 * u, dpadCenter.y) time:1];
        [self beginTouches:@[right] onPad:pad];
        XCTAssertEqual(duo_harness_input().buttons, DM_BTN_RIGHT,
                       @"The D-pad hit target should share its specified portrait position (case %lu)", (unsigned long)i);
        [self endTouches:@[right] onPad:pad cancelled:NO];

        XCTAssertGreaterThanOrEqual(CGRectGetMinX(stickRing), CGRectGetMinX(lower) - 0.5,
                                    @"The joystick remains inside the lower safe area (case %lu)", (unsigned long)i);
        XCTAssertLessThanOrEqual(CGRectGetMaxX(stickRing), CGRectGetMaxX(lower) + 0.5,
                                 @"The joystick remains inside the lower safe area (case %lu)", (unsigned long)i);
        XCTAssertGreaterThanOrEqual(faces.x - 77 * u, CGRectGetMinX(lower) - 0.5,
                                    @"The face cluster's expanded targets remain inside the lower safe area (case %lu)", (unsigned long)i);
        XCTAssertLessThanOrEqual(faces.x + 77 * u, CGRectGetMaxX(lower) + 0.5,
                                 @"The face cluster's expanded targets remain inside the lower safe area (case %lu)", (unsigned long)i);
    }
}

- (void)testPortraitStickWithoutDpadCentersOnLeftAnchorAndKeepsDpadInactive {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    UIEdgeInsets insets = UIEdgeInsetsMake(59, 0, 34, 0);
    DmLayout layout = [self portraitControlLayoutForBounds:bounds insets:insets division:CGRectNull];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    dm_pad_control_set(1, false);
    [pad layoutIfNeeded];

    CGRect lower = layout.controls;
    CGFloat u = MIN(MIN(lower.size.height / 430.0, lower.size.width / 700.0), 1.3);
    CGPoint leftAnchor = CGPointMake(CGRectGetMinX(lower) + 0.28 * lower.size.width,
                                     CGRectGetMinY(lower) + 0.58 * lower.size.height);
    CGPoint rightAnchor = CGPointMake(CGRectGetMinX(lower) + 0.72 * lower.size.width, leftAnchor.y);
    CGRect stickRing = [self largestShapePathBoundsInLayer:pad.layer];
    XCTAssertEqualWithAccuracy(CGRectGetMidX(stickRing), leftAnchor.x, 0.5,
                               @"With D-pad hidden, the left stick itself occupies the left portrait anchor");
    XCTAssertEqualWithAccuracy(CGRectGetMidY(stickRing), leftAnchor.y, 0.5);
    CGPoint faces = [self faceDiamondCenterInPad:pad];
    XCTAssertEqualWithAccuracy(faces.x, rightAnchor.x, 0.5);
    XCTAssertEqualWithAccuracy(faces.y, rightAnchor.y, 0.5);

    DuoFakeTouch *stick = [self touchAt:leftAnchor time:1];
    [self beginTouches:@[stick] onPad:pad];
    [self moveTouch:stick to:CGPointMake(leftAnchor.x + 30 * u, leftAnchor.y) onPad:pad];
    XCTAssertGreaterThan(duo_harness_input().lx, 0,
                         @"A touch at the visible left stick must drive the left-stick mapping");
    [self endTouches:@[stick] onPad:pad cancelled:NO];

    CGPoint hiddenDpad = CGPointMake(leftAnchor.x + (77 + 6 + 0.6 * 48) * u, leftAnchor.y);
    DuoFakeTouch *dpad = [self touchAt:hiddenDpad time:2];
    [self beginTouches:@[dpad] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons & DM_BTN_RIGHT, 0,
                   @"A hidden D-pad must not respond at its paired portrait position");
    [self endTouches:@[dpad] onPad:pad cancelled:NO];
}

- (void)testPortraitThreeDimensionalAnchorsKeepStickDpadFaceAndGameTouchesIndependent {
    CGRect bounds = CGRectMake(0, 0, 669, 951);
    UIEdgeInsets insets = UIEdgeInsetsMake(62, 0, 34, 0);
    DmLayout layout = [self portraitControlLayoutForBounds:bounds insets:insets division:CGRectMake(0, 455.5, 669, 40)];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGRect lower = layout.controls;
    CGFloat u = MIN(MIN(lower.size.height / 430.0, lower.size.width / 700.0), 1.3);
    CGPoint leftAnchor = CGPointMake(CGRectGetMinX(lower) + 0.28 * lower.size.width,
                                     CGRectGetMinY(lower) + 0.58 * lower.size.height);
    CGPoint stickCenter = CGPointMake(leftAnchor.x - 54 * u, leftAnchor.y);
    CGPoint dpadCenter = CGPointMake(leftAnchor.x + 83 * u, leftAnchor.y);
    CGPoint faceA = CGPointMake(CGRectGetMinX(lower) + 0.72 * lower.size.width + 50 * u, leftAnchor.y);
    CGPoint video = CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game));
    DuoFakeTouch *stick = [self touchAt:stickCenter time:1];
    DuoFakeTouch *right = [self touchAt:CGPointMake(dpadCenter.x + 0.6 * 48 * u, dpadCenter.y) time:1];
    DuoFakeTouch *a = [self touchAt:faceA time:1];
    DuoFakeTouch *game = [self touchAt:video time:1];

    [self beginTouches:@[stick, right, a, game] onPad:pad];
    [self moveTouch:stick to:CGPointMake(stickCenter.x + 30 * u, stickCenter.y) onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertGreaterThan(input.lx, 0, @"The stick touch should remain owned while three other touches begin");
    XCTAssertEqual(input.buttons & (DM_BTN_RIGHT | DM_BTN_A), DM_BTN_RIGHT | DM_BTN_A,
                   @"D-pad and ABXY retain separate button ownership");
    XCTAssertEqual(input.touch_count, 1, @"The game viewport keeps its own touch slot alongside the controls");
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
    [self endTouches:@[stick, right, a, game] onPad:pad cancelled:NO];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0);
    XCTAssertEqual(input.touch_count, 0);
}

- (void)testLandscapeControlAnchorsAndMultitouchKeepTheirExistingLayout {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    XCTAssertFalse(layout.separated, @"Landscape keeps the overlay layout");
    XCTAssertTrue(CGRectEqualToRect(layout.game, dm_aspect_fit(bounds, DM_PICTURE_16_9)));
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGFloat u = MIN(bounds.size.height / 430.0, 1.3);
    CGRect stickRing = [self largestShapePathBoundsInLayer:pad.layer];
    XCTAssertEqualWithAccuracy(CGRectGetMidX(stickRing), 81 * u, 0.5);
    XCTAssertEqualWithAccuracy(CGRectGetMidY(stickRing), bounds.size.height - 82 * u, 0.5);
    CGPoint faces = [self faceDiamondCenterInPad:pad];
    XCTAssertEqualWithAccuracy(faces.x, bounds.size.width - 81 * u, 0.5);
    XCTAssertEqualWithAccuracy(faces.y, bounds.size.height - 82 * u, 0.5);

    CGPoint stickCenter = CGPointMake(81 * u, bounds.size.height - 82 * u);
    CGPoint dpadCenter = CGPointMake(231 * u, bounds.size.height - 64 * u);
    CGPoint aCenter = [self faceAIn:layout bounds:bounds];
    CGPoint video = CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game));
    DuoFakeTouch *stick = [self touchAt:stickCenter time:1];
    DuoFakeTouch *right = [self touchAt:CGPointMake(dpadCenter.x + 0.6 * 48 * u, dpadCenter.y) time:1];
    DuoFakeTouch *a = [self touchAt:aCenter time:1];
    DuoFakeTouch *game = [self touchAt:video time:1];
    [self beginTouches:@[stick, right, a, game] onPad:pad];
    [self moveTouch:stick to:CGPointMake(stickCenter.x + 30 * u, stickCenter.y) onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertGreaterThan(input.lx, 0);
    XCTAssertEqual(input.buttons & (DM_BTN_RIGHT | DM_BTN_A), DM_BTN_RIGHT | DM_BTN_A);
    XCTAssertEqual(input.touch_count, 1);
    [self endTouches:@[stick, right, a, game] onPad:pad cancelled:NO];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0);
    XCTAssertEqual(input.touch_count, 0);
}

- (void)testTallerPictureFillsAScreenOfItsShape {
    // A sized vi::CreateLayer at 1920x1344 fills an unfolded iPhone Duo's matching landscape view
    CGFloat tall = 1920.0 / 1344.0;
    CGRect bounds = CGRectMake(0, 0, 1000, 700);
    DmLayout fit = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, tall);
    XCTAssertTrue(CGRectEqualToRect(fit.game, bounds), @"Fit fills the screen with the picture of its shape: %@", NSStringFromCGRect(fit.game));
    XCTAssertEqualWithAccuracy(dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9).game.size.height, 562.5, 0.001, @"A 16:9 picture leaves bars");
    CGPoint top = dm_game_touch_point(fit.game, CGPointMake(500, 0));
    XCTAssertEqualWithAccuracy(top.y, 0, 0.0001, @"The view's top edge is the picture's top edge");
    CGPoint outside = dm_game_touch_point(fit.game, CGPointMake(-50, 900));
    XCTAssertEqualWithAccuracy(outside.x, 0, 0.0001);
    XCTAssertEqualWithAccuracy(outside.y, 0.999, 0.0001);
    CGRect phone = CGRectMake(0, 0, 844, 390);
    CGRect wide = dm_layout(phone, UIEdgeInsetsZero, NO, CGRectNull, tall).game;
    XCTAssertEqualWithAccuracy(wide.size.height, 390, 0.001, @"A wider screen fits the taller picture by its height");
    XCTAssertEqualWithAccuracy(wide.size.width / wide.size.height, tall, 0.01, @"Never stretched");
}

- (void)testCustomPictureKeepsAspectAndControlsAndBoundsItsTravel {
    CGRect bounds = CGRectMake(12, 20, 1133, 744);
    CGFloat aspect = 1920.0 / 1344.0;
    DmLayout fit = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, aspect);
    DmLayout custom = dm_layout_custom_picture(fit, bounds, 0.2, -2, 2);
    XCTAssertTrue(custom.customPicture);
    XCTAssertTrue(CGRectEqualToRect(custom.controls, fit.controls));
    XCTAssertEqualWithAccuracy(custom.game.size.width, fit.game.size.width * 0.6, 0.001);
    XCTAssertEqualWithAccuracy(custom.game.size.width / custom.game.size.height, aspect, 0.001);
    XCTAssertEqualWithAccuracy(CGRectGetMinX(custom.game), CGRectGetMinX(bounds), 0.001);
    XCTAssertEqualWithAccuracy(CGRectGetMaxY(custom.game), CGRectGetMaxY(bounds), 0.001);
    DmLayout centered = dm_layout_custom_picture(fit, bounds, NAN, NAN, INFINITY);
    XCTAssertTrue(CGSizeEqualToSize(centered.game.size, fit.game.size));
    XCTAssertEqualWithAccuracy(CGRectGetMidX(centered.game), CGRectGetMidX(bounds), 0.001);
    XCTAssertEqualWithAccuracy(CGRectGetMidY(centered.game), CGRectGetMidY(bounds), 0.001);

    CGRect portrait = CGRectMake(0, 0, 390, 844);
    DmLayout split = dm_layout(portrait, UIEdgeInsetsZero, NO, CGRectNull, aspect);
    XCTAssertTrue(CGRectEqualToRect(dm_layout_custom_picture(split, portrait, 0.6, 1, 1).game, split.game));
    DmLayout tabletop = dm_layout(bounds, UIEdgeInsetsZero, YES, CGRectMake(12, 320, 1133, 24), aspect);
    XCTAssertTrue(tabletop.separated);
    XCTAssertTrue(CGRectEqualToRect(dm_layout_custom_picture(tabletop, bounds, 0.6, 1, 1).game, tabletop.game));
}

- (void)testCustomPictureTouchesFollowTheOffsetViewport {
    CGRect bounds = CGRectMake(0, 0, 1133, 744);
    DmLayout fit = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    DmLayout custom = dm_layout_custom_picture(fit, bounds, 0.6, -0.25, 0.5);
    XCTAssertTrue(CGPointEqualToPoint([self faceAIn:custom bounds:bounds], [self faceAIn:fit bounds:bounds]));
    UIView *pad = [self padForLayout:custom bounds:bounds];
    CGRect rect = custom.game;
    DuoFakeTouch *bar = [self touchAt:CGPointMake(CGRectGetMidX(rect), CGRectGetMinY(rect) - 40) time:1];
    DuoFakeTouch *game = [self touchAt:CGPointMake(CGRectGetMinX(rect) + rect.size.width * 0.25, CGRectGetMidY(rect)) time:1];
    [self beginTouches:@[bar, game] onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.25, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
    [self endTouches:@[bar, game] onPad:pad cancelled:NO];
    XCTAssertEqual(duo_harness_input().touch_count, 0);
}

- (void)testProductionRootFollowsThePresentedPictureShape {
    UIViewController *root = [self harnessRootViewController];
    UIView *game = [root valueForKey:@"game"];
    front_picture_shape(1920, 1344);
    XCTestExpectation *applied = [self expectationWithDescription:@"shape applied"];
    dispatch_async(dispatch_get_main_queue(), ^{ [applied fulfill]; });
    [self waitForExpectations:@[applied] timeout:2];
    [root.view layoutIfNeeded];
    BOOL portrait = root.view.bounds.size.height > root.view.bounds.size.width;
    XCTAssertEqualWithAccuracy(game.frame.size.width / game.frame.size.height, 1920.0 / 1344.0, 0.01, @"The game's view takes the presented shape: %@", NSStringFromCGRect(game.frame));
    if (!portrait) XCTAssertEqualWithAccuracy(game.frame.size.height, root.view.bounds.size.height, 1.0);
    front_picture_shape(1920, 1080);   // back to 16:9 for the other tests
    XCTestExpectation *restored = [self expectationWithDescription:@"16:9 restored"];
    dispatch_async(dispatch_get_main_queue(), ^{ [restored fulfill]; });
    [self waitForExpectations:@[restored] timeout:2];
    [root.view layoutIfNeeded];
    XCTAssertEqualWithAccuracy(game.frame.size.width / game.frame.size.height, 16.0 / 9.0, 0.01);
}

- (void)testSmallSeparatedHitTargetsMeetMinimumsWithoutGrowingArtwork {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGFloat u = MIN(MIN(layout.controls.size.height / 430.0, layout.controls.size.width / 700.0), 1.3);
    XCTAssertEqualWithAccuracy(u, 390.0 / 700.0, 0.001);

    // Probe just inside 44 pt face targets, inward from each visible button center. The
    // expected button remains the nearest target even where neighboring target circles overlap.
    NSArray<NSString *> *faces = @[@"A", @"B", @"X", @"Y"];
    const uint64_t faceBits[] = {DM_BTN_A, DM_BTN_B, DM_BTN_X, DM_BTN_Y};
    const CGPoint faceOffsets[] = {{-21.5, 0}, {0, -21.5}, {0, 21.5}, {21.5, 0}};
    for (NSUInteger i = 0; i < faces.count; i++) {
        NSString *name = faces[i];
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        CGPoint probe = CGPointMake(center.x + faceOffsets[i].x, center.y + faceOffsets[i].y);
        XCTAssertLessThan([self controlPathBoundsNamed:name inPad:pad].size.width, 44);
        XCTAssertFalse([self controlNamed:name containsPoint:probe inPad:pad], @"%@ artwork should keep its scaled visual size", name);
        [self assertButton:faceBits[i] at:probe onPad:pad time:10 + i];
    }

    // Shoulder buttons, triggers, and stick clicks are frequent 44 pt targets too.
    NSArray<NSString *> *wideButtons = @[@"ZL", @"L", @"ZR", @"R", @"L3", @"R3"];
    const uint64_t wideBits[] = {DM_BTN_ZL, DM_BTN_L, DM_BTN_ZR, DM_BTN_R, DM_BTN_LS, DM_BTN_RS};
    // Probe outward on corner controls that overlap expanded L3/R3 targets.
    const CGPoint wideOffsets[] = {{0, -21.5}, {0, 21.5}, {0, -21.5}, {0, 21.5}, {21.5, 0}, {-21.5, 0}};
    for (NSUInteger i = 0; i < wideButtons.count; i++) {
        NSString *name = wideButtons[i];
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        CGPoint probe = CGPointMake(center.x + wideOffsets[i].x, center.y + wideOffsets[i].y);
        XCTAssertLessThan([self controlPathBoundsNamed:name inPad:pad].size.width, 44);
        XCTAssertFalse([self controlNamed:name containsPoint:probe inPad:pad], @"%@ artwork should keep its scaled visual size", name);
        [self assertButton:wideBits[i] at:probe onPad:pad time:20 + i];
    }

    // Minus/plus use 28 pt targets. Their vertical probe is outside the drawn pill.
    NSArray<NSString *> *menuButtons = @[@"−", @"+"];
    const uint64_t menuBits[] = {DM_BTN_MINUS, DM_BTN_PLUS};
    for (NSUInteger i = 0; i < menuButtons.count; i++) {
        NSString *name = menuButtons[i];
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        CGPoint probe = CGPointMake(center.x, center.y + 13.25);
        XCTAssertLessThan([self controlPathBoundsNamed:name inPad:pad].size.height, 28);
        XCTAssertFalse([self controlNamed:name containsPoint:probe inPad:pad], @"%@ artwork should keep its scaled visual size", name);
        [self assertButton:menuBits[i] at:probe onPad:pad time:30 + i];
    }

    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint menuProbe = CGPointMake(menu.center.x, menu.center.y + 13.7);
    XCTAssertLessThan(menu.bounds.size.width, 28);
    XCTAssertFalse(CGRectContainsPoint(menu.frame, menuProbe), @"The menu button's artwork keeps its scaled size");
    XCTAssertEqual([pad hitTest:menuProbe withEvent:nil], menu, @"Its 44 pt target answers outside the drawn circle");
}

- (void)testExpandedTargetsRemainReachableWithinSafeAreaInNarrowSeparated {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    // Model a 16 pt side safe area and 34 pt bottom safe area without depending on
    // the simulator's current display insets.
    layout.controls = CGRectMake(16, CGRectGetMinY(layout.controls), bounds.size.width - 32,
                                 CGRectGetHeight(layout.controls) - 34);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGRect controls = layout.controls;

    for (NSString *name in @[@"A", @"B", @"X", @"Y"]) {
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        XCTAssertGreaterThanOrEqual(center.x - 22, CGRectGetMinX(controls) - 0.01);
        XCTAssertLessThanOrEqual(center.x + 22, CGRectGetMaxX(controls) + 0.01);
        XCTAssertGreaterThanOrEqual(center.y - 22, CGRectGetMinY(controls) - 0.01);
        XCTAssertLessThanOrEqual(center.y + 22, CGRectGetMaxY(controls) + 0.01);
    }
    for (NSString *name in @[@"ZL", @"L", @"ZR", @"R", @"L3", @"R3"]) {
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        XCTAssertGreaterThanOrEqual(center.x - 22, CGRectGetMinX(controls) - 0.01);
        XCTAssertLessThanOrEqual(center.x + 22, CGRectGetMaxX(controls) + 0.01);
        XCTAssertGreaterThanOrEqual(center.y - 22, CGRectGetMinY(controls) - 0.01);
        XCTAssertLessThanOrEqual(center.y + 22, CGRectGetMaxY(controls) + 0.01);
    }

    CGPoint a = [self controlCenterNamed:@"A" inPad:pad];
    CGPoint b = [self controlCenterNamed:@"B" inPad:pad];
    DuoFakeTouch *right = [self touchAt:CGPointMake(a.x + 21.5, a.y) time:1];
    [self beginTouches:@[right] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [self endTouches:@[right] onPad:pad cancelled:NO];
    DuoFakeTouch *bottom = [self touchAt:CGPointMake(b.x, b.y + 21.5) time:2];
    [self beginTouches:@[bottom] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_B);
    [self endTouches:@[bottom] onPad:pad cancelled:NO];

    CGPoint zl = [self controlCenterNamed:@"ZL" inPad:pad];
    DuoFakeTouch *left = [self touchAt:CGPointMake(zl.x - 21.5, zl.y) time:3];
    [self beginTouches:@[left] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_ZL);
    [self endTouches:@[left] onPad:pad cancelled:NO];

    UIButton *menu = [self menuButtonInPad:pad];
    XCTAssertEqual([pad hitTest:CGPointMake(menu.center.x, CGRectGetMinY(controls) + 0.8) withEvent:nil], menu, @"The menu button stays reachable at the safe top edge");
}

- (void)testFaceTargetsKeepTheirMultiButtonSlideBehavior {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGPoint a = [self controlCenterNamed:@"A" inPad:pad];
    CGPoint b = [self controlCenterNamed:@"B" inPad:pad];
    DuoFakeTouch *touch = [self touchAt:a time:1];

    [self beginTouches:@[touch] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [self moveTouch:touch to:CGPointMake((a.x + b.x) / 2, (a.y + b.y) / 2) onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A | DM_BTN_B,
                   @"A face touch near two enlarged targets should preserve the intentional union");
    [self moveTouch:touch to:b onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_B);
    [self endTouches:@[touch] onPad:pad cancelled:NO];
    XCTAssertEqual(duo_harness_input().buttons, 0);
}

- (void)testOverlappingLockedButtonTargetsChooseNearestAndStayLocked {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    UIView *pad = [self padForLayout:[self separatedLayout:bounds] bounds:bounds];
    CGPoint zl = [self controlCenterNamed:@"ZL" inPad:pad];
    CGPoint ls = [self controlCenterNamed:@"L3" inPad:pad];
    CGPoint nearerToL3 = CGPointMake(zl.x + (ls.x - zl.x) * 0.6, zl.y);
    DuoFakeTouch *touch = [self touchAt:nearerToL3 time:1];

    [self beginTouches:@[touch] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_LS,
                   @"When enlarged shoulder/click targets overlap, the nearest normalized target wins");
    [self moveTouch:touch to:zl onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_LS,
                   @"A regular button stays owned by the touch-down selection while the finger moves");
    [self endTouches:@[touch] onPad:pad cancelled:NO];
    XCTAssertEqual(duo_harness_input().buttons, 0);
}

- (void)testMenuButtonAndMinusOverlapUseNearestTargetThenKeepOwnership {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    UIView *pad = [self padForLayout:[self separatedLayout:bounds] bounds:bounds];
    CGPoint minus = [self controlCenterNamed:@"−" inPad:pad];
    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint m = menu.center;
    XCTAssertEqual([pad hitTest:minus withEvent:nil], pad, @"− at its own centre belongs to the pad");
    XCTAssertEqual([pad hitTest:m withEvent:nil], menu);
    UIView *last = pad; int flips = 0;
    for (int i = 0; i <= 40; i++) {   // from − to the menu button: the nearer normalized target wins, so the owner changes once
        CGPoint p = CGPointMake(minus.x + (m.x - minus.x) * i / 40.0, minus.y + (m.y - minus.y) * i / 40.0);
        UIView *v = [pad hitTest:p withEvent:nil];
        if (v != last) { flips++; last = v; }
    }
    XCTAssertEqual(flips, 1);
    DuoFakeTouch *minusTouch = [self touchAt:minus time:1];
    [self beginTouches:@[minusTouch] onPad:pad];
    [self moveTouch:minusTouch to:m onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_MINUS, @"A − touch slid onto the menu button stays −");
    [self endTouches:@[minusTouch] onPad:pad cancelled:NO];
    XCTAssertEqual(duo_harness_input().buttons, 0);
}

- (UIView *)rightStickPadWithSwipeGain:(const char *)gain {
    // Read the startup settings in a new pad, then restore the harness environment.
    const char *mode = getenv("DM_TOUCH_SWIPE"), *scale = getenv("DM_TOUCH_SWIPE_GAIN");
    NSString *savedMode = mode ? @(mode) : nil, *savedGain = scale ? @(scale) : nil;
    if (gain) {
        setenv("DM_TOUCH_SWIPE", "1", 1);
        setenv("DM_TOUCH_SWIPE_GAIN", gain, 1);
    } else unsetenv("DM_TOUCH_SWIPE");
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    UIView *pad = [self padForLayout:dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:bounds];
    if (savedMode) setenv("DM_TOUCH_SWIPE", savedMode.UTF8String, 1);
    else unsetenv("DM_TOUCH_SWIPE");
    if (savedGain) setenv("DM_TOUCH_SWIPE_GAIN", savedGain.UTF8String, 1);
    else unsetenv("DM_TOUCH_SWIPE_GAIN");
    return pad;
}

- (void)testSwipeCameraStopsWhileHeldAndReversesBeforeCrossingTheStart {
    for (int swipe = 0; swipe <= 1; swipe++) {
        UIView *pad = [self rightStickPadWithSwipeGain:swipe ? "100" : NULL];
        DuoFakeTouch *t = [self touchAt:CGPointMake(630, 175) time:1];
        [self beginTouches:@[t] onPad:pad];
        t.timestamp = 1.016;
        [self moveTouch:t to:CGPointMake(660, 175) onPad:pad];
        XCTAssertGreaterThan(duo_harness_input().rx, 0);
        t.timestamp = 1.032;
        [self moveTouch:t to:CGPointMake(656, 175) onPad:pad];
        if (swipe) XCTAssertLessThan(duo_harness_input().rx, 0);
        else XCTAssertGreaterThan(duo_harness_input().rx, 0);
        [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.10]];
        if (swipe) XCTAssertEqual(duo_harness_input().rx, 0);
        else XCTAssertGreaterThan(duo_harness_input().rx, 0);
        [self endTouches:@[t] onPad:pad cancelled:NO];
        XCTAssertEqual(duo_harness_input().rx, 0);
    }
}

- (void)testSwipeCameraAveragesTravelAndScalesWithSensitivity {
    for (NSString *gain in @[@"50", @"100", @"200"]) {
        UIView *pad = [self rightStickPadWithSwipeGain:gain.UTF8String];
        // 192 points/s. A slightly late sample must not produce a sudden turn.
        for (NSNumber *interval in @[@0.035, @0.037]) {
            DuoFakeTouch *t = [self touchAt:CGPointMake(630, 175) time:1];
            [self beginTouches:@[t] onPad:pad];
            t.timestamp = 1 + interval.doubleValue;
            [self moveTouch:t to:CGPointMake(630 + 192 * interval.doubleValue, 175) onPad:pad];
            XCTAssertEqualWithAccuracy(duo_harness_input().rx, DM_STICK_MAX * 0.30 * gain.intValue / 100, 1);
            [self endTouches:@[t] onPad:pad cancelled:YES];
            XCTAssertEqual(duo_harness_input().rx, 0);
        }
        // Two uneven steps cover the same distance over 1/30 s.
        DuoFakeTouch *t = [self touchAt:CGPointMake(630, 175) time:2];
        [self beginTouches:@[t] onPad:pad];
        t.timestamp = 2 + 1.0 / 60;
        [self moveTouch:t to:CGPointMake(630, 171) onPad:pad];
        t.timestamp = 2 + 1.0 / 30;
        [self moveTouch:t to:CGPointMake(630, 168.6) onPad:pad];
        XCTAssertEqualWithAccuracy(duo_harness_input().ry, DM_STICK_MAX * 0.30 * gain.intValue / 100, 1);
        [self endTouches:@[t] onPad:pad cancelled:NO];
        XCTAssertEqual(duo_harness_input().ry, 0);
    }
}

- (void)testMenuButtonModesDimFadeAndOff {
    const char *mode = getenv("DM_MENU_BUTTON");
    NSString *savedMode = mode ? [NSString stringWithUTF8String:mode] : nil;
    [self addTeardownBlock:^{
        if (savedMode) setenv("DM_MENU_BUTTON", savedMode.UTF8String, 1);
        else unsetenv("DM_MENU_BUTTON");
    }];
    unsetenv("DM_MENU_BUTTON");
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);

    // Dimmed (default): dims to 25%, stays hit-testable, brightens on gear touch/menu/drag, ignores pad touches.
    UIView *pad = [self padForLayout:layout bounds:bounds];
    UIButton *menu = [self menuButtonInPad:pad];
    XCTAssertFalse(menu.hidden);
    XCTAssertEqual(menu.alpha, 1);
    [pad fadeMenu];
    XCTAssertEqual(menu.alpha, 0.25);
    XCTAssertEqual([pad hitTest:menu.center withEvent:nil], menu, @"The dimmed gear stays hit-testable");
    DuoFakeTouch *touch = [self touchAt:[self faceDiamondCenterInPad:pad] time:1];
    [self beginTouches:@[touch] onPad:pad];
    [self endTouches:@[touch] onPad:pad cancelled:NO];
    XCTAssertEqual(menu.alpha, 0.25, @"A gamepad touch leaves the dimmed gear at 25%%");
    [menu sendActionsForControlEvents:UIControlEventTouchDown];
    XCTAssertEqual(menu.alpha, 1);
    [pad menuOpen:YES];
    [pad fadeMenu];
    XCTAssertEqual(menu.alpha, 1, @"The gear stays visible while its menu is open");
    [pad menuOpen:NO];
    DuoMenuPan *pan = [DuoMenuPan new];
    pan.phase = UIGestureRecognizerStateBegan;
    [pad dragMenu:pan];
    [pad fadeMenu];
    XCTAssertEqual(menu.alpha, 1, @"The gear stays visible during a drag");
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(100, 110);
    [pad dragMenu:pan];
    [pad fadeMenu];
    XCTAssertEqual(menu.alpha, 0.25, @"The gear dims again once the drag ends");
    [NSUserDefaults.standardUserDefaults removeObjectForKey:@"DmMenuPosition"];

    // Auto-hide (fade): fades to 0%, gives up hit-testing, reveals on any touch without consuming that touch.
    setenv("DM_MENU_BUTTON", "fade", 1);
    UIView *fadePad = [self padForLayout:layout bounds:bounds];
    UIButton *fadeMenu = [self menuButtonInPad:fadePad];
    XCTAssertFalse(fadeMenu.hidden);
    XCTAssertEqual(fadeMenu.alpha, 1);
    [fadePad fadeMenu];
    XCTAssertEqual(fadeMenu.alpha, 0);
    XCTAssertEqual([fadePad hitTest:fadeMenu.center withEvent:nil], fadePad, @"An auto-hidden gear takes no hit");
    DuoFakeTouchEvent *revealEvent = [DuoFakeTouchEvent new];
    revealEvent.fakeTime = 42.5;
    XCTAssertEqual([fadePad hitTest:fadeMenu.center withEvent:revealEvent], fadePad, @"The revealing touch does not open the menu");
    XCTAssertEqual(fadeMenu.alpha, 1, @"A touch brings an auto-hidden gear back");
    XCTAssertEqual([fadePad hitTest:fadeMenu.center withEvent:revealEvent], fadePad, @"Repeated hit-tests for the same revealing event still skip the menu");
    DuoFakeTouchEvent *nextEvent = [DuoFakeTouchEvent new];
    nextEvent.fakeTime = 43.0;
    XCTAssertEqual([fadePad hitTest:fadeMenu.center withEvent:nextEvent], fadeMenu, @"The next tap opens the revealed gear");
    [fadePad menuOpen:YES];
    [fadePad fadeMenu];
    XCTAssertEqual(fadeMenu.alpha, 1);
    [fadePad menuOpen:NO];
    [fadePad fadeMenu];
    XCTAssertEqual(fadeMenu.alpha, 0);

    // Off: hidden completely, takes no touch, stays hidden after a touch.
    setenv("DM_MENU_BUTTON", "off", 1);
    UIView *hidden = [self padForLayout:layout bounds:bounds];
    UIButton *hiddenMenu = [self menuButtonInPad:hidden];
    XCTAssertTrue(hiddenMenu.hidden);
    XCTAssertEqual([hidden hitTest:hiddenMenu.center withEvent:nil], hidden);
    DuoFakeTouch *offTouch = [self touchAt:[self faceDiamondCenterInPad:hidden] time:2];
    [self beginTouches:@[offTouch] onPad:hidden];
    [self endTouches:@[offTouch] onPad:hidden cancelled:NO];
    XCTAssertTrue(hiddenMenu.hidden, @"Off stays hidden after a touch");
}

- (void)testMenuButtonDragGeometryOverlapSnapAndPersistence {
    const char *mode = getenv("DM_MENU_BUTTON");
    NSString *savedMode = mode ? [NSString stringWithUTF8String:mode] : nil;
    const char *ignoreSaved = getenv("DM_SAVED_CHOICES");
    NSString *savedIgnore = ignoreSaved ? [NSString stringWithUTF8String:ignoreSaved] : nil;
    [self addTeardownBlock:^{
        if (savedMode) setenv("DM_MENU_BUTTON", savedMode.UTF8String, 1);
        else unsetenv("DM_MENU_BUTTON");
        if (savedIgnore) setenv("DM_SAVED_CHOICES", savedIgnore.UTF8String, 1);
        else unsetenv("DM_SAVED_CHOICES");
    }];
    unsetenv("DM_MENU_BUTTON");
    unsetenv("DM_SAVED_CHOICES");
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint start = menu.center;
    XCTAssertTrue(menu.showsMenuAsPrimaryAction);
    XCTAssertEqual([pad hitTest:start withEvent:nil], menu);

    // Valid drag to open space moves the gear and persists.
    DuoMenuPan *pan = [DuoMenuPan new];
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(100, 110);
    [pad dragMenu:pan];
    CGPoint moved = menu.center;
    XCTAssertEqualWithAccuracy(moved.x, start.x + 100, 0.01);
    XCTAssertEqualWithAccuracy(moved.y, start.y + 110, 0.01);
    XCTAssertEqual([pad hitTest:moved withEvent:nil], menu);
    XCTAssertEqual([pad hitTest:start withEvent:nil], pad);

    // Reject dropping over face buttons, inside the face diamond, inside the left stick ring, on shoulders, or on − / +.
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    NSString *saved = [defaults stringForKey:@"DmMenuPosition"];
    CGPoint diamondCenter = [self faceDiamondCenterInPad:pad];
    CGPoint stickRingEdge = CGPointMake(73.5 + 50, 315.6);
    CGPoint minus = [self controlCenterNamed:@"−" inPad:pad];
    CGPoint minusEdge = CGPointMake(minus.x - 24, minus.y);
    CGPoint zl = [self controlCenterNamed:@"ZL" inPad:pad];
    CGPoint zlEdge = CGPointMake(zl.x + 28, zl.y);
    CGPoint blockedPoints[] = { [self faceAIn:layout bounds:bounds], diamondCenter, stickRingEdge, minusEdge, zlEdge };
    for (size_t i = 0; i < sizeof blockedPoints / sizeof *blockedPoints; i++) {
        CGPoint target = blockedPoints[i];
        pan.phase = UIGestureRecognizerStateChanged;
        pan.delta = CGPointMake(target.x - moved.x, target.y - moved.y);
        [pad dragMenu:pan];
        XCTAssertEqual([pad hitTest:target withEvent:nil], pad, @"A drag preview does not claim another finger's press");
        pan.phase = UIGestureRecognizerStateEnded;
        [pad dragMenu:pan];
        XCTAssertTrue(CGPointEqualToPoint(menu.center, moved), @"A blocked destination (%zu) keeps the previous position", i);
        XCTAssertEqualObjects([defaults stringForKey:@"DmMenuPosition"], saved);
    }

    // Drag preview survives an intervening layout pass and rolls back on cancel.
    pan.phase = UIGestureRecognizerStateChanged;
    pan.delta = CGPointMake(-100, 50);
    [pad dragMenu:pan];
    CGPoint preview = menu.center;
    [pad setNeedsLayout]; [pad layoutIfNeeded];
    XCTAssertEqualWithAccuracy(menu.center.x, preview.x, 0.01, @"Layout during drag preserves the preview position");
    XCTAssertEqualWithAccuracy(menu.center.y, preview.y, 0.01);
    pan.phase = UIGestureRecognizerStateCancelled;
    [pad dragMenu:pan];
    XCTAssertTrue(CGPointEqualToPoint(menu.center, moved), @"Cancelling rolls back the preview");
    XCTAssertEqualObjects([defaults stringForKey:@"DmMenuPosition"], saved);

    // Persisted position restores on next launch and ignores DM_SAVED_CHOICES=0 without erasing defaults.
    UIView *reopened = [self padForLayout:layout bounds:bounds];
    UIButton *reopenedMenu = [self menuButtonInPad:reopened];
    XCTAssertEqualWithAccuracy(reopenedMenu.center.x, moved.x, 0.01);
    XCTAssertEqualWithAccuracy(reopenedMenu.center.y, moved.y, 0.01);
    setenv("DM_SAVED_CHOICES", "0", 1);
    UIView *plain = [self padForLayout:layout bounds:bounds];
    XCTAssertTrue(CGPointEqualToPoint([self menuButtonInPad:plain].center, start), @"DM_SAVED_CHOICES=0 starts at default top-centre");
    XCTAssertEqualObjects([defaults stringForKey:@"DmMenuPosition"], saved);
    unsetenv("DM_SAVED_CHOICES");

    // Dragging back near top-centre snaps to default and clears DmMenuPosition.
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(start.x - moved.x + 3, start.y - moved.y + 3);
    [reopened dragMenu:pan];
    XCTAssertTrue(CGPointEqualToPoint(reopenedMenu.center, start), @"Dropping near top-centre snaps back to default");
    XCTAssertNil([defaults objectForKey:@"DmMenuPosition"]);

    // Clamping to travel area keeps the drawn frame inside bounds and portrait separated controls.
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(2000, 2000);
    [reopened dragMenu:pan];
    XCTAssertTrue(CGRectContainsRect(bounds, reopenedMenu.frame));
    CGRect portrait = CGRectMake(0, 0, 390, 844);
    DmLayout split = [self separatedLayout:portrait];
    UIView *rotated = [self padForLayout:split bounds:portrait];
    UIButton *rotatedMenu = [self menuButtonInPad:rotated];
    XCTAssertTrue(CGRectContainsRect(split.controls, rotatedMenu.frame));
    XCTAssertEqual([rotated hitTest:rotatedMenu.center withEvent:nil], rotatedMenu);

    // Malformed or out-of-range saved DmMenuPosition is ignored.
    for (NSString *bad in @[@"garbage", @"{garbage}", @"{1.5, 0.5}", @"{-0.1, 0.5}", @"{nan, 0.5}"]) {
        [defaults setObject:bad forKey:@"DmMenuPosition"];
        UIView *sanitized = [self padForLayout:layout bounds:bounds];
        XCTAssertTrue(CGPointEqualToPoint([self menuButtonInPad:sanitized].center, start), @"Malformed position %@ falls back to default", bad);
    }
    [defaults removeObjectForKey:@"DmMenuPosition"];
}

- (void)testControllerOnlyMenuPositionIsUsedAgainWhenTouchControlsHide {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint start = menu.center, a = [self faceAIn:layout bounds:bounds];
    GCController *controller = [GCController controllerWithExtendedGamepad];
    [self setHarnessControllers:@[controller] notification:GCControllerDidConnectNotification];
    XCTestExpectation *connected = [self expectationWithDescription:@"Layout after connecting controller"];
    dispatch_async(dispatch_get_main_queue(), ^{ [pad layoutIfNeeded]; [connected fulfill]; });
    [self waitForExpectations:@[connected] timeout:5];

    DuoMenuPan *pan = [DuoMenuPan new];
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(a.x - start.x, a.y - start.y);
    [pad dragMenu:pan];
    XCTAssertEqualWithAccuracy(menu.center.x, a.x, 0.01);
    XCTAssertEqualWithAccuracy(menu.center.y, a.y, 0.01);
    NSString *saved = [NSUserDefaults.standardUserDefaults stringForKey:@"DmMenuPosition"];
    XCTAssertNotNil(saved);

    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
    XCTestExpectation *disconnected = [self expectationWithDescription:@"Layout after disconnecting controller"];
    dispatch_async(dispatch_get_main_queue(), ^{ [pad layoutIfNeeded]; [disconnected fulfill]; });
    [self waitForExpectations:@[disconnected] timeout:5];
    XCTAssertTrue(CGPointEqualToPoint(menu.center, start));
    XCTAssertEqual([pad hitTest:a withEvent:nil], pad);
    XCTAssertEqualObjects([NSUserDefaults.standardUserDefaults stringForKey:@"DmMenuPosition"], saved);

    [self setHarnessControllers:@[controller] notification:GCControllerDidConnectNotification];
    XCTestExpectation *reconnected = [self expectationWithDescription:@"Layout after reconnecting controller"];
    dispatch_async(dispatch_get_main_queue(), ^{ [pad layoutIfNeeded]; [reconnected fulfill]; });
    [self waitForExpectations:@[reconnected] timeout:5];
    XCTAssertEqualWithAccuracy(menu.center.x, a.x, 0.01);
    XCTAssertEqualWithAccuracy(menu.center.y, a.y, 0.01);
}

- (void)testMenuTapToggleReleasesHeldKeysAndIsSaved {
    dm_set_opmode(0);
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    XCTAssertFalse(dm_pad_tap());
    XCTAssertFalse([self textLayerNamed:@"L3" inLayer:pad.layer].superlayer.hidden, @"Unified layout shows L3 by default");
    DuoFakeTouch *a = [self touchAt:[self faceAIn:layout bounds:bounds] time:1];
    [self beginTouches:@[a] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    dm_pad_tap_set(true);
    XCTAssertEqual(duo_harness_input().buttons, 0, @"Switching to Tap releases every held key");
    XCTAssertTrue(dm_pad_tap());
    XCTAssertEqualObjects([NSUserDefaults.standardUserDefaults objectForKey:@"DmPadLayout"], @2, @"and is kept for the next start");
    UIButton *menu = [self menuButtonInPad:pad];
    XCTAssertFalse(menu.hidden);
    XCTAssertEqual([pad hitTest:menu.center withEvent:nil], menu, @"Tap keeps the menu button, so the menu is still reachable");
    dm_pad_tap_set(false);
    XCTAssertFalse(dm_pad_tap());
    XCTAssertEqualObjects([NSUserDefaults.standardUserDefaults objectForKey:@"DmPadLayout"], @1);
    [self endTouches:@[a] onPad:pad cancelled:YES];
}

- (void)testDockingDropsTheTapLayout {
    dm_set_opmode(0);
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    [self padForLayout:dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:bounds];
    dm_pad_tap_set(true);
    XCTAssertTrue(dm_pad_tap());
    dm_set_opmode(1); dm_gamepad_opmode_changed();
    XCTAssertFalse(dm_pad_tap(), @"Docked, the game reads no touch screen: Tap goes");
    XCTAssertFalse(dm_pad_tap_offered());
    dm_pad_tap_set(true);
    XCTAssertFalse(dm_pad_tap(), @"Tap cannot be picked while docked");
    XCTAssertEqualObjects([NSUserDefaults.standardUserDefaults objectForKey:@"DmPadLayout"], @1);
    dm_set_opmode(0);
}

- (void)testInGameMenuSettingsTakeEffectAtOnce {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    [root.view layoutIfNeeded];
    XCTAssertTrue(dm_setting_live("DM_OPMODE", NULL) && dm_setting_live("DM_RUMBLE", NULL)
                  && dm_setting_live("DM_AUDIO_MUTE", NULL)
                  && dm_setting_live("DM_SHOW_FPS", NULL) && dm_setting_live("DM_TOUCH_HAPTICS", NULL)
                  && dm_setting_live("DM_VIEWPORT_CUSTOM", NULL) && dm_setting_live("DM_VIEWPORT_SCALE", NULL)
                  && dm_setting_live("DM_VIEWPORT_X", NULL) && dm_setting_live("DM_VIEWPORT_Y", NULL));
    XCTAssertFalse(dm_setting_live("DM_MENU_BUTTON", NULL), @"The gear opens the menu, so the menu cannot offer to hide it");
    XCTAssertFalse(dm_setting_live("DM_LANG", NULL), @"A setting the game reads once at start is not offered");
    XCTAssertFalse(dm_setting_live("DM_FPS_TARGET", NULL));

    UIView *game = [root valueForKey:@"game"];
    UIView *pad = [root valueForKey:@"pad"];
    NSPredicate *touchControlsActive = [NSPredicate predicateWithFormat:@"padOff == NO"];
    XCTNSPredicateExpectation *ready = [[XCTNSPredicateExpectation alloc] initWithPredicate:touchControlsActive object:pad];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[ready] timeout:5.0], XCTWaiterResultCompleted);
    CGRect originalFrame = root.view.frame;
    UIViewAutoresizing originalMask = root.view.autoresizingMask;
    root.view.autoresizingMask = UIViewAutoresizingNone;
    @try {
        CGRect landscape = CGRectMake(0, 0, 1133, 744);
        root.view.frame = landscape;
        [root.view setNeedsLayout]; [root.view layoutIfNeeded];
        DmLayout fit = dm_layout(landscape, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
        XCTAssertTrue(DuoRectsMatch(game.frame, fit.game));

        dm_setting_live("DM_VIEWPORT_CUSTOM", "1");
        dm_setting_live("DM_VIEWPORT_SCALE", "0.60");
        dm_setting_live("DM_VIEWPORT_X", "1.00");
        dm_setting_live("DM_VIEWPORT_Y", "-1.00");
        [root.view layoutIfNeeded];
        DmLayout custom = dm_layout_custom_picture(fit, landscape, 0.6, 1, -1);
        XCTAssertTrue(DuoRectsMatch(game.frame, custom.game));

        // Verify touch mapping updates to the live-adjusted viewport and ignores the surrounding margin.
        [pad setValue:@YES forKey:@"tap"];
        DuoFakeTouch *margin = [self touchAt:CGPointMake(CGRectGetMinX(custom.game) - 40, CGRectGetMidY(custom.game)) time:1];
        DuoFakeTouch *inside = [self touchAt:CGPointMake(CGRectGetMinX(custom.game) + custom.game.size.width * 0.25, CGRectGetMidY(custom.game)) time:1];
        [self beginTouches:@[margin, inside] onPad:pad];
        DuoHarnessInput input = duo_harness_input();
        XCTAssertEqual(input.touch_count, 1);
        XCTAssertEqualWithAccuracy(input.touches[0].x, 0.25, 0.001);
        XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);

        // Adjusting position mid-game releases held touches and remaps subsequent touches to the new rect.
        dm_setting_live("DM_VIEWPORT_X", "-1.00");
        [root.view layoutIfNeeded];
        DmLayout moved = dm_layout_custom_picture(fit, landscape, 0.6, -1, -1);
        XCTAssertTrue(DuoRectsMatch(game.frame, moved.game));
        XCTAssertEqual(duo_harness_input().touch_count, 0, @"Live viewport changes release active touches");
        DuoFakeTouch *after = [self touchAt:CGPointMake(CGRectGetMinX(moved.game) + moved.game.size.width * 0.75, CGRectGetMidY(moved.game)) time:2];
        [self beginTouches:@[after] onPad:pad];
        input = duo_harness_input();
        XCTAssertEqual(input.touch_count, 1);
        XCTAssertEqualWithAccuracy(input.touches[0].x, 0.75, 0.001);
        XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
        [self endTouches:@[after] onPad:pad cancelled:NO];
        [pad setValue:@NO forKey:@"tap"];
    } @finally {
        dm_setting_live("DM_VIEWPORT_CUSTOM", "0");
        dm_setting_live("DM_VIEWPORT_SCALE", "1.00");
        dm_setting_live("DM_VIEWPORT_X", "0");
        dm_setting_live("DM_VIEWPORT_Y", "0");
        root.view.frame = originalFrame;
        root.view.autoresizingMask = originalMask;
        [root.view setNeedsLayout];
        [root.view layoutIfNeeded];
    }

    dm_setting_live("DM_RUMBLE", "0"); XCTAssertEqual(dm_haptics_enabled(), 0);
    dm_setting_live("DM_RUMBLE", "1"); XCTAssertEqual(dm_haptics_enabled(), 1);
    dm_setting_live("DM_AUDIO_MUTE", "1"); XCTAssertEqual(dm_audio_muted(), 1);
    dm_setting_live("DM_AUDIO_MUTE", "0"); XCTAssertEqual(dm_audio_muted(), 0);
    dm_setting_live("DM_OPMODE", "1"); XCTAssertEqual(dm_opmode(), 1);
    dm_setting_live("DM_OPMODE", "0"); XCTAssertEqual(dm_opmode(), 0);
    dm_setting_live("DM_SHOW_FPS", "1");
    UILabel *fps = [root valueForKey:@"fps"];
    XCTAssertNotNil(fps); XCTAssertFalse(fps.hidden);
    dm_setting_live("DM_SHOW_FPS", "0"); XCTAssertTrue(fps.hidden);
}

// Sound (front_ios.m) and vibration (haptics_apple.m) through a call or an alarm, as iOS reports them: an audio session interruption, and the app inactive meanwhile. iOS does not
// always say that an interruption ended; becoming active again ends it then, for the vibration as for the sound
- (float)settledRumble {
    dm_haptics_apple_set_sink(DM_PLAYERS - 1, NULL);   // waits for what is queued before it
    return gDuoRumble;
}
- (void)interruption:(AVAudioSessionInterruptionType)type {
    [NSNotificationCenter.defaultCenter postNotificationName:AVAudioSessionInterruptionNotification object:AVAudioSession.sharedInstance
                                                    userInfo:@{AVAudioSessionInterruptionTypeKey: @(type)}];
}
- (void)appActive:(BOOL)active {   // as main.m's scene delegate and UIKit report it
    front_ios_focus_event(active ? 3 : 0);
    [NSNotificationCenter.defaultCenter postNotificationName:active ? UIApplicationDidBecomeActiveNotification : UIApplicationWillResignActiveNotification
                                                      object:UIApplication.sharedApplication];
}
- (void)expectVibration:(BOOL)vibration sound:(BOOL)sound after:(NSString *)what {
    dm_vibration_update off = {0, 0, {0, 160, 0, 320}}, on = {0, 0, {0.5, 160, 0, 320}};
    dm_haptics_send(&off, 1); dm_haptics_send(&on, 1);   // the game's next effect
    XCTAssertEqual([self settledRumble], vibration ? 0.5f : 0, @"vibration after: %@", what);
    XCTAssertEqual(duo_harness_audio_suspended(), !sound, @"sound suspended after: %@", what);
}
- (void)testVibrationComesBackAfterAnInterruptionWithoutAnEnd {
    XCTAssertNotNil([self harnessRootViewController]);
    dm_haptics_apple_set_sink(0, DuoRumbleSink);
    @try {
        [self appActive:YES];
        [self expectVibration:YES sound:YES after:@"start"];

        [self interruption:AVAudioSessionInterruptionTypeBegan];
        XCTAssertEqual([self settledRumble], 0, @"the effect that played stops");
        [self expectVibration:NO sound:NO after:@"an interruption while the app stays active"];
        [self interruption:AVAudioSessionInterruptionTypeEnded];
        [self expectVibration:YES sound:YES after:@"its end"];

        [self interruption:AVAudioSessionInterruptionTypeBegan];
        [self appActive:NO];
        [self interruption:AVAudioSessionInterruptionTypeEnded];
        XCTAssertEqual([self settledRumble], 0);
        dm_vibration_update on = {0, 0, {0.5, 160, 0, 320}}; dm_haptics_send(&on, 1);
        XCTAssertEqual([self settledRumble], 0, @"no vibration while the app is inactive");
        [self appActive:YES];
        [self expectVibration:YES sound:YES after:@"an interruption that ended, then active"];

        [self interruption:AVAudioSessionInterruptionTypeBegan];
        [self appActive:NO];
        [self appActive:YES];
        [self expectVibration:YES sound:YES after:@"an interruption with no end, then active"];
        [self interruption:AVAudioSessionInterruptionTypeEnded];
        [self expectVibration:YES sound:YES after:@"its end, late"];

        [self appActive:NO];
        [self interruption:AVAudioSessionInterruptionTypeBegan];
        [self appActive:YES];
        [self expectVibration:YES sound:YES after:@"an interruption with no end while inactive, then active"];

        [self interruption:AVAudioSessionInterruptionTypeBegan];
        [self expectVibration:NO sound:NO after:@"the next interruption"];
    } @finally {
        [self interruption:AVAudioSessionInterruptionTypeEnded];
        [self appActive:YES];
        dm_haptics_apple_set_sink(0, NULL);
    }
}

- (void)testGameViewDrawableHonoursAPixelCap {
    UIViewController *root = [self harnessRootViewController];
    [root.view layoutIfNeeded];
    UIView *game = [root valueForKey:@"game"];
    CAMetalLayer *metal = (CAMetalLayer *)game.layer;
    CGFloat full = metal.drawableSize.width;
    XCTAssertGreaterThan(full, 300);
    [game setValue:@300 forKey:@"maxPixelWidth"]; [game setNeedsLayout]; [game layoutIfNeeded];
    XCTAssertEqualWithAccuracy(metal.drawableSize.width, 300, 1, @"A TV's cap survives every later layout pass (DmGameView layoutSubviews)");
    [game setNeedsLayout]; [game layoutIfNeeded];
    XCTAssertEqualWithAccuracy(metal.drawableSize.width, 300, 1);
    [game setValue:@0 forKey:@"maxPixelWidth"]; [game setNeedsLayout]; [game layoutIfNeeded];
    XCTAssertEqualWithAccuracy(metal.drawableSize.width, full, 1);
}

- (void)testGamepadTextLayersRefreshScaleFromTheCurrentTraitCollection {
    if (@available(iOS 17.0, *)) {
        CGRect bounds = CGRectMake(0, 0, 844, 390);
        DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
        UIView *pad = [self padForLayout:layout bounds:bounds];
        CATextLayer *face = [self textLayerNamed:@"A" inLayer:pad.layer];
        XCTAssertNotNil(face);
        UIViewController *root = nil;
        for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
            if (![scene isKindOfClass:UIWindowScene.class]) continue;
            for (UIWindow *window in ((UIWindowScene *)scene).windows) if (window.isKeyWindow) root = window.rootViewController;
        }
        XCTAssertNotNil(root);
        pad.frame = root.view.bounds;
        [root.view addSubview:pad];
        [root.view layoutIfNeeded];
        [pad layoutIfNeeded];
        CGRect visualBefore = [self controlPathBoundsNamed:@"A" inPad:pad];
        CGFloat currentScale = pad.traitCollection.displayScale;
        CGFloat overrideScale = fabs(currentScale - 1.0) < 0.01 ? 2.0 : 1.0;

        pad.traitOverrides.displayScale = overrideScale;
        [pad setNeedsLayout];
        [pad layoutIfNeeded];

        XCTAssertEqualWithAccuracy(pad.traitCollection.displayScale, overrideScale, 0.001);
        XCTAssertEqualWithAccuracy(face.contentsScale, overrideScale, 0.001);
        XCTAssertEqualWithAccuracy([self controlPathBoundsNamed:@"A" inPad:pad].size.width, visualBefore.size.width, 0.001,
                                   @"Changing the text raster scale must not resize the gamepad artwork");
        pad.traitOverrides.displayScale = currentScale;
        [pad removeFromSuperview];
    }
}

- (void)testFrontRootStartsProductionGamepadAndMatchesCurrentGeometry {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    [root.view layoutIfNeeded];
    UIView *game = [root valueForKey:@"game"];
    UIView *pad = [root valueForKey:@"pad"];
    XCTAssertNotNil(game);
    XCTAssertNotNil(pad);
    CGRect division = CGRectNull;
#if DUO_HARNESS_HAS_NATIVE_POSE_API
    if (@available(iOS 27.1, *)) {
        for (UIViewReservedRegion *region in [root.view reservedRegionsOfKind:UIViewReservedRegionKind.divisionRegionKind options:UIViewReservedRegionQueryOptionsIncludeInactive]) {
            CGRect candidate = dm_horizontal_division(root.view.bounds, region.frame);
            if (CGRectIsNull(division) && !CGRectIsNull(candidate)) division = candidate;
        }
    }
#endif
    BOOL partiallyOpen = [[root valueForKey:@"partiallyOpen"] boolValue];
    BOOL duo = [[root valueForKey:@"hingeStatus"] integerValue] != 0 || !CGRectIsNull(division);
    UIEdgeInsets insets = dm_game_safe_insets(root.view.bounds, root.view.safeAreaInsets, duo);
    DmLayout layout = dm_layout(root.view.bounds, insets, partiallyOpen, division, DM_PICTURE_16_9);
    XCTAssertTrue(DuoRectsMatch(game.frame, layout.game),
                  @"The production game view must use the current scene bounds and native division region: actual %@, expected %@",
                  NSStringFromCGRect(game.frame), NSStringFromCGRect(layout.game));
    XCTAssertTrue(CGRectEqualToRect(pad.frame, root.view.bounds));
    XCTAssertTrue([game.layer isKindOfClass:CAMetalLayer.class]);
    CAMetalLayer *metal = (CAMetalLayer *)game.layer;
    UIScreen *screen = root.view.window.windowScene.screen;
    XCTAssertNotNil(screen);
    XCTAssertEqualWithAccuracy(metal.drawableSize.width, game.bounds.size.width * screen.nativeScale, 1.0);
    XCTAssertEqualWithAccuracy(metal.drawableSize.height, game.bounds.size.height * screen.nativeScale, 1.0);
}

- (void)testProductionRootRelayoutsMetalAndInputDuringWindowResizing {
    UIViewController *root = [self harnessRootViewController];
    UIView *game = [root valueForKey:@"game"];
    UIView *pad = [root valueForKey:@"pad"];
    NSPredicate *touchControlsActive = [NSPredicate predicateWithFormat:@"padOff == NO"];
    XCTNSPredicateExpectation *ready = [[XCTNSPredicateExpectation alloc] initWithPredicate:touchControlsActive object:pad];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[ready] timeout:5.0], XCTWaiterResultCompleted);
    CGRect original = root.view.frame;
    UIViewAutoresizing originalMask = root.view.autoresizingMask;
    root.view.autoresizingMask = UIViewAutoresizingNone;
    const CGSize sizes[] = {{1024, 768}, {744, 900}, {375, 650}, {640, 360}, {500, 500}, {1024, 768}};
    @try {
        for (NSUInteger i = 0; i < sizeof sizes / sizeof sizes[0]; i++) {
            root.view.frame = (CGRect){CGPointZero, sizes[i]};
            [root.view setNeedsLayout];
            [root.view layoutIfNeeded];
            XCTAssertTrue(CGSizeEqualToSize(root.view.bounds.size, sizes[i]));
            XCTAssertTrue(CGRectEqualToRect(pad.frame, root.view.bounds));
            XCTAssertTrue(CGRectContainsRect(root.view.bounds, game.frame));
            XCTAssertEqualWithAccuracy(game.bounds.size.width / game.bounds.size.height, 16.0 / 9.0, 0.001);
            CAMetalLayer *metal = (CAMetalLayer *)game.layer;
            CGFloat scale = root.view.window.windowScene.screen.nativeScale;
            XCTAssertEqualWithAccuracy(metal.drawableSize.width, game.bounds.size.width * scale, 1.0);
            XCTAssertEqualWithAccuracy(metal.drawableSize.height, game.bounds.size.height * scale, 1.0);
            [self assertButton:DM_BTN_A at:[self controlCenterNamed:@"A" inPad:pad] onPad:pad time:i + 1];
            [pad setValue:@YES forKey:@"tap"];
            DuoFakeTouch *touch = [self touchAt:CGPointMake(CGRectGetMidX(game.frame), CGRectGetMidY(game.frame)) time:i + 1];
            [self beginTouches:@[touch] onPad:pad];
            XCTAssertEqual(duo_harness_input().touch_count, 1);
            XCTAssertEqualWithAccuracy(duo_harness_input().touches[0].x, 0.5, 0.001);
            XCTAssertEqualWithAccuracy(duo_harness_input().touches[0].y, 0.5, 0.001);
            [self endTouches:@[touch] onPad:pad cancelled:NO];
            [pad setValue:@NO forKey:@"tap"];
        }
    } @finally {
        root.view.frame = original;
        root.view.autoresizingMask = originalMask;
        [root.view setNeedsLayout];
        [root.view layoutIfNeeded];
    }
}

- (void)testResizingReleasesHeldInputAndUpdatesVideoTouchCoordinates {
    const CGRect windows[] = {CGRectMake(0, 0, 1024, 768), CGRectMake(0, 0, 320, 480),
                              CGRectMake(0, 0, 640, 360), CGRectMake(0, 0, 500, 500)};
    UIView *pad = [self padForLayout:dm_layout(windows[0], UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:windows[0]];
    for (NSUInteger i = 0; i < sizeof windows / sizeof windows[0]; i++) {
        CGRect bounds = windows[i];
        DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
        pad.frame = bounds;
        dm_gamepad_arrange(pad, layout);
        [pad layoutIfNeeded];
        XCTAssertEqual(duo_harness_input().buttons, 0);
        XCTAssertEqual(duo_harness_input().touch_count, 0);
        XCTAssertEqualWithAccuracy(layout.game.size.width / layout.game.size.height, 16.0 / 9.0, 0.001);
        [self assertButton:DM_BTN_A at:[self controlCenterNamed:@"A" inPad:pad] onPad:pad time:i + 1];
        // Tap mode isolates the game's touch viewport from the 3D right-stick gesture area.
        [pad setValue:@YES forKey:@"tap"];
        DuoFakeTouch *touch = [self touchAt:CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game)) time:i + 1];
        [self beginTouches:@[touch] onPad:pad];
        DuoHarnessInput input = duo_harness_input();
        XCTAssertEqual(input.touch_count, 1);
        XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
        XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
        [pad setValue:@NO forKey:@"tap"];
    }
    dm_gamepad_arrange(pad, dm_layout(windows[0], UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9));
    XCTAssertEqual(duo_harness_input().touch_count, 0);
}

- (void)testDuoPortraitKeepsOnlyTopSafeArea {
    CGRect portrait = CGRectMake(0, 0, 744, 1133);
    UIEdgeInsets safe = UIEdgeInsetsMake(54, 20, 34, 24);
    UIEdgeInsets duo = dm_game_safe_insets(portrait, safe, YES);
    XCTAssertTrue(UIEdgeInsetsEqualToEdgeInsets(duo, UIEdgeInsetsMake(54, 0, 0, 0)));
    XCTAssertTrue(UIEdgeInsetsEqualToEdgeInsets(dm_game_safe_insets(portrait, safe, NO), safe));
    XCTAssertTrue(UIEdgeInsetsEqualToEdgeInsets(dm_game_safe_insets(CGRectMake(0, 0, 1133, 744), safe, YES), safe));
    DmLayout layout = dm_layout(portrait, duo, NO, CGRectNull, DM_PICTURE_16_9);
    XCTAssertEqual(CGRectGetMinX(layout.controls), 0);
    XCTAssertEqual(CGRectGetMaxX(layout.controls), 744);
    XCTAssertEqual(CGRectGetMaxY(layout.controls), 1133);
    XCTAssertGreaterThanOrEqual(CGRectGetMinY(layout.game), 54);
}



- (void)testRootOrientationMaskRemainsStableAcrossHingeStatuses {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    if (!root) return;
    UIInterfaceOrientationMask expectedMask = UIInterfaceOrientationMaskAll;
    XCTAssertEqual(root.supportedInterfaceOrientations, expectedMask);

#if DUO_HARNESS_HAS_NATIVE_POSE_API
    if (@available(iOS 27.1, *)) {
        SEL hingeCallback = @selector(hingeChanged:);
        XCTAssertTrue([root respondsToSelector:hingeCallback]);
        if (![root respondsToSelector:hingeCallback]) return;
        Class hingeClass = NSClassFromString(@"UIHingeInteraction");
        BOOL installed = NO;
        for (id interaction in root.view.interactions) if ([interaction isKindOfClass:hingeClass]) installed = YES;
        XCTAssertTrue(installed, @"The production root must observe native hinge state for layout only");

        [(id)root hingeChanged:nil];
        XCTAssertEqual(root.supportedInterfaceOrientations, expectedMask);
        XCTAssertEqualObjects([root valueForKey:@"partiallyOpen"], @NO);

        DuoFakeHinge *hinge = [DuoFakeHinge new];
        const NSInteger statuses[] = {UIHingeStatusClosed, UIHingeStatusUnknown,
                                      UIHingeStatusPartiallyOpen, UIHingeStatusFullyOpen};
        for (NSUInteger i = 0; i < sizeof statuses / sizeof statuses[0]; i++) {
            hinge.status = statuses[i];
            [(id)root hingeChanged:hinge];
            XCTAssertEqual(root.supportedInterfaceOrientations, expectedMask,
                           @"Hinge status %ld must not change the device's supported orientations", (long)statuses[i]);
            XCTAssertEqualObjects([root valueForKey:@"partiallyOpen"],
                                  @(statuses[i] == UIHingeStatusPartiallyOpen));
        }
    }
#endif

    NSData *plist = [NSData dataWithContentsOfURL:[NSBundle.mainBundle URLForResource:@"Info" withExtension:@"plist"]];
    NSDictionary *info = [NSPropertyListSerialization propertyListWithData:plist options:0 format:nil error:nil];
    NSSet *landscape = [NSSet setWithArray:@[@"UIInterfaceOrientationLandscapeLeft", @"UIInterfaceOrientationLandscapeRight"]];
    XCTAssertEqualObjects([NSSet setWithArray:info[@"UISupportedInterfaceOrientations"]], landscape);
    NSSet *all = [landscape setByAddingObjectsFromSet:[NSSet setWithArray:@[@"UIInterfaceOrientationPortrait", @"UIInterfaceOrientationPortraitUpsideDown"]]];
    XCTAssertEqualObjects([NSSet setWithArray:info[@"UISupportedInterfaceOrientations~ipad"]], all);
    XCTAssertNil(info[@"UIRequiresFullScreen"]);

}

- (void)testInactiveNativeDivisionCanDriveSeparatedLayout {
#if DUO_HARNESS_HAS_NATIVE_POSE_API
    if (@available(iOS 27.1, *)) {
        UIViewController *root = [self harnessRootViewController];
        XCTAssertNotNil(root);
        SEL hingeCallback = @selector(hingeChanged:);
        XCTAssertTrue([root respondsToSelector:hingeCallback]);
        if (![root respondsToSelector:hingeCallback]) return;

        UIView *view = root.view;
        Class originalClass = DuoHarnessInstallReservedRegionProbe(view);
        XCTAssertNotNil(originalClass);
        if (!originalClass) return;
        CGRect bounds = view.bounds;
        DuoFakeReservedRegion *region = [DuoFakeReservedRegion new];
        region.frame = CGRectMake(CGRectGetMinX(bounds), CGRectGetMidY(bounds) - 12, CGRectGetWidth(bounds), 24);
        region.identifier = [NSObject new];
        region.kind = UIViewReservedRegionKind.divisionRegionKind;
        region.active = NO;
        gDuoHarnessReservedRegionView = view;
        gDuoHarnessReservedRegion = region;
        gDuoHarnessSawIncludeInactiveDivisionQuery = NO;
        @try {
            DuoFakeHinge *hinge = [DuoFakeHinge new];
            hinge.status = UIHingeStatusPartiallyOpen;
            hinge.angle = 2.25;
            [(id)root hingeChanged:hinge];
            [view setNeedsUpdateConstraints]; [view updateConstraintsIfNeeded];
            [root viewDidLayoutSubviews];
            [view setNeedsLayout]; [view layoutIfNeeded];

            DmLayout expected = dm_layout(view.bounds, dm_game_safe_insets(view.bounds, view.safeAreaInsets, YES), YES, region.frame, DM_PICTURE_16_9);
            UIView *game = [root valueForKey:@"game"];
            XCTAssertTrue(gDuoHarnessSawIncludeInactiveDivisionQuery,
                          @"The root must query UIKit's IncludeInactive option for the division boundary");
            XCTAssertFalse(region.isActive, @"This boundary case must use an inactive native division");
            XCTAssertTrue(expected.separated);
            XCTAssertTrue(DuoRectsMatch(game.frame, expected.game),
                          @"An inactive but valid horizontal division should still separate the panels");

            hinge.status = UIHingeStatusFullyOpen;
            [(id)root hingeChanged:hinge];
            [root viewDidLayoutSubviews];
            DmLayout fullyOpen = dm_layout(view.bounds, dm_game_safe_insets(view.bounds, view.safeAreaInsets, YES), NO, region.frame, DM_PICTURE_16_9);
            XCTAssertEqual(fullyOpen.separated, view.bounds.size.height > view.bounds.size.width,
                           @"A fully-open landscape display overlays while portrait remains separated");
            XCTAssertTrue(DuoRectsMatch(game.frame, fullyOpen.game),
                          @"Fully-open layout follows the stable portrait-split, landscape-overlay policy");
        } @finally {
            object_setClass(view, originalClass);
            gDuoHarnessReservedRegionView = nil;
            gDuoHarnessReservedRegion = nil;
            gDuoHarnessSawIncludeInactiveDivisionQuery = NO;
            [(id)root hingeChanged:nil];
        }
    } else {
        XCTSkip(@"Reserved division regions are available from iOS 27.1");
    }
#else
    XCTSkip(@"This SDK does not contain UIView reserved-region queries");
#endif
}



- (UIViewController *)harnessRootViewController {
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:UIWindowScene.class]) continue;
        for (UIWindow *window in ((UIWindowScene *)scene).windows) if (window.isKeyWindow) return window.rootViewController;
    }
    return nil;
}

- (DmLayout)separatedLayout:(CGRect)bounds {
    return dm_layout(bounds, UIEdgeInsetsZero, YES, CGRectMake(0, bounds.size.height * 0.48, bounds.size.width, 24), DM_PICTURE_16_9);
}

- (UIView *)padForLayout:(DmLayout)layout bounds:(CGRect)bounds {
    UIView *pad = dm_gamepad_view(bounds);
    dm_gamepad_arrange(pad, layout);
    [pad setNeedsLayout];
    [pad layoutIfNeeded];
    return pad;
}

- (DmLayout)portraitControlLayoutForBounds:(CGRect)bounds insets:(UIEdgeInsets)insets division:(CGRect)division {
    DmLayout layout = dm_layout(bounds, insets, NO, division, DM_PICTURE_16_9);
    CGRect safe = UIEdgeInsetsInsetRect(bounds, insets);
    CGFloat controlsTop = CGRectGetMinY(layout.controls);
    layout.controls = CGRectMake(CGRectGetMinX(safe), controlsTop, safe.size.width,
                                 MAX(0, CGRectGetMaxY(safe) - controlsTop));
    return layout;
}

- (void)collectShapePathBoundsInLayer:(CALayer *)layer result:(NSMutableArray<NSValue *> *)result {
    if ([layer isKindOfClass:CAShapeLayer.class]) {
        CGPathRef path = ((CAShapeLayer *)layer).path;
        if (path) [result addObject:[NSValue valueWithCGRect:CGPathGetBoundingBox(path)]];
    }
    for (CALayer *child in layer.sublayers) [self collectShapePathBoundsInLayer:child result:result];
}

- (CGRect)dpadBoundsInPad:(UIView *)pad {
    CALayer *controls = pad.layer.sublayers.firstObject;
    NSArray<CALayer *> *subs = controls.sublayers;
    CGRect box = CGRectNull;
    for (NSUInteger i = subs.count >= 4 ? subs.count - 4 : 0; i < subs.count; i++) {
        CAShapeLayer *arm = (CAShapeLayer *)subs[i];
        if (![arm isKindOfClass:CAShapeLayer.class] || !arm.path) continue;
        CGRect armBox = CGPathGetPathBoundingBox(arm.path);
        box = CGRectIsNull(box) ? armBox : CGRectUnion(box, armBox);
    }
    return box;
}

- (CGRect)largestShapePathBoundsInLayer:(CALayer *)layer {
    NSMutableArray<NSValue *> *bounds = [NSMutableArray array];
    [self collectShapePathBoundsInLayer:layer result:bounds];
    CGRect largest = CGRectNull;
    CGFloat largestArea = 0;
    for (NSValue *value in bounds) {
        CGRect candidate = value.CGRectValue;
        CGFloat area = candidate.size.width * candidate.size.height;
        if (area > largestArea) { largest = candidate; largestArea = area; }
    }
    return largest;
}

- (CGPoint)faceDiamondCenterInPad:(UIView *)pad {
    CGPoint sum = CGPointZero;
    for (NSString *name in @[@"A", @"B", @"X", @"Y"]) {
        CGPoint center = [self controlCenterNamed:name inPad:pad];
        sum.x += center.x; sum.y += center.y;
    }
    return CGPointMake(sum.x / 4, sum.y / 4);
}

- (DuoFakeTouch *)touchAt:(CGPoint)point time:(NSTimeInterval)time {
    DuoFakeTouch *touch = [DuoFakeTouch new];
    touch.point = point; touch.timestamp = time;
    return touch;
}

- (void)beginTouches:(NSArray<DuoFakeTouch *> *)touches onPad:(UIView *)pad {
    [pad touchesBegan:(NSSet<UITouch *> *)[NSSet setWithArray:touches] withEvent:nil];
}

- (void)moveTouch:(DuoFakeTouch *)touch to:(CGPoint)point onPad:(UIView *)pad {
    touch.point = point;
    [pad touchesMoved:(NSSet<UITouch *> *)[NSSet setWithObject:touch] withEvent:nil];
}

- (void)endTouches:(NSArray<DuoFakeTouch *> *)touches onPad:(UIView *)pad cancelled:(BOOL)cancelled {
    NSSet<UITouch *> *set = (NSSet<UITouch *> *)[NSSet setWithArray:touches];
    if (cancelled) [pad touchesCancelled:set withEvent:nil];
    else [pad touchesEnded:set withEvent:nil];
}

- (CGPoint)faceAIn:(DmLayout)layout bounds:(CGRect)bounds {
    CGRect safe = CGRectIntersection(layout.controls, UIEdgeInsetsInsetRect(bounds, UIEdgeInsetsZero));
    CGFloat u = layout.separated ? MIN(MIN(safe.size.height / 430.0, safe.size.width / 700.0), 1.3) : MIN(bounds.size.height / 430.0, 1.3);
    if (layout.separated && bounds.size.height > bounds.size.width) {
        CGPoint faceCenter = CGPointMake(CGRectGetMinX(safe) + 0.72 * safe.size.width,
                                         CGRectGetMinY(safe) + 0.58 * safe.size.height);
        return CGPointMake(faceCenter.x + 50 * u, faceCenter.y);
    }
    return CGPointMake(CGRectGetMaxX(safe) - 81 * u + 50 * u, CGRectGetMaxY(safe) - 82 * u);
}

- (CATextLayer *)textLayerNamed:(NSString *)name inLayer:(CALayer *)layer {
    if ([layer isKindOfClass:CATextLayer.class] && [(id)((CATextLayer *)layer).string isEqual:name]) return (CATextLayer *)layer;
    for (CALayer *child in layer.sublayers) {
        CATextLayer *found = [self textLayerNamed:name inLayer:child];
        if (found) return found;
    }
    return nil;
}

- (UIButton *)menuButtonInPad:(UIView *)pad {
    for (UIView *v in pad.subviews) if ([v isKindOfClass:UIButton.class] && [v.accessibilityLabel isEqual:@"Menu"]) return (UIButton *)v;
    XCTFail(@"Expected the gamepad's menu button");
    return nil;
}

- (CGPoint)controlCenterNamed:(NSString *)name inPad:(UIView *)pad {
    CATextLayer *label = [self textLayerNamed:name inLayer:pad.layer];
    XCTAssertNotNil(label, @"Expected a visible control label named %@", name);
    return CGPointMake(CGRectGetMidX(label.frame), CGRectGetMidY(label.frame));
}

- (CGRect)controlPathBoundsNamed:(NSString *)name inPad:(UIView *)pad {
    CATextLayer *label = [self textLayerNamed:name inLayer:pad.layer];
    XCTAssertNotNil(label, @"Expected a visible control label named %@", name);
    CAShapeLayer *shape = (CAShapeLayer *)label.superlayer;
    XCTAssertTrue(shape.path != NULL, @"Expected the control to have a rendered path");
    return CGPathGetBoundingBox(shape.path);
}

- (BOOL)controlNamed:(NSString *)name containsPoint:(CGPoint)point inPad:(UIView *)pad {
    CATextLayer *label = [self textLayerNamed:name inLayer:pad.layer];
    XCTAssertNotNil(label, @"Expected a visible control label named %@", name);
    CAShapeLayer *shape = (CAShapeLayer *)label.superlayer;
    XCTAssertTrue(shape.path != NULL, @"Expected the control to have a rendered path");
    return CGPathContainsPoint(shape.path, NULL, point, false);
}

- (void)assertButton:(uint64_t)button at:(CGPoint)point onPad:(UIView *)pad time:(NSTimeInterval)time {
    DuoFakeTouch *touch = [self touchAt:point time:time];
    [self beginTouches:@[touch] onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.buttons, button, @"The enlarged hit area should select exactly the nearest button");
    [self endTouches:@[touch] onPad:pad cancelled:NO];
}

- (void)testSimultaneousFaceButtonsAndVideoTouchKeepIndependentSlots {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGPoint a = [self faceAIn:layout bounds:bounds];
    CGFloat u = MIN(MIN(layout.controls.size.height / 430.0, layout.controls.size.width / 700.0), 1.3);
    CGPoint b = CGPointMake(a.x - 50 * u, a.y + 50 * u);
    CGPoint video = CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game));
    DuoFakeTouch *ta = [self touchAt:a time:1], *tb = [self touchAt:b time:1], *tv = [self touchAt:video time:1];

    [self beginTouches:@[ta, tb, tv] onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.buttons & (DM_BTN_A | DM_BTN_B), DM_BTN_A | DM_BTN_B);
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);

    [self endTouches:@[ta] onPad:pad cancelled:NO];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons & DM_BTN_A, 0);
    XCTAssertNotEqual(input.buttons & DM_BTN_B, 0);
    XCTAssertEqual(input.touch_count, 1);

    [self endTouches:@[tb, tv] onPad:pad cancelled:YES];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0);
    XCTAssertEqual(input.touch_count, 0);
}

- (void)testVideoCoordinatesClampAtCornersAndIgnoreFoldAndControlArea {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    DuoFakeTouch *touch = [self touchAt:CGPointMake(CGRectGetMinX(layout.game), CGRectGetMinY(layout.game)) time:1];
    [self beginTouches:@[touch] onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0, 0.001);

    [self moveTouch:touch to:CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game)) onPad:pad];
    input = duo_harness_input();
    XCTAssertEqual(input.touches[0].id, 0);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);

    [self moveTouch:touch to:CGPointMake(CGRectGetMaxX(layout.game) - 0.001, CGRectGetMaxY(layout.game) - 0.001) onPad:pad];
    input = duo_harness_input();
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.999, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.999, 0.001);

    [self endTouches:@[touch] onPad:pad cancelled:NO];
    DuoFakeTouch *foldGap = [self touchAt:CGPointMake(CGRectGetMidX(bounds), CGRectGetMinY(layout.controls) - 10) time:2];
    [self beginTouches:@[foldGap] onPad:pad];
    input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 0);
    XCTAssertEqual(input.buttons, 0);
    [self endTouches:@[foldGap] onPad:pad cancelled:NO];

    CGRect lower = layout.controls;
    // The lower-panel midpoint can now fall on the portrait D-pad. Use the bottom-centre
    // safe-area strip, clear of the anchored thumb groups, to verify controls do not claim it.
    DuoFakeTouch *outside = [self touchAt:CGPointMake(CGRectGetMidX(lower), CGRectGetMaxY(lower) - 10) time:2];
    [self beginTouches:@[outside] onPad:pad];
    input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 0);
    XCTAssertEqual(input.buttons, 0);
    [self endTouches:@[outside] onPad:pad cancelled:NO];

    DuoFakeTouch *rightThirdVideo = [self touchAt:CGPointMake(CGRectGetMaxX(layout.game) - 1, CGRectGetMidY(layout.game)) time:3];
    [self beginTouches:@[rightThirdVideo] onPad:pad];
    input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqual(input.rx, 0);
    XCTAssertEqual(input.ry, 0);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.997, 0.002);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
    [self endTouches:@[rightThirdVideo] onPad:pad cancelled:NO];
}

- (void)testTouchSlidingOntoThePictureStartsThere {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGFloat midX = CGRectGetMidX(layout.game), below = CGRectGetMaxY(layout.game) + 6;
    DuoFakeTouch *slide = [self touchAt:CGPointMake(midX, below) time:1];
    [self beginTouches:@[slide] onPad:pad];
    XCTAssertEqual(duo_harness_input().touch_count, 0);
    [self moveTouch:slide to:CGPointMake(midX + 20, below) onPad:pad];
    XCTAssertEqual(duo_harness_input().touch_count, 0, @"Still beside the picture");
    [self moveTouch:slide to:CGPointMake(midX, CGRectGetMaxY(layout.game) - 1) onPad:pad];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
    XCTAssertGreaterThan(input.touches[0].y, 0.98);
    [self moveTouch:slide to:CGPointMake(midX, CGRectGetMidY(layout.game)) onPad:pad];
    XCTAssertEqualWithAccuracy(duo_harness_input().touches[0].y, 0.5, 0.001);
    [self endTouches:@[slide] onPad:pad cancelled:NO];
    XCTAssertEqual(duo_harness_input().touch_count, 0);

    // A finger a layout change released does not come back by moving
    DuoFakeTouch *released = [self touchAt:CGPointMake(midX, below) time:2];
    [self beginTouches:@[released] onPad:pad];
    dm_gamepad_arrange(pad, dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9));
    dm_gamepad_arrange(pad, layout);
    [self moveTouch:released to:CGPointMake(midX, CGRectGetMidY(layout.game)) onPad:pad];
    XCTAssertEqual(duo_harness_input().touch_count, 0);
    [self endTouches:@[released] onPad:pad cancelled:NO];
}

- (void)testLiftReportsWhereTheFingerLeft {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout layout = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGFloat midY = CGRectGetMidY(layout.game);
    DuoFakeTouch *flick = [self touchAt:CGPointMake(CGRectGetMidX(layout.game), midY) time:1];
    [self beginTouches:@[flick] onPad:pad];
    [self moveTouch:flick to:CGPointMake(CGRectGetMinX(layout.game) + layout.game.size.width * 0.8, midY) onPad:pad];
    flick.point = CGPointMake(CGRectGetMaxX(layout.game) - 1, midY);   // the lift is past the last move
    [self endTouches:@[flick] onPad:pad cancelled:NO];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.touch_count, 0);
    XCTAssertEqual(input.last_touch_count, 1);
    XCTAssertGreaterThan(input.last_touches[0].x, 0.99);
}

- (void)testNoOpArrangePreservesHeldInputs {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout separated = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:separated bounds:bounds];
    DuoFakeTouch *video = [self touchAt:CGPointMake(CGRectGetMidX(separated.game), CGRectGetMidY(separated.game)) time:1];
    DuoFakeTouch *button = [self touchAt:[self faceAIn:separated bounds:bounds] time:1];
    [self beginTouches:@[video, button] onPad:pad];

    dm_gamepad_arrange(pad, separated);
    DuoHarnessInput input = duo_harness_input();
    XCTAssertNotEqual(input.buttons & DM_BTN_A, 0);
    XCTAssertEqual(input.touch_count, 1);
    XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
    XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
    [self endTouches:@[video, button] onPad:pad cancelled:NO];
}

- (void)testPoseChangeReleasesHeldButtonAndGameTouch {
    CGRect bounds = CGRectMake(0, 0, 390, 844);
    DmLayout separated = [self separatedLayout:bounds];
    UIView *pad = [self padForLayout:separated bounds:bounds];
    DuoFakeTouch *video = [self touchAt:CGPointMake(CGRectGetMidX(separated.game), CGRectGetMidY(separated.game)) time:1];
    DuoFakeTouch *button = [self touchAt:[self faceAIn:separated bounds:bounds] time:1];
    [self beginTouches:@[video, button] onPad:pad];
    XCTAssertNotEqual(duo_harness_input().buttons & DM_BTN_A, 0);
    XCTAssertEqual(duo_harness_input().touch_count, 1);

    dm_gamepad_arrange(pad, dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9));
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0);
    XCTAssertEqual(input.touch_count, 0);
    [self endTouches:@[video, button] onPad:pad cancelled:NO];
}

- (void)testConnectedVirtualControllerKeepsVideoTouchAndMapsPhysicalButtons {
    if (@available(iOS 17.0, *)) {
        [self setHarnessControllers:nil notification:nil];
        CGRect bounds = CGRectMake(0, 0, 844, 390);
        DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
        UIView *pad = [self padForLayout:layout bounds:bounds];
        GCVirtualControllerConfiguration *config = [GCVirtualControllerConfiguration new];
        config.hidden = YES;
        config.elements = [NSSet setWithArray:@[GCInputButtonA, GCInputButtonB, GCInputButtonX, GCInputButtonY,
                                                 GCInputLeftShoulder, GCInputRightShoulder, GCInputButtonMenu,
                                                 GCInputLeftThumbstick, GCInputRightThumbstick, GCInputDirectionPad]];
        GCVirtualController *controller = [[GCVirtualController alloc] initWithConfiguration:config];
        XCTestExpectation *connected = [self expectationWithDescription:@"virtual controller connected"];
        __block NSError *connectError;
        [controller connectWithReplyHandler:^(NSError *error) { connectError = error; [connected fulfill]; }];
        [self waitForExpectations:@[connected] timeout:5];
        if (connectError || !controller.controller.extendedGamepad) {
            [controller disconnect];
            XCTSkip(@"Simulator virtual extended gamepad is unavailable");
        }
        [self setHarnessControllers:@[controller.controller] notification:GCControllerDidConnectNotification];

        [controller setValue:1 forButtonElement:GCInputButtonB];
        NSPredicate *hasA = [NSPredicate predicateWithBlock:^BOOL(id object, NSDictionary *bindings) {
            (void)object; (void)bindings; return (duo_harness_state().players[0].buttons & DM_BTN_A) != 0;
        }];
        [self expectationForPredicate:hasA evaluatedWithObject:self handler:nil];
        [self waitForExpectationsWithTimeout:5 handler:nil];

        CGRect portrait = CGRectMake(0, 0, 390, 844);
        DmLayout separated = [self separatedLayout:portrait];
        pad.frame = portrait;
        dm_gamepad_arrange(pad, separated);
        [pad setNeedsLayout]; [pad layoutIfNeeded];
        XCTAssertNotEqual(duo_harness_state().players[0].buttons & DM_BTN_A, 0,
                          @"Changing the UI pose must preserve player one's controller state");

        DuoFakeTouch *video = [self touchAt:CGPointMake(CGRectGetMidX(separated.game), CGRectGetMidY(separated.game)) time:1];
        [self beginTouches:@[video] onPad:pad];
        DuoHarnessInput input = duo_harness_input();
        XCTAssertNotEqual(duo_harness_state().players[0].buttons & DM_BTN_A, 0);
        XCTAssertEqual(input.touch_count, 1);
        XCTAssertEqualWithAccuracy(input.touches[0].x, 0.5, 0.001);
        XCTAssertEqualWithAccuracy(input.touches[0].y, 0.5, 0.001);
        [self endTouches:@[video] onPad:pad cancelled:NO];
        [controller setValue:0 forButtonElement:GCInputButtonB];
        [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
        [controller disconnect];
    } else {
        XCTSkip(@"Virtual controllers require iOS 17 or later");
    }
}


- (void)testLiveJoyConMapsSidewaysAndKeepsItsOwnPlayer {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    [self padForLayout:dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:bounds];
    DuoLiveController *joy = [[DuoLiveController alloc] initWithCategory:@"Nintendo Switch Joy-Con (R)"];
    DuoLiveController *remote = [[DuoLiveController alloc] initWithCategory:@"Siri Remote"];
    [self setHarnessControllers:@[(GCController *)joy, (GCController *)remote] notification:GCControllerDidConnectNotification];
    XCTAssertEqual(duo_harness_state().connected_players, 1u);
    XCTAssertNil(remote.input.elementValueDidChangeHandler);

    NSArray *names = @[GCInputButtonX, GCInputButtonA, GCInputButtonY, GCInputButtonB,
                       GCInputLeftShoulder, GCInputRightShoulder, GCInputButtonMenu];
    const uint64_t mapped[] = {DM_BTN_A, DM_BTN_B, DM_BTN_X, DM_BTN_Y, DM_BTN_L, DM_BTN_R, DM_BTN_PLUS};
    for (NSUInteger i = 0; i < names.count; i++) {
        [joy.input setPressed:YES button:names[i]];
        XCTAssertEqual(duo_harness_state().players[0].buttons, mapped[i]);
        [joy.input setPressed:NO button:names[i]];
        XCTAssertEqual(duo_harness_state().players[0].buttons, 0u);
    }
    [joy.input moveX:1 y:-1];
    DuoHarnessPlayerInput player = duo_harness_state().players[0];
    XCTAssertEqual(player.lx, 32767);
    XCTAssertEqual(player.ly, -32767);
    XCTAssertEqual(player.rx, 0);
    XCTAssertEqual(player.ry, 0);

    GCController *extended = [GCController controllerWithExtendedGamepad];
    [self setHarnessControllers:@[extended, (GCController *)joy] notification:GCControllerDidConnectNotification];
    uint32_t other = duo_harness_state().connected_players & ~1u;
    XCTAssertEqual(__builtin_popcount(other), 1);
    if (other) {
        int slot = __builtin_ctz(other);
        [self deliverSnapshotChangeFor:extended button:extended.extendedGamepad.buttonB value:1];
        [joy.input setPressed:YES button:GCInputButtonA];
        XCTAssertEqual(duo_harness_state().players[0].buttons, DM_BTN_B);
        XCTAssertEqual(duo_harness_state().players[slot].buttons, DM_BTN_A);

        DuoLiveHandler stale = joy.input.elementValueDidChangeHandler;
        [self setHarnessControllers:@[extended] notification:GCControllerDidDisconnectNotification];
        XCTAssertNil(joy.input.elementValueDidChangeHandler);
        if (stale) stale((id)joy.input, (id)joy.input.buttons[GCInputButtonA]);
        DuoHarnessState state = duo_harness_state();
        XCTAssertEqual(state.connected_players, other);
        XCTAssertEqual(state.players[0].buttons, 0u);
        XCTAssertEqual(state.players[0].lx, 0);
        XCTAssertEqual(state.players[slot].buttons, DM_BTN_A);
    }
    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
}

- (void)testLiveJoyConsJoinOnButtonAndKeepPromptInputOutOfGame {
    UIWindow *window = [self harnessRootViewController].view.window;
    XCTAssertTrue(window && front_metal_layer());
    if (!window || !front_metal_layer()) return;

    const char *env = getenv("DM_PAD_PRESS_TO_JOIN");
    NSString *saved = env ? @(env) : nil;
    setenv("DM_PAD_PRESS_TO_JOIN", "1", 1);
    CGRect bounds = window.bounds;
    [self padForLayout:dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:bounds];
    if (saved) setenv("DM_PAD_PRESS_TO_JOIN", saved.UTF8String, 1);
    else unsetenv("DM_PAD_PRESS_TO_JOIN");

    DuoLiveController *left = [[DuoLiveController alloc] initWithCategory:@"Nintendo Switch Joy-Con (L)"];
    DuoLiveController *right = [[DuoLiveController alloc] initWithCategory:@"Nintendo Switch Joy-Con (R)"];
    left.playerIndex = GCControllerPlayerIndex3;
    [self setHarnessControllers:@[(GCController *)right, (GCController *)left] notification:GCControllerDidConnectNotification];
    XCTAssertEqual(duo_harness_state().connected_players, 0u);
    XCTAssertEqual(left.playerIndex, GCControllerPlayerIndexUnset, @"Waiting controllers must clear any stale player index");
    XCTAssertEqual(right.playerIndex, GCControllerPlayerIndexUnset);
    [left.input moveX:1 y:0];
    [left.input setPressed:YES button:GCInputButtonHome];
    XCTAssertEqual(duo_harness_state().connected_players, 0u, @"Stick and system Home must not join a player");
    [left.input setPressed:YES button:GCInputLeftShoulder];
    XCTAssertEqual(duo_harness_state().connected_players, 1u, @"First press gets player 1 even when listed second");
    XCTAssertEqual(left.playerIndex, GCControllerPlayerIndex1);
    XCTAssertEqual(duo_harness_state().players[0].buttons, DM_BTN_L);

    NSUInteger originalSubviews = window.subviews.count;
    XCTestExpectation *closed = [self expectationWithDescription:@"controller prompt returns"];
    __block int result = -1;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        result = front_ctrl_support(2, 2);
        [closed fulfill];
    });
    NSPredicate *shown = [NSPredicate predicateWithBlock:^BOOL(UIWindow *candidate, NSDictionary *bindings) {
        (void)bindings; return candidate.subviews.count > originalSubviews;
    }];
    XCTNSPredicateExpectation *open = [[XCTNSPredicateExpectation alloc] initWithPredicate:shown object:window];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[open] timeout:5], XCTWaiterResultCompleted);
    XCTAssertEqual(duo_harness_state().players[0].buttons, 0u);
    [right.input setPressed:YES button:GCInputButtonA];   // Switch B joins the second player and completes the prompt
    [self waitForExpectations:@[closed] timeout:5];
    XCTAssertEqual(result, 1);
    XCTAssertEqual(duo_harness_state().connected_players, 3u);
    XCTAssertEqual(right.playerIndex, GCControllerPlayerIndex2);
    XCTAssertEqual(duo_harness_state().players[1].buttons, 0u, @"The button that closed the prompt is held back until release");
    [right.input setPressed:NO button:GCInputButtonA];
    XCTAssertEqual(duo_harness_state().players[0].buttons, DM_BTN_L, @"Both players' current input is restored on release");
    [right.input setPressed:YES button:GCInputButtonA];
    XCTAssertEqual(duo_harness_state().players[1].buttons, DM_BTN_B);
    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
    XCTAssertEqual(left.playerIndex, GCControllerPlayerIndexUnset);
    XCTAssertEqual(right.playerIndex, GCControllerPlayerIndexUnset);
}

- (void)testControllersKeepIndependentPlayersAndLayoutKeepsMotionState {
    if (@available(iOS 13.0, *)) {
        GCController *first = [GCController controllerWithExtendedGamepad];
        GCController *second = [GCController controllerWithExtendedGamepad];
        XCTAssertTrue(first.isSnapshot);
        XCTAssertTrue(second.isSnapshot);
        [self setHarnessControllers:@[first, second] notification:GCControllerDidConnectNotification];
        XCTAssertEqual(first.playerIndex, GCControllerPlayerIndex1);
        XCTAssertEqual(second.playerIndex, GCControllerPlayerIndex2);

        CGRect bounds = CGRectMake(0, 0, 844, 390);
        UIView *pad = [self padForLayout:dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9) bounds:bounds];
        [self deliverSnapshotChangeFor:first button:first.extendedGamepad.buttonB value:1];
        [self deliverSnapshotChangeFor:second button:second.extendedGamepad.buttonA value:1];
        DuoHarnessState state = duo_harness_state();
        XCTAssertEqual(state.connected_players, 0x3);
        XCTAssertEqual(state.players[0].buttons, DM_BTN_A);
        XCTAssertEqual(state.players[1].buttons, DM_BTN_B);
        GCExtendedGamepadValueChangedHandler staleFirstHandler = first.extendedGamepad.valueChangedHandler;

        const float acceleration[] = {0.25f, -0.5f, 0.75f};
        const float rotation[] = {-1.0f, 2.0f, -3.0f};
        dm_motion_set(1, acceleration, rotation);
        CGRect portrait = CGRectMake(0, 0, 390, 844);
        DmLayout separated = [self separatedLayout:portrait];
        pad.frame = portrait;
        dm_gamepad_arrange(pad, separated);
        [pad layoutIfNeeded];
        state = duo_harness_state();
        XCTAssertEqual(state.connected_players, 0x3);
        XCTAssertEqual(state.players[0].buttons, DM_BTN_A);
        XCTAssertEqual(state.players[1].buttons, DM_BTN_B);
        XCTAssertEqual(state.controller_motion_mask & (1u << 1), 1u << 1,
                       @"Changing the UI pose must not clear player two's motion source");
        for (NSUInteger axis = 0; axis < 3; axis++) {
            XCTAssertEqualWithAccuracy(state.controller_motion[1].acceleration[axis], acceleration[axis], 0.001);
            XCTAssertEqualWithAccuracy(state.controller_motion[1].rotation[axis], rotation[axis], 0.001);
        }

        // Reordering the connected-controller snapshot must not move either player's slot.
        [self setHarnessControllers:@[second, first] notification:GCControllerDidConnectNotification];
        [self setHarnessControllers:@[second] notification:GCControllerDidDisconnectNotification];
        XCTAssertEqual(first.playerIndex, GCControllerPlayerIndexUnset);
        XCTAssertEqual(second.playerIndex, GCControllerPlayerIndex2);
        state = duo_harness_state();
        XCTAssertEqual(state.connected_players, 0x2);
        XCTAssertEqual(state.players[0].buttons, 0);
        XCTAssertEqual(state.players[1].buttons, DM_BTN_B);
        XCTAssertEqual(state.controller_motion_mask & 0x3, 0x2,
                       @"Disconnecting player one must leave player two's motion source intact");
        if (staleFirstHandler) staleFirstHandler(first.extendedGamepad, first.extendedGamepad.buttonB);
        state = duo_harness_state();
        XCTAssertEqual(state.players[0].buttons, 0,
                       @"A queued callback from the disconnected controller must not reclaim its slot");
        XCTAssertEqual(state.players[1].buttons, DM_BTN_B);

        [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
        XCTAssertEqual(second.playerIndex, GCControllerPlayerIndexUnset);
        state = duo_harness_state();
        XCTAssertEqual(state.connected_players, 0);
        XCTAssertEqual(state.players[1].buttons, 0);
        XCTAssertEqual(state.controller_motion_mask & (1u << 1), 0,
                       @"Disconnecting player two clears its motion source");
    }
}

// Rotation (DM_ROTATION): the view controllers' mask and the app's, which replaces the Info.plist list (main.m), so a phone can be locked upright
- (void)testRotationSettingSetsTheOrientationMasks {
    const UIInterfaceOrientationMask all = UIInterfaceOrientationMaskAll, land = UIInterfaceOrientationMaskLandscape,
        upright = UIInterfaceOrientationMaskPortrait | UIInterfaceOrientationMaskPortraitUpsideDown;
    XCTAssertEqual(dm_rotation_mask(NULL, all), all);
    XCTAssertEqual(dm_rotation_mask("auto", land), land, @"auto keeps the device's own list");
    XCTAssertEqual(dm_rotation_mask("landscape", all), land);
    XCTAssertEqual(dm_rotation_mask("portrait", land), upright, @"portrait is allowed even where the Info.plist lists only landscape");
    XCTAssertEqual(dm_rotation_mask("sideways", land), land, @"an unknown value is auto");

    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    [root.view layoutIfNeeded];
    unsetenv("DM_ROTATION");
    BOOL pad = UIDevice.currentDevice.userInterfaceIdiom == UIUserInterfaceIdiomPad;
    XCTAssertEqual(root.supportedInterfaceOrientations, all);
    XCTAssertEqual(front_ios_app_orientations(), pad ? all : land, @"auto: the Info.plist list for this device");
    XCTAssertTrue(dm_setting_live("DM_ROTATION", NULL), @"the in-game menu offers Rotation");
    dm_setting_live("DM_ROTATION", "landscape");
    XCTAssertEqual(root.supportedInterfaceOrientations, land);
    XCTAssertEqual(front_ios_app_orientations(), land);
    dm_setting_live("DM_ROTATION", "portrait");
    XCTAssertEqual(root.supportedInterfaceOrientations, upright);
    XCTAssertEqual(front_ios_app_orientations(), upright);
    dm_setting_live("DM_ROTATION", "auto");
    XCTAssertEqual(root.supportedInterfaceOrientations, all);
    XCTAssertEqual(front_ios_app_orientations(), pad ? all : land);
    unsetenv("DM_ROTATION");
}

- (UIView *)attachedPadForBounds:(CGRect)bounds layout:(DmLayout)layout {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    [root.view addSubview:pad];
    [pad layoutIfNeeded];
    [self addTeardownBlock:^{ [pad removeFromSuperview]; }];
    return pad;
}

- (void)flushMainQueue {
    XCTestExpectation *flushed = [self expectationWithDescription:@"flush main queue"];
    dispatch_async(dispatch_get_main_queue(), ^{ [flushed fulfill]; });
    [self waitForExpectations:@[flushed] timeout:5];
}

- (void)testPhysicalKeyboardMapsMacButtonsSticksShiftRightStickAndIgnoresCommand {
    DuoFakeKeyboard *keyboard = [DuoFakeKeyboard new];
    [self setHarnessKeyboard:keyboard notification:nil object:nil];
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self attachedPadForBounds:bounds layout:layout];
    CALayer *controls = [self textLayerNamed:@"A" inLayer:pad.layer].superlayer.superlayer;
    XCTAssertNotNil(keyboard.keyboardInput.keyChangedHandler, @"Startup discovers an already-connected physical keyboard");
    XCTAssertEqual(keyboard.handlerQueue, dispatch_get_main_queue());
    XCTAssertFalse(controls.hidden, @"An attached keyboard alone keeps virtual controls visible (iPad keyboard case)");

    // Unmapped keys, modifier-only keys, Command shortcuts, and key releases do not hide virtual controls.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyP pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyP pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftShift pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftShift pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftGUI pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftGUI pressed:NO];
    XCTAssertFalse(controls.hidden, @"Unmapped keys, modifiers, Command combos, and releases leave virtual controls visible");

    const struct { GCKeyCode code; uint64_t bit; } buttons[] = {
        {GCKeyCodeKeyJ, DM_BTN_A}, {GCKeyCodeKeyK, DM_BTN_B}, {GCKeyCodeKeyU, DM_BTN_X}, {GCKeyCodeKeyI, DM_BTN_Y},
        {GCKeyCodeKeyF, DM_BTN_LS}, {GCKeyCodeKeyG, DM_BTN_RS},
        {GCKeyCodeKeyQ, DM_BTN_L}, {GCKeyCodeKeyE, DM_BTN_R}, {GCKeyCodeKeyZ, DM_BTN_ZL}, {GCKeyCodeKeyC, DM_BTN_ZR},
        {GCKeyCodeReturnOrEnter, DM_BTN_PLUS}, {GCKeyCodeTab, DM_BTN_MINUS},
        {GCKeyCodeLeftArrow, DM_BTN_LEFT}, {GCKeyCodeUpArrow, DM_BTN_UP},
        {GCKeyCodeRightArrow, DM_BTN_RIGHT}, {GCKeyCodeDownArrow, DM_BTN_DOWN},
        {GCKeyCodeOpenBracket, DM_BTN_RSL}, {GCKeyCodeCloseBracket, DM_BTN_RSR},
        {GCKeyCodeSpacebar, DM_BTN_SHAKE},
    };
    for (size_t i = 0; i < sizeof buttons / sizeof *buttons; i++) {
        [keyboard.keyboardInput setKey:buttons[i].code pressed:YES];
        XCTAssertTrue(controls.hidden, @"Mapped key press hides virtual controls");
        XCTAssertEqual(duo_harness_input().buttons, buttons[i].bit);
        [keyboard.keyboardInput setKey:buttons[i].code pressed:NO];
        XCTAssertEqual(duo_harness_input().buttons, 0u);
    }

    // Left stick (WASD), diagonal and opposing cancellation.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyD pressed:YES];
    DuoHarnessInput input = duo_harness_input();
    XCTAssertEqual(input.lx, DM_STICK_MAX);
    XCTAssertEqual(input.ly, DM_STICK_MAX);
    [keyboard.keyboardInput setKey:GCKeyCodeKeyS pressed:YES];
    XCTAssertEqual(duo_harness_input().ly, 0, @"Opposing W and S cancel on the vertical axis");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:NO];
    XCTAssertEqual(duo_harness_input().ly, -DM_STICK_MAX);
    [keyboard.keyboardInput setKey:GCKeyCodeKeyS pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyD pressed:NO];
    XCTAssertEqual(duo_harness_input().lx, 0);
    XCTAssertEqual(duo_harness_input().ly, 0);

    // Shift + arrows drive the right stick and release cleanly even if Shift is released first.
    [keyboard.keyboardInput setKey:GCKeyCodeLeftShift pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeRightArrow pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeUpArrow pressed:YES];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0u);
    XCTAssertEqual(input.rx, DM_STICK_MAX);
    XCTAssertEqual(input.ry, DM_STICK_MAX);
    [keyboard.keyboardInput setKey:GCKeyCodeLeftShift pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeRightArrow pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeUpArrow pressed:NO];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0u);
    XCTAssertEqual(input.rx, 0);
    XCTAssertEqual(input.ry, 0);

    // D-pad arrow pressed without Shift still releases cleanly if Shift is held at release.
    [keyboard.keyboardInput setKey:GCKeyCodeLeftArrow pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_LEFT);
    [keyboard.keyboardInput setKey:GCKeyCodeRightShift pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftArrow pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeRightShift pressed:NO];
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    XCTAssertEqual(duo_harness_input().rx, 0);

    // Command shortcuts are ignored on press while held game keys stay active and still release cleanly.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftGUI pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    input = duo_harness_input();
    XCTAssertEqual(input.buttons, 0u, @"Command+J must not reach the game");
    XCTAssertEqual(input.ly, DM_STICK_MAX, @"Pressing Command does not drop unrelated held movement");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:NO];
    XCTAssertEqual(duo_harness_input().ly, 0, @"Releasing a key while Command is held still releases it");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeLeftGUI pressed:NO];

    // Unmapped key produces no input.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyP pressed:YES];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyP pressed:NO];
    XCTAssertEqual(duo_harness_input().buttons, 0u);
}

- (void)testPhysicalKeyboardHotplugStaleCallbacksAndVisibilityWithControllersAndMenuGear {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self attachedPadForBounds:bounds layout:layout];
    [self flushMainQueue];
    CALayer *controls = [self textLayerNamed:@"A" inLayer:pad.layer].superlayer.superlayer;
    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint start = menu.center, faceY = [self controlCenterNamed:@"Y" inPad:pad];
    XCTAssertFalse(controls.hidden);

    // Hold virtual touch Y, then connect a physical keyboard: controls stay visible and touch Y stays held until a mapped key is pressed.
    DuoFakeTouch *touchY = [self touchAt:faceY time:1];
    [self beginTouches:@[touchY] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_Y);

    DuoFakeKeyboard *keyboard1 = [DuoFakeKeyboard new];
    [self setHarnessKeyboard:keyboard1 notification:GCKeyboardDidConnectNotification object:keyboard1];
    [pad layoutIfNeeded];
    XCTAssertFalse(controls.hidden, @"Connecting a keyboard alone does not hide virtual controls");
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_Y, @"Connecting a keyboard alone does not drop held virtual controls");

    // First mapped key press hides controls, clears held virtual controls, and keeps the new keyboard input active.
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyW pressed:YES];
    [pad layoutIfNeeded];
    XCTAssertTrue(controls.hidden, @"First mapped key press hides virtual controls");
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Hiding on key press clears held virtual controls");
    XCTAssertEqual(duo_harness_input().ly, DM_STICK_MAX, @"The key press that hides controls still reaches the game");
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyW pressed:NO];

    // Hit-testing the menu button or face area and indirect pointer clicks (Magic Keyboard trackpad) keep controls hidden and route game touches.
    XCTAssertEqual([pad hitTest:menu.center withEvent:nil], menu);
    XCTAssertEqual([pad hitTest:faceY withEvent:nil], pad);
    XCTAssertTrue(controls.hidden, @"hitTest alone must not reveal keyboard-hidden controls");
    DuoFakeTouch *pointerTouch = [self touchAt:CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game)) time:2];
    pointerTouch.touchType = UITouchTypeIndirectPointer;
    [self beginTouches:@[pointerTouch] onPad:pad];
    XCTAssertTrue(controls.hidden, @"Indirect pointer clicks must not restore virtual controls");
    XCTAssertEqual(duo_harness_input().touch_count, 1, @"Game touches continue to route while keyboard hides virtual controls");
    [self endTouches:@[pointerTouch] onPad:pad cancelled:NO];

    // Drag menu gear onto the hidden face-Y area (allowed while keyboard-hidden; Y stays inside menuTravelArea under any window safe insets).
    DuoMenuPan *pan = [DuoMenuPan new];
    pan.phase = UIGestureRecognizerStateEnded;
    pan.delta = CGPointMake(faceY.x - start.x, faceY.y - start.y);
    [pad dragMenu:pan];
    XCTAssertEqualWithAccuracy(menu.center.x, faceY.x, 0.01);
    XCTAssertEqualWithAccuracy(menu.center.y, faceY.y, 0.01);

    // Direct touch on face Y brings controls back immediately, counts as pressing Y, and moves the overlapping gear back to default.
    DuoFakeTouch *wakeY = [self touchAt:faceY time:3];
    [self beginTouches:@[wakeY] onPad:pad];
    [pad layoutIfNeeded];
    XCTAssertFalse(controls.hidden, @"Direct screen touch restores keyboard-hidden controls");
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_Y, @"The waking touch also counts as a normal control press");
    XCTAssertTrue(CGPointEqualToPoint(menu.center, start), @"Menu gear returns to default when direct touch restores controls");
    [self endTouches:@[wakeY] onPad:pad cancelled:NO];

    // Hide again on a mapped key press; a direct touch off controls restores controls and routes to the game touch screen.
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyK pressed:YES];
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyK pressed:NO];
    XCTAssertTrue(controls.hidden);
    DuoFakeTouch *gameTouch = [self touchAt:CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game)) time:4];
    [self beginTouches:@[gameTouch] onPad:pad];
    XCTAssertFalse(controls.hidden);
    XCTAssertEqual(duo_harness_input().touch_count, 1);
    [self endTouches:@[gameTouch] onPad:pad cancelled:NO];

    // Hiding controls again automatically restores the saved gear spot on face Y before testing controller and hotplug interactions.
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyK pressed:YES];
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyK pressed:NO];
    [pad layoutIfNeeded];
    XCTAssertTrue(controls.hidden);
    XCTAssertEqualWithAccuracy(menu.center.x, faceY.x, 0.01);
    XCTAssertEqualWithAccuracy(menu.center.y, faceY.y, 0.01);

    // Connect two controllers alongside the keyboard: both stay independent and keyboard still feeds dm_input_set.
    GCController *first = [GCController controllerWithExtendedGamepad];
    GCController *second = [GCController controllerWithExtendedGamepad];
    [self setHarnessControllers:@[first, second] notification:GCControllerDidConnectNotification];
    [self flushMainQueue];
    [keyboard1.keyboardInput setKey:GCKeyCodeKeyU pressed:YES];
    [self deliverSnapshotChangeFor:first button:first.extendedGamepad.buttonB value:1];
    [self deliverSnapshotChangeFor:second button:second.extendedGamepad.buttonA value:1];
    DuoHarnessState state = duo_harness_state();
    XCTAssertEqual(__builtin_popcount(state.connected_players), 2);
    uint32_t secondMask = state.connected_players & ~1u;
    XCTAssertEqual(__builtin_popcount(secondMask), 1);
    int secondSlot = secondMask ? __builtin_ctz(secondMask) : 1;
    XCTAssertEqual(state.input.buttons, DM_BTN_X);
    XCTAssertEqual(state.players[0].buttons, DM_BTN_A);
    XCTAssertEqual(state.players[secondSlot].buttons, DM_BTN_B);

    // Disconnect keyboard while controllers remain: keyboard clears, stale callback ignored, controllers & hidden controls stay intact.
    GCKeyboardValueChangedHandler staleHandler = keyboard1.keyboardInput.keyChangedHandler;
    [self setHarnessKeyboard:nil notification:GCKeyboardDidDisconnectNotification object:keyboard1];
    XCTAssertNil(keyboard1.keyboardInput.keyChangedHandler);
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    XCTAssertTrue(controls.hidden, @"Virtual controls stay hidden while controllers remain connected");
    XCTAssertEqual(duo_harness_state().players[0].buttons, DM_BTN_A);
    XCTAssertEqual(duo_harness_state().players[secondSlot].buttons, DM_BTN_B);
    if (staleHandler) staleHandler((GCKeyboardInput *)keyboard1.keyboardInput, (GCDeviceButtonInput *)[keyboard1.keyboardInput buttonForKeyCode:GCKeyCodeKeyJ], GCKeyCodeKeyJ, YES);
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Stale callback from a disconnected keyboard is ignored");

    // Reconnect a new keyboard, disconnect both controllers: controls return until a mapped key is pressed on keyboard2.
    DuoFakeKeyboard *keyboard2 = [DuoFakeKeyboard new];
    [self setHarnessKeyboard:keyboard2 notification:GCKeyboardDidConnectNotification object:keyboard2];
    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
    [self flushMainQueue];
    [pad layoutIfNeeded];
    XCTAssertFalse(controls.hidden, @"Disconnecting controllers restores controls even while a keyboard remains attached");
    XCTAssertTrue(CGPointEqualToPoint(menu.center, start));
    [keyboard2.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    [pad layoutIfNeeded];
    XCTAssertTrue(controls.hidden, @"Pressing a mapped key on the new keyboard hides virtual controls");
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    XCTAssertEqualWithAccuracy(menu.center.x, faceY.x, 0.01);
    XCTAssertEqualWithAccuracy(menu.center.y, faceY.y, 0.01);

    // A stale background disconnect notification for keyboard1 must not drop keyboard2.
    XCTestExpectation *staleDisconnect = [self expectationWithDescription:@"background disconnect posted"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        [[NSNotificationCenter defaultCenter] postNotificationName:GCKeyboardDidDisconnectNotification object:keyboard1];
        [staleDisconnect fulfill];
    });
    [self waitForExpectations:@[staleDisconnect] timeout:5];
    [self flushMainQueue];
    XCTAssertTrue(controls.hidden, @"Stale disconnect of an older keyboard must not drop the active keyboard");
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A, @"Stale disconnect must not clear held keys on the active keyboard");
    [keyboard2.keyboardInput setKey:GCKeyCodeKeyK pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A | DM_BTN_B);

    // Disconnect keyboard2 (neither controller nor keyboard remains): controls return and gear moves off face Y.
    [self setHarnessKeyboard:nil notification:GCKeyboardDidDisconnectNotification object:keyboard2];
    [pad layoutIfNeeded];
    XCTAssertFalse(controls.hidden);
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    XCTAssertTrue(CGPointEqualToPoint(menu.center, start), @"Menu gear returns to default position when virtual controls reappear");
}

- (void)testPhysicalKeyboardGuardsFocusTextEditingMenuAlertAndControllerPrompt {
    DuoFakeKeyboard *keyboard = [DuoFakeKeyboard new];
    [self setHarnessKeyboard:keyboard notification:nil object:nil];
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self attachedPadForBounds:bounds layout:layout];
    UIViewController *root = [self harnessRootViewController];
    UIWindow *window = root.view.window;
    XCTAssertTrue(window && front_metal_layer());

    // In-game menu open releases and blocks keyboard input.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [pad menuOpen:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    [keyboard.keyboardInput setKey:GCKeyCodeKeyK pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Keys are blocked while the in-game menu is open");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyK pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    [pad menuOpen:NO];

    // Overlapping text fields (Begin A -> Begin B -> End A) keep keyboard blocked until End B.
    UITextField *fieldA = [UITextField new], *fieldB = [UITextField new];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:YES];
    XCTAssertEqual(duo_harness_input().ly, DM_STICK_MAX);
    [[NSNotificationCenter defaultCenter] postNotificationName:UITextFieldTextDidBeginEditingNotification object:fieldA];
    XCTAssertEqual(duo_harness_input().ly, 0);
    [[NSNotificationCenter defaultCenter] postNotificationName:UITextFieldTextDidBeginEditingNotification object:fieldB];
    [[NSNotificationCenter defaultCenter] postNotificationName:UITextFieldTextDidEndEditingNotification object:fieldA];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Ending an earlier text field must not unblock while another is still editing");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    [[NSNotificationCenter defaultCenter] postNotificationName:UITextFieldTextDidEndEditingNotification object:fieldB];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);

    // Resign key window, inactive, and reset release held keyboard state.
    [[NSNotificationCenter defaultCenter] postNotificationName:UIWindowDidResignKeyNotification object:window];
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    dm_gamepad_inactive();
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    dm_gamepad_reset();
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    [self flushMainQueue];

    // Modal presentedViewController blocks keyboard input until dismissed.
    UIViewController *modal = [UIViewController new];
    XCTestExpectation *presented = [self expectationWithDescription:@"modal presented"];
    [root presentViewController:modal animated:NO completion:^{ [presented fulfill]; }];
    [self waitForExpectations:@[presented] timeout:5];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Keys are blocked while a modal view controller is presented");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    XCTestExpectation *dismissed = [self expectationWithDescription:@"modal dismissed"];
    [root dismissViewControllerAnimated:NO completion:^{ [dismissed fulfill]; }];
    [self waitForExpectations:@[dismissed] timeout:5];

    // Controller applet prompt releases held keyboard keys, blocks game input, and lets Escape cancel.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:YES];
    XCTAssertEqual(duo_harness_input().ly, DM_STICK_MAX);
    NSUInteger originalSubviews = window.subviews.count;
    XCTestExpectation *closed = [self expectationWithDescription:@"controller prompt closed by keyboard"];
    __block int promptResult = -1;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        promptResult = front_ctrl_support(2, 2);
        [closed fulfill];
    });
    NSPredicate *shown = [NSPredicate predicateWithBlock:^BOOL(UIWindow *candidate, NSDictionary *bindings) {
        (void)bindings; return candidate.subviews.count > originalSubviews;
    }];
    XCTNSPredicateExpectation *open = [[XCTNSPredicateExpectation alloc] initWithPredicate:shown object:window];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[open] timeout:5], XCTWaiterResultCompleted);
    XCTAssertEqual(duo_harness_input().ly, 0, @"Opening the controller prompt releases held keyboard keys");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Keys do not reach the game while the controller prompt is open");
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeEscape pressed:YES];
    [self waitForExpectations:@[closed] timeout:5];
    XCTAssertEqual(promptResult, 0, @"Escape cancels the controller prompt");
    [keyboard.keyboardInput setKey:GCKeyCodeEscape pressed:NO];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyW pressed:NO];

    // Controller applet prompt lets Return confirm when minimum players are met, without leaking DM_BTN_PLUS.
    XCTestExpectation *confirmed = [self expectationWithDescription:@"controller prompt confirmed by Return"];
    __block int confirmResult = -1;
    GCController *waitingPad = [GCController controllerWithExtendedGamepad];
    const char *savedJoin = getenv("DM_PAD_PRESS_TO_JOIN");
    NSString *savedJoinCopy = savedJoin ? @(savedJoin) : nil;
    setenv("DM_PAD_PRESS_TO_JOIN", "1", 1);
    UIView *promptPad = [self attachedPadForBounds:bounds layout:layout];
    (void)promptPad;
    if (savedJoinCopy) setenv("DM_PAD_PRESS_TO_JOIN", savedJoinCopy.UTF8String, 1);
    else unsetenv("DM_PAD_PRESS_TO_JOIN");
    [self setHarnessControllers:@[waitingPad] notification:GCControllerDidConnectNotification];
    [self flushMainQueue];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        confirmResult = front_ctrl_support(1, 2);
        [confirmed fulfill];
    });
    XCTNSPredicateExpectation *openConfirm = [[XCTNSPredicateExpectation alloc] initWithPredicate:shown object:window];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[openConfirm] timeout:5], XCTWaiterResultCompleted);
    [keyboard.keyboardInput setKey:GCKeyCodeReturnOrEnter pressed:YES];
    [self waitForExpectations:@[confirmed] timeout:5];
    XCTAssertEqual(confirmResult, 1, @"Return confirms the controller prompt when minimum players are met");
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Confirming Return must not leak Plus into the game");
    [keyboard.keyboardInput setKey:GCKeyCodeReturnOrEnter pressed:NO];
    [self setHarnessControllers:@[] notification:GCControllerDidDisconnectNotification];
    [self flushMainQueue];

    // Keyboard input works again once prompt is closed, and detaching the pad blocks input.
    [keyboard.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [promptPad removeFromSuperview];
    [keyboard.keyboardInput setKey:GCKeyCodeKeyK pressed:YES];
    XCTAssertEqual(duo_harness_input().buttons, 0u, @"Detached pad releases and blocks keyboard input");
}

- (void)testSwapFaceButtonsSwapsPositionsHitsAndPersists {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGPoint a0 = [self controlCenterNamed:@"A" inPad:pad], b0 = [self controlCenterNamed:@"B" inPad:pad];
    CGPoint x0 = [self controlCenterNamed:@"X" inPad:pad], y0 = [self controlCenterNamed:@"Y" inPad:pad];

    XCTAssertFalse(dm_pad_swap_face());
    XCTAssertFalse(dm_pad_custom_changed());
    dm_pad_swap_face_set(true);
    [pad layoutIfNeeded];
    XCTAssertTrue(dm_pad_swap_face());
    XCTAssertTrue(dm_pad_custom_changed());
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"A" inPad:pad].x, b0.x, 0.5);
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"A" inPad:pad].y, b0.y, 0.5);
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"B" inPad:pad].x, a0.x, 0.5);
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"B" inPad:pad].y, a0.y, 0.5);
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"X" inPad:pad].x, y0.x, 0.5);
    XCTAssertEqualWithAccuracy([self controlCenterNamed:@"Y" inPad:pad].y, x0.y, 0.5);

    // Touching the swapped A (bottom) sends A, and sliding to swapped B (right) switches cleanly to B.
    DuoFakeTouch *t = [self touchAt:b0 time:1];
    [self beginTouches:@[t] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [self moveTouch:t to:a0 onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_B);
    [self endTouches:@[t] onPad:pad cancelled:NO];

    // Reloading a new pad preserves the swapped state (and separated multi-button slide still works swapped); toggling off removes the saved key.
    CGRect portrait = CGRectMake(0, 0, 390, 844);
    UIView *reloaded = [self padForLayout:[self separatedLayout:portrait] bounds:portrait];
    XCTAssertTrue(dm_pad_swap_face());
    CGPoint sa = [self controlCenterNamed:@"A" inPad:reloaded], sb = [self controlCenterNamed:@"B" inPad:reloaded];
    XCTAssertGreaterThan(sa.y, sb.y, @"Swapped A stays below B after reload");
    DuoFakeTouch *st = [self touchAt:sa time:2];
    [self beginTouches:@[st] onPad:reloaded];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A);
    [self moveTouch:st to:CGPointMake((sa.x + sb.x) / 2, (sa.y + sb.y) / 2) onPad:reloaded];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_A | DM_BTN_B);
    [self endTouches:@[st] onPad:reloaded cancelled:NO];
    dm_pad_swap_face_set(false);
    XCTAssertNil([NSUserDefaults.standardUserDefaults objectForKey:@"DmPadSwapFace"]);
    XCTAssertFalse(dm_pad_custom_changed());
}

- (void)testToggleLeftStickDpadRightStickAndL3R3AndSoloDpadSize {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self padForLayout:layout bounds:bounds];
    CGRect stickRing = [self largestShapePathBoundsInLayer:pad.layer];
    CGPoint stickCenter = CGPointMake(CGRectGetMidX(stickRing), CGRectGetMidY(stickRing));
    CGRect pairedDpad = [self dpadBoundsInPad:pad];

    // Unified layout starts with left stick, D-pad, right stick, and L3/R3 all on.
    XCTAssertTrue(dm_pad_control_shown(0) && dm_pad_control_shown(1) && dm_pad_control_shown(2) && dm_pad_control_shown(3));
    XCTAssertLessThan(pairedDpad.size.width, stickRing.size.width * 0.7, @"Paired D-pad starts smaller beside the left stick");

    // Hiding the left stick moves the D-pad into the bottom-left thumb corner, expands it to the left stick's size, and stops stick hits.
    dm_pad_control_set(0, false);
    [pad layoutIfNeeded];
    XCTAssertFalse(dm_pad_control_shown(0));
    CGRect soloDpad = [self dpadBoundsInPad:pad];
    XCTAssertEqualWithAccuracy(CGRectGetMidX(soloDpad), stickCenter.x, 1.0, @"Solo D-pad centers on the left stick position");
    XCTAssertEqualWithAccuracy(CGRectGetMidY(soloDpad), stickCenter.y, 1.0);
    XCTAssertEqualWithAccuracy(soloDpad.size.width, stickRing.size.width, 1.5, @"Solo D-pad matches the left stick's width");
    XCTAssertEqualWithAccuracy(soloDpad.size.height, stickRing.size.height, 1.5, @"Solo D-pad matches the left stick's height");
    DuoFakeTouch *dpadRight = [self touchAt:CGPointMake(stickCenter.x + soloDpad.size.width * 0.35, stickCenter.y) time:1];
    [self beginTouches:@[dpadRight] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_RIGHT, @"D-pad takes the bottom-left corner when left stick is hidden");
    XCTAssertEqual(duo_harness_input().lx, 0, @"Hidden left stick must not produce stick deflection");
    [self endTouches:@[dpadRight] onPad:pad cancelled:NO];

    // Hiding the D-pad too leaves the corner free so touches pass to the game touch screen.
    dm_pad_control_set(1, false);
    [pad layoutIfNeeded];
    DuoFakeTouch *cornerTouch = [self touchAt:stickCenter time:2];
    [self beginTouches:@[cornerTouch] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons, 0u);
    XCTAssertEqual(duo_harness_input().touch_count, 1, @"Hidden left controls pass touches through to the game");
    [self endTouches:@[cornerTouch] onPad:pad cancelled:NO];

    // Movable gear can now be dropped over the hidden left stick's area, then snaps back when left stick returns.
    UIButton *menu = [self menuButtonInPad:pad];
    CGPoint defaultMenu = menu.center;
    DuoMenuPan *pan = [DuoMenuPan new];
    pan.phase = UIGestureRecognizerStateBegan; pan.delta = CGPointZero;
    [pad dragMenu:pan];
    pan.phase = UIGestureRecognizerStateChanged; pan.delta = CGPointMake(stickCenter.x - defaultMenu.x, stickCenter.y - defaultMenu.y);
    [pad dragMenu:pan];
    pan.phase = UIGestureRecognizerStateEnded; pan.delta = CGPointZero;
    [pad dragMenu:pan];
    XCTAssertEqualWithAccuracy(menu.center.x, stickCenter.x, 1.0, @"Gear can sit where the hidden left stick used to be");
    dm_pad_control_set(0, true);
    dm_pad_control_set(1, true);
    [pad layoutIfNeeded];
    XCTAssertEqualWithAccuracy(menu.center.x, defaultMenu.x, 1.0, @"Showing left stick again falls the overlapping gear back to default");
    XCTAssertEqualWithAccuracy([self dpadBoundsInPad:pad].size.width, pairedDpad.size.width, 1.0, @"D-pad shrinks back when left stick returns");

    // Disabling right stick lets right-third swipes reach the game touch screen instead of rx/ry.
    CGPoint rightSwipe = CGPointMake(bounds.size.width * 0.75, bounds.size.height * 0.45);
    DuoFakeTouch *rs = [self touchAt:rightSwipe time:3];
    [self beginTouches:@[rs] onPad:pad];
    [self moveTouch:rs to:CGPointMake(rightSwipe.x + 40, rightSwipe.y) onPad:pad];
    XCTAssertGreaterThan(duo_harness_input().rx, 0);
    [self endTouches:@[rs] onPad:pad cancelled:NO];

    dm_pad_control_set(2, false);
    [pad layoutIfNeeded];
    DuoFakeTouch *gameRight = [self touchAt:rightSwipe time:4];
    [self beginTouches:@[gameRight] onPad:pad];
    [self moveTouch:gameRight to:CGPointMake(rightSwipe.x + 40, rightSwipe.y) onPad:pad];
    XCTAssertEqual(duo_harness_input().rx, 0, @"Disabled right stick must not claim right-third swipes");
    XCTAssertEqual(duo_harness_input().touch_count, 1);
    [self endTouches:@[gameRight] onPad:pad cancelled:NO];

    // Toggling L3 / R3 hides both stick-click buttons and stops them from taking touches.
    CGPoint l3Center = [self controlCenterNamed:@"L3" inPad:pad];
    XCTAssertFalse([self textLayerNamed:@"L3" inLayer:pad.layer].superlayer.hidden);
    XCTAssertFalse([self textLayerNamed:@"R3" inLayer:pad.layer].superlayer.hidden);
    dm_pad_control_set(3, false);
    [pad layoutIfNeeded];
    XCTAssertFalse(dm_pad_control_shown(3));
    XCTAssertTrue([self textLayerNamed:@"L3" inLayer:pad.layer].superlayer.hidden);
    XCTAssertTrue([self textLayerNamed:@"R3" inLayer:pad.layer].superlayer.hidden);
    DuoFakeTouch *l3Touch = [self touchAt:l3Center time:5];
    [self beginTouches:@[l3Touch] onPad:pad];
    XCTAssertEqual(duo_harness_input().buttons & DM_BTN_LS, 0u, @"Hidden L3 must not trigger stick click");
    [self endTouches:@[l3Touch] onPad:pad cancelled:NO];

    // Portrait mode centers the D-pad on the left anchor at left-stick size when left stick is hidden.
    CGRect portrait = CGRectMake(0, 0, 390, 844);
    DmLayout sep = [self portraitControlLayoutForBounds:portrait insets:UIEdgeInsetsMake(59, 0, 34, 0) division:CGRectNull];
    dm_pad_control_set(0, false);
    dm_pad_control_set(1, true);
    UIView *portraitPad = [self padForLayout:sep bounds:portrait];
    CGFloat pu = MIN(MIN(sep.controls.size.height / 430.0, sep.controls.size.width / 700.0), 1.3);
    CGPoint leftAnchor = CGPointMake(CGRectGetMinX(sep.controls) + 0.28 * sep.controls.size.width,
                                     CGRectGetMinY(sep.controls) + 0.58 * sep.controls.size.height);
    CGRect portraitSoloDpad = [self dpadBoundsInPad:portraitPad];
    XCTAssertEqualWithAccuracy(portraitSoloDpad.size.width, 2 * 77 * pu, 1.5, @"Portrait solo D-pad matches left-stick size");
    XCTAssertEqualWithAccuracy(portraitSoloDpad.size.height, 2 * 77 * pu, 1.5);
    DuoFakeTouch *pUp = [self touchAt:CGPointMake(leftAnchor.x, leftAnchor.y - 30 * pu) time:6];
    [self beginTouches:@[pUp] onPad:portraitPad];
    XCTAssertEqual(duo_harness_input().buttons, DM_BTN_UP, @"Portrait D-pad centers on the left thumb anchor when left stick is off");
    [self endTouches:@[pUp] onPad:portraitPad cancelled:NO];
}

- (void)testControlsScaleOpacityAndResetContract {
    CGRect bounds = CGRectMake(0, 0, 844, 390);
    DmLayout layout = dm_layout(bounds, UIEdgeInsetsZero, NO, CGRectNull, DM_PICTURE_16_9);
    UIView *pad = [self attachedPadForBounds:bounds layout:layout];
    CGFloat baseWidth = [self controlPathBoundsNamed:@"A" inPad:pad].size.width;
    CALayer *controlsLayer = pad.layer.sublayers.firstObject;
    CAShapeLayer *keyA = (CAShapeLayer *)[self textLayerNamed:@"A" inLayer:pad.layer].superlayer;
    CGFloat baseAlpha = CGColorGetAlpha(keyA.fillColor);

    dm_pad_scale_set(120);
    [pad layoutIfNeeded];
    XCTAssertEqual(dm_pad_scale(), 120);
    XCTAssertEqualWithAccuracy([self controlPathBoundsNamed:@"A" inPad:pad].size.width, baseWidth * 1.2, 1.0);
    dm_pad_scale_set(80);
    [pad layoutIfNeeded];
    XCTAssertEqualWithAccuracy([self controlPathBoundsNamed:@"A" inPad:pad].size.width, baseWidth * 0.8, 1.0);
    dm_pad_scale_set(999);   // unsupported value is ignored
    XCTAssertEqual(dm_pad_scale(), 80);

    dm_pad_opacity_set(25);
    XCTAssertEqual(dm_pad_opacity(), 25);
    XCTAssertEqualWithAccuracy(controlsLayer.opacity, 1.0f, 0.001f, @"Opacity scales leaf colors without lowering _controls.opacity");
    XCTAssertEqualWithAccuracy(CGColorGetAlpha(keyA.fillColor), baseAlpha * 0.25, 0.01);
    XCTAssertEqualWithAccuracy([self menuButtonInPad:pad].alpha, 1.0, 0.01, @"Controls opacity leaves the menu button's own alpha alone");

    // Offered gating: off in Tap, while a physical controller is connected, or while hidden by keyboard use.
    dm_set_opmode(0);
    XCTAssertTrue(dm_pad_custom_offered());
    dm_pad_tap_set(true);
    XCTAssertFalse(dm_pad_custom_offered(), @"Customization is hidden in Tap mode");
    dm_pad_tap_set(false);
    XCTAssertTrue(dm_pad_custom_offered());
    DuoFakeKeyboard *kbd = [DuoFakeKeyboard new];
    [self setHarnessKeyboard:kbd notification:GCKeyboardDidConnectNotification object:kbd];
    XCTAssertTrue(dm_pad_custom_offered(), @"Customization stays offered while a keyboard is merely attached");
    [kbd.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    [kbd.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    XCTAssertFalse(dm_pad_custom_offered(), @"Customization is hidden after a mapped keyboard key hides virtual controls");
    DuoFakeTouch *wake = [self touchAt:CGPointMake(CGRectGetMidX(layout.game), CGRectGetMidY(layout.game)) time:10];
    [self beginTouches:@[wake] onPad:pad];
    [self endTouches:@[wake] onPad:pad cancelled:NO];
    XCTAssertTrue(dm_pad_custom_offered(), @"Direct touch restores virtual controls and customization");
    [kbd.keyboardInput setKey:GCKeyCodeKeyJ pressed:YES];
    [kbd.keyboardInput setKey:GCKeyCodeKeyJ pressed:NO];
    XCTAssertFalse(dm_pad_custom_offered());
    [self setHarnessKeyboard:nil notification:GCKeyboardDidDisconnectNotification object:kbd];
    XCTAssertTrue(dm_pad_custom_offered(), @"Disconnecting the keyboard restores customization");

    // Reset clears every custom preference back to defaults.
    dm_pad_swap_face_set(true);
    dm_pad_control_set(0, false);
    dm_pad_control_set(3, false);
    XCTAssertTrue(dm_pad_custom_changed());
    dm_pad_custom_reset();
    [pad layoutIfNeeded];
    XCTAssertFalse(dm_pad_custom_changed());
    XCTAssertEqual(dm_pad_scale(), 100);
    XCTAssertEqual(dm_pad_opacity(), 100);
    XCTAssertFalse(dm_pad_swap_face());
    XCTAssertTrue(dm_pad_control_shown(0) && dm_pad_control_shown(3));
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    for (NSString *k in @[@"DmPadSwapFace", @"DmPadShow", @"DmPadScale", @"DmPadOpacity"]) XCTAssertNil([defaults objectForKey:k]);

    // Malformed or legacy UserDefaults values are safely ignored.
    [defaults setObject:@YES forKey:@"DmPadScale"];
    [defaults setObject:@(75.5) forKey:@"DmPadOpacity"];
    [defaults setObject:@[@1, @9, @0, @1] forKey:@"DmPadShow"];
    UIView *clean = [self padForLayout:layout bounds:bounds];
    (void)clean;
    XCTAssertEqual(dm_pad_scale(), 100);
    XCTAssertEqual(dm_pad_opacity(), 100);
    XCTAssertFalse(dm_pad_custom_changed());
    [defaults setObject:@[@0, @1, @0, @2, @1, @0] forKey:@"DmPadShow"];   // legacy 6-entry 2D/3D format
    UIView *legacy = [self padForLayout:layout bounds:bounds];
    (void)legacy;
    XCTAssertTrue(dm_pad_control_shown(0) && dm_pad_control_shown(1) && dm_pad_control_shown(2) && dm_pad_control_shown(3));
    XCTAssertFalse(dm_pad_custom_changed());

    // DM_SAVED_CHOICES=0 ignores saved customizations and leaves them untouched in UserDefaults.
    [defaults setObject:@120 forKey:@"DmPadScale"];
    [defaults setObject:@50 forKey:@"DmPadOpacity"];
    setenv("DM_SAVED_CHOICES", "0", 1);
    UIView *ignored = [self padForLayout:layout bounds:bounds];
    (void)ignored;
    XCTAssertEqual(dm_pad_scale(), 100);
    XCTAssertEqual(dm_pad_opacity(), 100);
    dm_pad_scale_set(80);
    dm_pad_custom_reset();
    unsetenv("DM_SAVED_CHOICES");
    XCTAssertEqualObjects([defaults objectForKey:@"DmPadScale"], @120);
    XCTAssertEqualObjects([defaults objectForKey:@"DmPadOpacity"], @50);
}

static void *duo_invoke_exit_done(void *arg) {
    void (*cb)(void) = (void (*)(void))arg;
    cb();
    return NULL;
}

- (BOOL)waitUntil:(NSTimeInterval)timeout condition:(BOOL (^)(void))cond {
    NSDate *limit = [NSDate dateWithTimeIntervalSinceNow:timeout];
    while (!cond()) {
        if ([limit timeIntervalSinceNow] <= 0) return NO;
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    }
    return YES;
}

- (void)testInGameQuitHonorsExitLockAndTimeout {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    [root.view layoutIfNeeded];
    @try {
        // 1. Unlocked game: front_ios_quit flushes cloud saves and shuts down at once; duplicate calls are ignored.
        duo_harness_quit_reset(0);
        front_ios_quit_reset_for_test(500ull * NSEC_PER_MSEC);
        front_ios_quit();
        front_ios_quit();
        XCTAssertTrue([self waitUntil:2.0 condition:^BOOL { return duo_harness_shutdown_count() == 1; }]);
        XCTAssertEqual(duo_harness_exit_request_count(), 1);
        XCTAssertEqual(duo_harness_save_sync_flush_count(), 1);
        XCTAssertEqual(duo_harness_shutdown_after_flush(), 1);
        XCTAssertEqualObjects(@(duo_harness_shutdown_reason()), @"in-game quit");

        // 2. Locked game: shutdown waits until the guest's LeaveExitRequestHandlingSection callback runs,
        // and the fallback timeout never triggers a second shutdown afterwards.
        duo_harness_quit_reset(1);
        front_ios_quit_reset_for_test(200ull * NSEC_PER_MSEC);
        front_ios_quit();
        XCTAssertEqual(duo_harness_exit_request_count(), 1);
        XCTAssertEqual(duo_harness_shutdown_count(), 0);
        void (*done)(void) = duo_harness_exit_done_cb();
        XCTAssertTrue(done != NULL);
        pthread_t th;
        XCTAssertEqual(pthread_create(&th, NULL, duo_invoke_exit_done, (void *)done), 0);
        pthread_detach(th);
        XCTAssertTrue([self waitUntil:2.0 condition:^BOOL { return duo_harness_shutdown_count() == 1; }]);
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.3]];
        XCTAssertEqual(duo_harness_shutdown_count(), 1);
        XCTAssertEqual(duo_harness_save_sync_flush_count(), 1);
        XCTAssertEqual(duo_harness_shutdown_after_flush(), 1);

        // 3. Locked game that never unlocks: timeout forces flush + shutdown once.
        duo_harness_quit_reset(1);
        front_ios_quit_reset_for_test(120ull * NSEC_PER_MSEC);
        front_ios_quit();
        XCTAssertEqual(duo_harness_shutdown_count(), 0);
        XCTAssertTrue([self waitUntil:2.0 condition:^BOOL { return duo_harness_shutdown_count() == 1; }]);
        XCTAssertEqual(duo_harness_save_sync_flush_count(), 1);
        XCTAssertEqual(duo_harness_shutdown_after_flush(), 1);
        XCTAssertEqualObjects(@(duo_harness_shutdown_reason()), @"in-game quit");
    } @finally {
        front_ios_quit_reset_for_test(0);
        duo_harness_quit_reset(0);
    }
}

- (UIAlertController *)topAlertFrom:(UIViewController *)root withTextField:(BOOL)wantField {
    UIViewController *vc = root;
    while (vc.presentedViewController) vc = vc.presentedViewController;
    if (![vc isKindOfClass:UIAlertController.class]) return nil;
    UIAlertController *ac = (UIAlertController *)vc;
    return wantField ? (ac.textFields.count == 1 ? ac : nil) : ac;
}

- (void)confirmKeyboardAlert:(UIAlertController *)box text:(NSString *)text {
    box.textFields.firstObject.text = text;
    void (^ok)(UIAlertAction *) = [box.actions.firstObject valueForKey:@"handler"];   // what a tap on OK runs, after the box is dismissed
    XCTestExpectation *closed = [self expectationWithDescription:@"the box closed"];
    [box.presentingViewController dismissViewControllerAnimated:NO completion:^{ ok(box.actions.firstObject); [closed fulfill]; }];
    [self waitForExpectations:@[closed] timeout:5];
}

// The software keyboard (front_text_input) while another alert is on screen, "Save failed" for one: the box comes up over it and the game gets the text. Presented on the root view
// controller it was refused by UIKit, and the game's thread waited for good
- (void)testSoftwareKeyboardOpensOverAnotherAlert {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    XCTAssertNil(root.presentedViewController);
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Save failed" message:@"The save could not be written." preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
    XCTestExpectation *up = [self expectationWithDescription:@"the other alert is up"];
    [root presentViewController:alert animated:NO completion:^{ [up fulfill]; }];
    [self waitForExpectations:@[up] timeout:5];

    __block int result = -2; __block NSString *typed = nil;
    XCTestExpectation *answered = [[XCTestExpectation alloc] initWithDescription:@"the keyboard's caller got its answer"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        char out[64] = "";
        result = front_text_input("Name", "", "", "Link", 0, 8, out, sizeof out);
        typed = @(out);
        [answered fulfill];
    });
    BOOL shown = [self waitUntil:5.0 condition:^BOOL { UIAlertController *b = [self topAlertFrom:root withTextField:YES]; return b && !b.isBeingPresented; }];
    XCTAssertTrue(shown, @"the keyboard's box is on screen over the other alert");
    XCTAssertEqual(root.presentedViewController, alert, @"the other alert is still there");
    if (shown) {
        UIAlertController *b = [self topAlertFrom:root withTextField:YES];
        XCTAssertEqualObjects(b.textFields.firstObject.text, @"Link");
        [self confirmKeyboardAlert:b text:@"Zelda"];
    }
    XCTAssertEqual([XCTWaiter waitForExpectations:@[answered] timeout:5], XCTWaiterResultCompleted, @"front_text_input returned: the game goes on");
    XCTAssertEqual(result, 1);
    XCTAssertEqualObjects(typed, @"Zelda");
    XCTestExpectation *down = [self expectationWithDescription:@"the other alert closed"];
    [root dismissViewControllerAnimated:NO completion:^{ [down fulfill]; }];
    [self waitForExpectations:@[down] timeout:5];
}

// The software keyboard's minimum length, from the game's side: the argument block as the SDK writes it, the production ShowKeyboard (hle_swkbd.c) and input box (front_ios.m), and
// what the game reads back. Calls `answered` on the main thread with the Result and the text
- (void)askGameKeyboardMin:(int32_t)min max:(int32_t)max initial:(NSString *)initial answered:(void (^)(Result r, NSString *text))answered {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        uint8_t arg[0x580] = {0}, text[0x7d4] = {0}; uint16_t work[0x400] = {0}, *workBuf = work;
        int32_t offset = 0x14, length = (int32_t)initial.length;
        [@"Name" getCharacters:(unichar *)(arg + 0x24) range:NSMakeRange(0, 4)];
        [initial getCharacters:work + offset / 2 range:NSMakeRange(0, initial.length)];
        memcpy(arg + 0x3ac, &max, 4); memcpy(arg + 0x3b0, &min, 4); arg[0x3bd] = 1;   // UTF-8 output
        memcpy(arg + 0x3c0, &offset, 4); memcpy(arg + 0x3c4, &length, 4); memcpy(arg + 0x4d0, &workBuf, sizeof workBuf);
        struct { uint8_t *p; uint64_t n; } out = {text, sizeof text};
        Result r = swkbd_show(&out, arg, front_text_input);
        NSString *got = @((const char *)text);
        dispatch_async(dispatch_get_main_queue(), ^{ answered(r, got); });
    });
}

- (UIAlertController *)waitForKeyboardBox {
    UIViewController *root = [self harnessRootViewController];
    BOOL shown = [self waitUntil:5.0 condition:^BOOL { UIAlertController *b = [self topAlertFrom:root withTextField:YES]; return b && !b.isBeingPresented; }];
    XCTAssertTrue(shown, @"the keyboard's box is on screen");
    UIAlertController *box = shown ? [self topAlertFrom:root withTextField:YES] : nil;
    [box.textFields.firstObject becomeFirstResponder];
    return box;
}

// A tap on one of the box's buttons: a disabled one does nothing, any other closes the box and runs its handler
- (void)tapAction:(NSUInteger)index of:(UIAlertController *)box {
    UIAlertAction *action = box.actions[index];
    if (!action.enabled || !box.presentingViewController) return;
    void (^handler)(UIAlertAction *) = [action valueForKey:@"handler"];
    XCTestExpectation *closed = [self expectationWithDescription:@"the box closed"];
    [box.presentingViewController dismissViewControllerAnimated:NO completion:^{ handler(action); [closed fulfill]; }];
    [self waitForExpectations:@[closed] timeout:5];
}

// ShowKeyboardArg's minimum length: on the Switch OK stays disabled until the text is long enough, so a game never reads a shorter one
- (void)testSoftwareKeyboardKeepsOKDisabledUntilTheTextIsLongEnough {
    __block int answers = 0; __block Result result = 0; __block NSString *text = nil;
    void (^answered)(Result, NSString *) = ^(Result r, NSString *t) { result = r; text = t; answers++; };

    [self askGameKeyboardMin:3 max:8 initial:@"" answered:answered];
    UIAlertController *box = [self waitForKeyboardBox];
    UITextField *field = box.textFields.firstObject;
    UIAlertAction *ok = box.actions.firstObject;
    XCTAssertFalse(ok.enabled, @"nothing typed yet, 3 characters needed");
    [field insertText:@"A"];
    XCTAssertFalse(ok.enabled, @"1 character of 3");
    [self tapAction:0 of:box];
    [self waitUntil:0.5 condition:^BOOL { return answers > 0; }];
    XCTAssertEqual(answers, 0, @"the game asked for at least 3 characters and got '%@' (Result %#x)", text, result);
    if (answers) return;
    [field insertText:@"B"];
    XCTAssertFalse(ok.enabled, @"2 characters of 3");
    [field insertText:@"C"];
    XCTAssertTrue(ok.enabled, @"3 characters of 3");
    [field deleteBackward];
    XCTAssertFalse(ok.enabled, @"back to 2 characters");
    [field setMarkedText:@"\u304B\u306A" selectedRange:NSMakeRange(2, 0)];   // two kana being composed: OK would take them as they are
    XCTAssertEqual(field.text.length, 4);
    XCTAssertTrue(ok.enabled, @"text being composed counts as the game would get it");
    [field setMarkedText:@"" selectedRange:NSMakeRange(0, 0)];
    XCTAssertFalse(ok.enabled, @"the composition was dropped");
    [field insertText:@"D"];
    [self tapAction:0 of:box];
    XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return answers == 1; }]);
    XCTAssertEqual(result, 0);
    XCTAssertEqualObjects(text, @"ABD");
}

// The keyboard's Return key: it asks the field's delegate first, then types the line break, which a text field answers by ending its editing (UIAlertController runs a button for that).
// insertText: alone does not ask the delegate
- (void)pressReturnIn:(UITextField *)field {
    id<UITextFieldDelegate> delegate = field.delegate;
    if ([delegate respondsToSelector:@selector(textFieldShouldReturn:)] && ![delegate textFieldShouldReturn:field]) return;
    [field insertText:@"\n"];
}

// Return in the box's field answers it, as OK does, so it needs the minimum length too: a shorter text neither reaches the game nor closes the box
- (void)testSoftwareKeyboardReturnKeyNeedsTheMinimumLength {
    __block int answers = 0; __block Result result = 0; __block NSString *text = nil;
    [self askGameKeyboardMin:3 max:8 initial:@"" answered:^(Result r, NSString *t) { result = r; text = t; answers++; }];
    UIAlertController *box = [self waitForKeyboardBox];
    UITextField *field = box.textFields.firstObject;
    [field insertText:@"A"];
    [self pressReturnIn:field];
    [self waitUntil:1.5 condition:^BOOL { return answers > 0; }];
    XCTAssertEqual(answers, 0, @"Return with 1 character of 3 answered the game: Result %#x, '%@'", result, text);
    if (answers) return;
    XCTAssertNotNil(box.presentingViewController, @"the box is still up");
    [field insertText:@"BC"];
    [self pressReturnIn:field];
    XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return answers == 1; }], @"Return with 3 characters answers the game");
    if (!answers) [self tapAction:1 of:box];
    XCTAssertEqual(result, 0);
    XCTAssertEqualObjects(text, @"ABC");
}

// The text the game starts from counts, and characters are UTF-16 units, as the SDK and the Mac's box count them
- (void)testSoftwareKeyboardCountsTheInitialTextInUTF16Units {
    struct { int32_t min; NSString *initial; BOOL enabled; } cases[] = {
        {3, @"Li", NO}, {3, @"Lin", YES}, {3, @"Link", YES},
        {2, @"\u540D", NO},             // one unit, three UTF-8 bytes
        {2, @"\U0001F600", YES},        // one character on screen, two units
    };
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        __block int answers = 0; __block Result result = 0; __block NSString *text = nil;
        [self askGameKeyboardMin:cases[i].min max:8 initial:cases[i].initial answered:^(Result r, NSString *t) { result = r; text = t; answers++; }];
        UIAlertController *box = [self waitForKeyboardBox];
        XCTAssertEqualObjects(box.textFields.firstObject.text, cases[i].initial);
        XCTAssertEqual(box.actions.firstObject.enabled, cases[i].enabled, @"'%@', at least %d", cases[i].initial, cases[i].min);
        [self tapAction:cases[i].enabled ? 0 : 1 of:box];
        XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return answers == 1; }]);
        XCTAssertEqual(result, cases[i].enabled ? 0u : 0x29Fu);
        XCTAssertEqualObjects(text, cases[i].enabled ? cases[i].initial : @"");
    }
}

// Cancel works whatever was typed, and a keyboard without a minimum (0, or the inline keyboard's box, which has none) takes an empty text, also right after one with a minimum
- (void)testSoftwareKeyboardCancelAndNoMinimumLength {
    __block int answers = 0; __block Result result = 0; __block NSString *text = nil;
    void (^answered)(Result, NSString *) = ^(Result r, NSString *t) { result = r; text = t; answers++; };
    [self askGameKeyboardMin:3 max:8 initial:@"" answered:answered];
    UIAlertController *box = [self waitForKeyboardBox];
    [box.textFields.firstObject insertText:@"A"];
    XCTAssertTrue(box.actions.lastObject.enabled);
    [self tapAction:1 of:box];
    XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return answers == 1; }]);
    XCTAssertEqual(result, 0x29Fu, @"the SDK's cancelled Result");
    XCTAssertEqualObjects(text, @"");

    __block int inlineResult = -2;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{   // as InlineKeyboard::Calc calls it
        char out[64] = "x";
        int r = front_text_input("", "", "", "", 0, 8, out, sizeof out);
        dispatch_async(dispatch_get_main_queue(), ^{ inlineResult = r; });
    });
    box = [self waitForKeyboardBox];
    XCTAssertTrue(box.actions.firstObject.enabled, @"inline keyboard has no minimum even right after one with a minimum");
    [self tapAction:0 of:box];
    XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return inlineResult != -2; }]);
    XCTAssertEqual(inlineResult, 1);

    [self askGameKeyboardMin:0 max:8 initial:@"" answered:answered];
    box = [self waitForKeyboardBox];
    XCTAssertTrue(box.actions.firstObject.enabled, @"no minimum: an empty text is fine");
    [self tapAction:0 of:box];
    XCTAssertTrue([self waitUntil:5.0 condition:^BOOL { return answers == 2; }]);
    XCTAssertEqual(result, 0);
    XCTAssertEqualObjects(text, @"");
}

// An animated alert ("Save failed") that is mid-presentation or mid-dismissal must neither deadlock nor spuriously cancel the keyboard or error dialog:
// front_ios_present_alert waits for the active transition to finish and presents on the settled top controller.
- (void)testAlertsWaitForPresentationAndDismissalTransitions {
    UIViewController *root = [self harnessRootViewController];
    XCTAssertNotNil(root);
    XCTAssertNil(root.presentedViewController);

    // 1. Mid-presentation: "Save failed" starts an animated presentation, and front_text_input arrives before it finishes.
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Save failed" message:@"Storage is full." preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
    [root presentViewController:alert animated:YES completion:nil];
    XCTAssertTrue(alert.isBeingPresented);

    __block int result = -2; __block NSString *typed = nil;
    XCTestExpectation *answered1 = [[XCTestExpectation alloc] initWithDescription:@"keyboard answered after presentation transition"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        char out[64] = "";
        result = front_text_input("Name", "", "", "Mario", 0, 8, out, sizeof out);
        typed = @(out);
        [answered1 fulfill];
    });
    BOOL shown1 = [self waitUntil:5.0 condition:^BOOL { UIAlertController *b = [self topAlertFrom:root withTextField:YES]; return b && !b.isBeingPresented; }];
    XCTAssertTrue(shown1, @"keyboard waited for the animated alert to settle and opened over it");
    XCTAssertEqual(root.presentedViewController, alert, @"the underlying alert is still presented");
    if (shown1) [self confirmKeyboardAlert:[self topAlertFrom:root withTextField:YES] text:@"Luigi"];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[answered1] timeout:5], XCTWaiterResultCompleted);
    XCTAssertEqual(result, 1);
    XCTAssertEqualObjects(typed, @"Luigi");

    // 2. Mid-dismissal: "Save failed" starts an animated dismissal, and front_text_input arrives while it is closing.
    [root dismissViewControllerAnimated:YES completion:nil];
    XCTAssertTrue(alert.isBeingDismissed);

    result = -2; typed = nil;
    XCTestExpectation *answered2 = [[XCTestExpectation alloc] initWithDescription:@"keyboard answered after dismissal transition"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        char out[64] = "";
        result = front_text_input("Name", "", "", "Peach", 0, 8, out, sizeof out);
        typed = @(out);
        [answered2 fulfill];
    });
    BOOL shown2 = [self waitUntil:5.0 condition:^BOOL { UIAlertController *b = [self topAlertFrom:root withTextField:YES]; return b && !b.isBeingPresented; }];
    XCTAssertTrue(shown2, @"keyboard waited for the dismissal to finish and opened on root");
    UIAlertController *b2 = [self topAlertFrom:root withTextField:YES];
    XCTAssertEqual(root.presentedViewController, b2, @"the dismissed alert is gone and the keyboard sits directly on root");
    if (shown2) [self confirmKeyboardAlert:b2 text:@"Toad"];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[answered2] timeout:5], XCTWaiterResultCompleted);
    XCTAssertEqual(result, 1);
    XCTAssertEqualObjects(typed, @"Toad");

    // 3. Shared path check: front_message also opens cleanly while another alert is dismissing.
    UIAlertController *notice = [UIAlertController alertControllerWithTitle:@"Save failed" message:@"Storage is full." preferredStyle:UIAlertControllerStyleAlert];
    [notice addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
    XCTestExpectation *noticeUp = [self expectationWithDescription:@"notice alert is up"];
    [root presentViewController:notice animated:NO completion:^{ [noticeUp fulfill]; }];
    [self waitForExpectations:@[noticeUp] timeout:5];
    [root dismissViewControllerAnimated:YES completion:nil];
    XCTAssertTrue(notice.isBeingDismissed);

    __block int msgResult = -2;
    XCTestExpectation *msgDone = [[XCTestExpectation alloc] initWithDescription:@"front_message answered after dismissal transition"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        msgResult = front_message("Error 2162-0102", "Update required.");
        [msgDone fulfill];
    });
    BOOL msgShown = [self waitUntil:5.0 condition:^BOOL {
        UIAlertController *m = [self topAlertFrom:root withTextField:NO];
        return m && [m.title isEqualToString:@"Error 2162-0102"] && !m.isBeingPresented;
    }];
    XCTAssertTrue(msgShown, @"front_message waited for the dismissal to finish and opened on root");
    if (msgShown) {
        UIAlertController *m = [self topAlertFrom:root withTextField:NO];
        void (^ok)(UIAlertAction *) = [m.actions.firstObject valueForKey:@"handler"];
        XCTestExpectation *closed = [self expectationWithDescription:@"error dialog closed"];
        [m.presentingViewController dismissViewControllerAnimated:NO completion:^{ ok(m.actions.firstObject); [closed fulfill]; }];
        [self waitForExpectations:@[closed] timeout:5];
    }
    XCTAssertEqual([XCTWaiter waitForExpectations:@[msgDone] timeout:5], XCTWaiterResultCompleted);
    XCTAssertEqual(msgResult, 1);
    if (root.presentedViewController) {
        XCTestExpectation *cleanup = [self expectationWithDescription:@"cleanup presented controller"];
        [root dismissViewControllerAnimated:NO completion:^{ [cleanup fulfill]; }];
        [self waitForExpectations:@[cleanup] timeout:5];
    }
}

@end
