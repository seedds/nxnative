// Face buttons, extra inputs and player lights of the shared GameController adapter (pad_apple.h) with fake pads: by position on most pads (by letter with DM_PAD_LETTERS), by label
// on a Nintendo pad; no physical controller is needed.
#import "../pad_apple.h"
#include <assert.h>
#include <stdio.h>

@interface TestButton : NSObject
@property BOOL isPressed;
@end
@implementation TestButton
@end
@interface TestController : NSObject
@property NSString *productCategory;
@property GCControllerPlayerIndex playerIndex;
@end
@implementation TestController
@end
@interface TestPad : NSObject
@property TestController *controller;
@property TestButton *buttonA, *buttonB, *buttonX, *buttonY;
@property TestButton *leftShoulder, *rightShoulder, *leftTrigger, *rightTrigger, *leftThumbstickButton, *rightThumbstickButton, *buttonMenu, *buttonOptions, *buttonHome;
@property GCControllerDirectionPad *dpad;
@property NSDictionary<NSString *, TestButton *> *buttons;
@end
@implementation TestPad
@end

// The Switch buttons of a pad of this category with only the named GameController button pressed
static uint64_t face(NSString *category, char pressed) {
    TestPad *g = [TestPad new]; g.controller = [TestController new]; g.controller.productCategory = category;
    g.buttonA = [TestButton new]; g.buttonB = [TestButton new]; g.buttonX = [TestButton new]; g.buttonY = [TestButton new];
    TestButton *b = pressed == 'A' ? g.buttonA : pressed == 'B' ? g.buttonB : pressed == 'X' ? g.buttonX : g.buttonY;
    b.isPressed = YES;
    return dm_pad_face((GCExtendedGamepad *)(id)g);
}

static void extras(void) {
    TestPad *pad = [TestPad new], *other = [TestPad new];
    GCExtendedGamepad *g = (id)pad, *g2 = (id)other;
    TestButton *paddle = [TestButton new], *back = [TestButton new], *click = [TestButton new];
    pad.buttons = @{GCInputXboxPaddleOne: paddle, GCInputBackRightButton(0): paddle, GCInputBackLeftButton(0): back};
    other.buttons = @{GCInputDualShockTouchpadButton: click};
    paddle.isPressed = back.isPressed = click.isPressed = YES;
    pad_map m; pad_map_default(&m);
    assert(!dm_pad_extra_buttons(g, &m) && !dm_pad_extra_buttons(g2, &m));
    assert(!pad_map_parse(&m, "A=B,BackR=R,Touchpad=Minus"));
    assert(dm_pad_extra_buttons(g, &m) == DM_BTN_R);   // an unassigned numbered paddle does not shadow an assigned BackR alias
    assert(!pad_map_parse(&m, "Paddle1=A,BackL=ZL"));
    assert((pad_map_apply(&m, DM_BTN_A) | dm_pad_extra_buttons(g, &m)) == (DM_BTN_B | DM_BTN_A | DM_BTN_ZL));   // when both are assigned, Paddle1 wins over BackR
    assert(dm_pad_extra_buttons(g2, &m) == DM_BTN_MINUS);
    paddle.isPressed = NO;
    assert(dm_pad_extra_buttons(g, &m) == DM_BTN_ZL);
    click.isPressed = back.isPressed = NO;
    assert(!dm_pad_extra_buttons(g, &m) && !dm_pad_extra_buttons(g2, &m));
    assert(!pad_map_parse(&m, "Paddle1=none,BackL=Y,Touchpad=Plus"));
    back.isPressed = click.isPressed = YES;
    assert(dm_pad_extra_buttons(g, &m) == DM_BTN_Y && dm_pad_extra_buttons(g2, &m) == DM_BTN_PLUS);
    paddle.isPressed = YES;
    assert(dm_pad_extra_buttons(g, &m) == (DM_BTN_Y | DM_BTN_R));   // unbinding Paddle1 lets BackR fire again
    paddle.isPressed = NO;
    assert(!dm_pad_extra_buttons(nil, &m));
    pad.buttonA = back;   // one object shared with a regular button must keep only the regular binding
    assert(!dm_pad_extra_buttons(g, &m) && dm_pad_face(g) == DM_BTN_B);
    pad.buttonA = nil;
    assert(!pad_map_parse(&m, "Paddle1=A,Paddle2=B,Paddle3=X,Paddle4=Y,BackL=LS,BackR=RS,BackL2=L,BackR2=R"));
    // Sparse profiles retain their physical positions; racing-wheel shift paddles (GCInputLeftPaddle / GCInputRightPaddle) are not gamepad back buttons.
    NSArray *keys = @[GCInputXboxPaddleOne, GCInputXboxPaddleTwo, GCInputXboxPaddleThree, GCInputXboxPaddleFour,
                      GCInputBackLeftButton(0), GCInputBackRightButton(0), GCInputBackLeftButton(1), GCInputBackRightButton(1)];
    const uint64_t targets[] = {DM_BTN_A, DM_BTN_B, DM_BTN_X, DM_BTN_Y, DM_BTN_LS, DM_BTN_RS, DM_BTN_L, DM_BTN_R};
    assert(keys.count == sizeof targets / sizeof *targets);
    for (NSUInteger i = 0; i < keys.count; i++) {
        pad.buttons = @{keys[i]: back};
        assert(dm_pad_extra_buttons(g, &m) == targets[i]);
    }
#if TARGET_OS_OSX
    pad.buttons = @{GCInputLeftPaddle: back, GCInputRightPaddle: back};
    assert(!dm_pad_extra_buttons(g, &m));
#endif
    pad.buttonHome = back;
    pad.buttons = @{GCInputBackRightButton(1): back};
    assert(!dm_pad_extra_buttons(g, &m));
    pad.buttonHome = nil;
    pad.buttons = @{GCInputButtonShare: back, GCInputBackRightButton(1): back};
    assert(!dm_pad_extra_buttons(g, &m));
    pad.buttons = @{GCInputXboxPaddleOne: back, GCInputXboxPaddleFour: back, GCInputBackLeftButton(0): back};
    assert(dm_pad_extra_buttons(g, &m) == DM_BTN_A);
    pad.buttons = @{};
    assert(!dm_pad_extra_buttons(g, &m));
}

int main(void) { @autoreleasepool {
    unsetenv("DM_PAD_LETTERS"); dm_pad_letters_reset();
    extras();
    for (NSString *k in @[@"Xbox One", @"DualSense", @"HID"]) {   // by position: buttonA bottom (B), buttonB right (A), buttonX left (Y), buttonY top (X)
        assert(face(k, 'A') == DM_BTN_B); assert(face(k, 'B') == DM_BTN_A); assert(face(k, 'X') == DM_BTN_Y); assert(face(k, 'Y') == DM_BTN_X);
    }
    assert(face(nil, 'B') == DM_BTN_A);   // no category: by position
    for (NSString *k in @[@"Switch Pro Controller", @"Nintendo Switch Joy-Con (L/R)", @"Nintendo Switch Joy-Con (R)"]) {   // by label
        assert(face(k, 'A') == DM_BTN_A); assert(face(k, 'B') == DM_BTN_B); assert(face(k, 'X') == DM_BTN_X); assert(face(k, 'Y') == DM_BTN_Y);
    }
    setenv("DM_PAD_LETTERS", "1", 1); dm_pad_letters_reset();   // by letter: GameController's names, an Xbox pad's; a Nintendo pad's are the Switch's already
    for (NSString *k in @[@"Xbox One", @"DualSense", @"HID", @"Switch Pro Controller", @"Nintendo Switch Joy-Con (L/R)"]) {
        assert(face(k, 'A') == DM_BTN_A); assert(face(k, 'B') == DM_BTN_B); assert(face(k, 'X') == DM_BTN_X); assert(face(k, 'Y') == DM_BTN_Y);
    }
    setenv("DM_PAD_LETTERS", "0", 1); dm_pad_letters_reset();   // 0: back to position; Nintendo stays by label
    assert(face(@"Xbox One", 'A') == DM_BTN_B && face(@"Switch Pro Controller", 'A') == DM_BTN_A);
    unsetenv("DM_PAD_LETTERS"); dm_pad_letters_reset();
    TestPad *g = [TestPad new];   // nothing pressed, buttons nil: none
    assert(dm_pad_face((GCExtendedGamepad *)(id)g) == 0);
    // Player lights: nil is a no-op, players 1-4 light their own, 5-8 and a free controller clear the index
    assert(dm_pad_lights(nil, 0) == 0);
    TestController *c = [TestController new]; GCController *gc = (GCController *)(id)c;
    c.playerIndex = GCControllerPlayerIndexUnset;
    GCControllerPlayerIndex want[4] = {GCControllerPlayerIndex1, GCControllerPlayerIndex2, GCControllerPlayerIndex3, GCControllerPlayerIndex4};
    for (int p = 0; p < 4; p++) { assert(dm_pad_lights(gc, p) == 1); assert(c.playerIndex == want[p]); }
    for (int p = 4; p < 8; p++) { c.playerIndex = GCControllerPlayerIndex2; assert(dm_pad_lights(gc, p) == 0); assert(c.playerIndex == GCControllerPlayerIndexUnset); }
    c.playerIndex = GCControllerPlayerIndex3; assert(dm_pad_lights(gc, -1) == 0); assert(c.playerIndex == GCControllerPlayerIndexUnset);
    printf("t_pad_apple OK\n");
} return 0; }
