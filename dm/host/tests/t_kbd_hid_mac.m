// Independent physical keyboard helpers (kbd_hid_mac.h): HID usage -> macOS virtual key code and real-keyboard device filter.
#include <assert.h>
#include <stdio.h>
#define LOG(...) ((void)0)
#include "../kbd_hid_mac.h"

int main(void) {
    // Standard gameplay and menu keys
    assert(kbd_hid_usage_to_keycode(0x1A) == 13);   // W
    assert(kbd_hid_usage_to_keycode(0x16) == 1);    // S
    assert(kbd_hid_usage_to_keycode(0x04) == 0);    // A
    assert(kbd_hid_usage_to_keycode(0x07) == 2);    // D
    assert(kbd_hid_usage_to_keycode(0x0D) == 38);   // J (A)
    assert(kbd_hid_usage_to_keycode(0x0E) == 40);   // K (B)
    assert(kbd_hid_usage_to_keycode(0x18) == 32);   // U (X)
    assert(kbd_hid_usage_to_keycode(0x0C) == 34);   // I (Y)
    assert(kbd_hid_usage_to_keycode(0x28) == 36);   // Return
    assert(kbd_hid_usage_to_keycode(0x29) == 53);   // Escape
    assert(kbd_hid_usage_to_keycode(0x2B) == 48);   // Tab
    assert(kbd_hid_usage_to_keycode(0x2C) == 49);   // Space
    assert(kbd_hid_usage_to_keycode(0x2F) == 33);   // [
    assert(kbd_hid_usage_to_keycode(0x30) == 30);   // ]
    assert(kbd_hid_usage_to_keycode(0x4F) == 124);  // Right
    assert(kbd_hid_usage_to_keycode(0x50) == 123);  // Left
    assert(kbd_hid_usage_to_keycode(0x51) == 125);  // Down
    assert(kbd_hid_usage_to_keycode(0x52) == 126);  // Up
    assert(kbd_hid_usage_to_keycode(0xFF) == -1);   // unmapped

    // Real physical keyboard vs virtual / empty auxiliary HID nodes
    assert(kbd_hid_is_real_props(1, 1, 8) == 0);    // reject Virtual transport
    assert(kbd_hid_is_real_props(0, 1, 0) == 1);    // accept UsagePage 7 input elements
    assert(kbd_hid_is_real_props(0, 0, 0) == 0);    // reject empty auxiliary node
    assert(kbd_hid_is_real_props(0, 0, 8) == 1);    // accept report-size fallback

    // Join policy: Confirm (A) outside the prompt; any mapped key while the prompt is open
    assert(kbd_hid_should_join(0, DM_BTN_A, 0) == 0);
    assert(kbd_hid_should_join(1, DM_BTN_B, 0) == 0);
    assert(kbd_hid_should_join(1, DM_BTN_A, 0) == 1);
    assert(kbd_hid_should_join(1, 0, 1) == 1);
    assert(kbd_hid_should_join(0, 0, 1) == 0);
    printf("t_kbd_hid_mac: ok\n");
    return 0;
}
