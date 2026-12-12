// A physical controller's face buttons and player lights, shared by the Mac front end (front_mac.m) and the iOS gamepad (DmGamepad.m). GameController names most pads' face
// buttons by position, as on an Xbox pad (buttonA bottom, buttonB right, buttonX left, buttonY top), but a Nintendo pad's by their printed labels (buttonA is the right
// button, marked A): a Switch Pro Controller (or a pad that presents itself as one) and Joy-Con (productCategory "Nintendo Switch Joy-Con (L)", "(R)", "(L/R)").
// The Switch's layout is right A, bottom B, top X, left Y, so a Nintendo pad maps name for name and any other pad by position, or name for name too with DM_PAD_LETTERS (dm_input.h). Checked with a Pro Controller on the Mac
// and on iOS (PR #650). Open: a single Joy-Con held sideways is matched too and has not been tried; if GameController keeps its labels there instead of turning them
// with the controller, its face buttons come out a quarter turn off.
#pragma once
#import <GameController/GameController.h>
#include <math.h>
#include <stdint.h>
#include "dm_input.h"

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
// A pad's state as the Switch's: its buttons (DM_BTN_*: the face buttons as dm_pad_face reads them, the triggers past a quarter: some pads rest a little pressed, an Xbox LT
// about 0.06, PR #2504) and its sticks (lx, ly, rx, ry, ±DM_STICK_MAX, y up). The one mapping of a GameController pad: the host's (front_mac.m pad_read) and the settings
// window's press-to-bind and controller test (dm/mac/pad_bridge.m)
static inline uint64_t dm_pad_state(GCExtendedGamepad *g, int32_t st[4]) {
    uint64_t m = dm_pad_face(g);
    #define DM_K(btn, bit) if (btn.isPressed) m |= bit
    DM_K(g.leftShoulder, DM_BTN_L); DM_K(g.rightShoulder, DM_BTN_R);
    if (g.leftTrigger.value > 0.25f) m |= DM_BTN_ZL;
    if (g.rightTrigger.value > 0.25f) m |= DM_BTN_ZR;
    DM_K(g.buttonMenu, DM_BTN_PLUS); DM_K(g.buttonOptions, DM_BTN_MINUS); DM_K(g.leftThumbstickButton, DM_BTN_LS); DM_K(g.rightThumbstickButton, DM_BTN_RS);   // nil on pads without them: not pressed
    DM_K(g.dpad.left, DM_BTN_LEFT); DM_K(g.dpad.up, DM_BTN_UP); DM_K(g.dpad.right, DM_BTN_RIGHT); DM_K(g.dpad.down, DM_BTN_DOWN);
    #undef DM_K
    float v[4] = {g.leftThumbstick.xAxis.value, g.leftThumbstick.yAxis.value, g.rightThumbstick.xAxis.value, g.rightThumbstick.yAxis.value};
    for (int i = 0; i < 4; i++) st[i] = (int32_t)(fmaxf(-1.f, fminf(1.f, v[i])) * DM_STICK_MAX);
    return m;
}
// Player lights (a Switch Pro Controller's LEDs, a DualSense's) for player p (0-based), through GameController's playerIndex. It has only players 1-4, so 5-8 and a free
// controller (p < 0) clear the index; returns whether a light is lit. The last app to set a controller's index wins: one that remaps controllers can set its own over this
static inline int dm_pad_lights(GCController *c, int p) {
    if (!c) return 0;
    int lit = p >= 0 && p < 4;
    c.playerIndex = lit ? (GCControllerPlayerIndex)p : GCControllerPlayerIndexUnset;
    return lit;
}
