// A physical controller's face buttons, extra buttons and player lights, shared by the Mac front end (front_mac.m) and the iOS gamepad (DmGamepad.m). GameController names most pads' face
// buttons by position, as on an Xbox pad (buttonA bottom, buttonB right, buttonX left, buttonY top), but a Nintendo pad's by their printed labels (buttonA is the right
// button, marked A): a Switch Pro Controller (or a pad that presents itself as one) and Joy-Con (productCategory "Nintendo Switch Joy-Con (L)", "(R)", "(L/R)").
// The Switch's layout is right A, bottom B, top X, left Y, so a Nintendo pad maps name for name and any other pad by position, or name for name too with DM_PAD_LETTERS (dm_input.h). Checked with a Pro Controller on the Mac
// and on iOS (PR #650). Open: a single Joy-Con held sideways is matched too and has not been tried; if GameController keeps its labels there instead of turning them
// with the controller, its face buttons come out a quarter turn off.
#pragma once
#import <GameController/GameController.h>
#include <stdint.h>
#include "dm_input.h"
#include "input_map.h"

static inline int dm_pad_labelled(GCController *c) {
    NSString *k = c.productCategory;
    return [k isEqualToString:@"Switch Pro Controller"] || [k containsString:@"Joy-Con"];
}
// DM_BTN_A / B / X / Y of the pad's pressed face buttons
static inline uint64_t dm_pad_face(GCExtendedGamepad *g) {
    GCControllerButtonInput *a = g.buttonA, *b = g.buttonB, *x = g.buttonX, *y = g.buttonY;
    // by position: right A, bottom B, top X, left Y; with DM_PAD_LETTERS, by the letters GameController names them by, as an Xbox pad's (dm_input.h)
    if (!dm_pad_labelled(g.controller) && !dm_pad_letters()) { GCControllerButtonInput *t = a; a = b; b = t; t = x; x = y; y = t; }
    return (a.isPressed ? DM_BTN_A : 0) | (b.isPressed ? DM_BTN_B : 0) | (x.isPressed ? DM_BTN_X : 0) | (y.isPressed ? DM_BTN_Y : 0);
}
// Extra buttons send their assigned Switch buttons directly. Read the same profile as the ordinary buttons on every change, so a release needs no separate handler or latch.
static inline uint64_t dm_pad_extra_buttons(GCExtendedGamepad *g, const pad_map *map) {
    int first = IM_PAD_PADDLE1;
    while (first < IM_PAD_N && map->to[first] < 0) first++;
    if (first == IM_PAD_N || !g) return 0;   // no profile lookups for the default map

    NSDictionary<NSString *, GCControllerButtonInput *> *b = g.buttons;
    GCControllerButtonInput *left = b[GCInputBackLeftButton(0)], *right = b[GCInputBackRightButton(0)];
#if TARGET_OS_OSX
    if (!left) left = b[GCInputLeftPaddle];
    if (!right) right = b[GCInputRightPaddle];
#endif
    GCControllerButtonInput *click = b[GCInputDualShockTouchpadButton];
    if (!click && [g isKindOfClass:GCDualSenseGamepad.class]) click = ((GCDualSenseGamepad *)g).touchpadButton;
    if (!click && [g isKindOfClass:GCDualShockGamepad.class]) click = ((GCDualShockGamepad *)g).touchpadButton;
    GCControllerButtonInput *extra[] = {
        b[GCInputXboxPaddleOne], b[GCInputXboxPaddleTwo], b[GCInputXboxPaddleThree], b[GCInputXboxPaddleFour],
        left, right, b[GCInputBackLeftButton(1)], b[GCInputBackRightButton(1)], click,
    };
    _Static_assert(sizeof extra / sizeof *extra == IM_PAD_N - IM_PAD_PADDLE1, "GameController sources");
    uint64_t out = 0;
    for (int i = first - IM_PAD_PADDLE1; i < IM_PAD_N - IM_PAD_PADDLE1; i++) {
        GCControllerButtonInput *button = extra[i];
        if (!button.isPressed) continue;
        // An alias of an ordinary button is not an independent input. Among extras, keep the first name (numbered paddles before generic back buttons), even if unbound.
        if (button == g.buttonA || button == g.buttonB || button == g.buttonX || button == g.buttonY ||
            button == g.leftShoulder || button == g.rightShoulder || button == g.leftTrigger || button == g.rightTrigger ||
            button == g.leftThumbstickButton || button == g.rightThumbstickButton || button == g.buttonMenu || button == g.buttonOptions ||
            button == g.dpad.left || button == g.dpad.right || button == g.dpad.up || button == g.dpad.down ||
            button == g.buttonHome || button == b[GCInputButtonShare]) continue;
        int j = 0;
        while (j < i && button != extra[j]) j++;
        if (j == i) out |= pad_map_target(map, IM_PAD_PADDLE1 + i);
    }
    return out;
}
// Player lights (a Switch Pro Controller's LEDs, a DualSense's) for player p (0-based), through GameController's playerIndex. It has only players 1-4, so 5-8 and a free
// controller (p < 0) clear the index; returns whether a light is lit. The last app to set a controller's index wins: one that remaps controllers can set its own over this
static inline int dm_pad_lights(GCController *c, int p) {
    if (!c) return 0;
    int lit = p >= 0 && p < 4;
    c.playerIndex = lit ? (GCControllerPlayerIndex)p : GCControllerPlayerIndexUnset;
    return lit;
}
