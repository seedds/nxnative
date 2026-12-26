// Unit tests for dm/host/swkbd_osk.h (controller OSK state machine: EN + SYM + Hiragana + Katakana).
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../swkbd_osk.h"

static void tap(swkbd_osk *o, uint32_t btn, double *t) {
    osk_step(o, btn, *t); *t += 0.02;
    osk_step(o, 0,   *t); *t += 0.02;
}

int main(void) {
    swkbd_osk o;
    double t = 0.0;

    // 1. Open guard + auto-capitalize on empty EN field
    osk_open(&o, "", 0, 10, OSK_IN_A);
    assert(o.phase == OSK_OPEN);
    assert(o.shift == OSK_SHIFT_ONCE);
    assert(o.layout == OSK_LAYOUT_EN_UPPER);
    assert(osk_step(&o, OSK_IN_A, t) == OSK_OPEN);
    assert(strcmp(o.text, "") == 0);
    t += 0.02;
    osk_step(&o, 0, t); t += 0.02;

    // 2. One-shot Shift drops to lowercase after one letter; space re-arms auto-cap
    tap(&o, OSK_IN_A, &t);                    // 'Q'
    assert(strcmp(o.text, "Q") == 0);
    assert(o.shift == OSK_SHIFT_OFF);
    assert(o.layout == OSK_LAYOUT_EN_LOWER);
    tap(&o, OSK_IN_A, &t);                    // 'q'
    assert(strcmp(o.text, "Qq") == 0);
    tap(&o, OSK_IN_X, &t);                    // ' '
    assert(o.shift == OSK_SHIFT_ONCE);
    tap(&o, OSK_IN_A, &t);                    // 'Q'
    assert(strcmp(o.text, "Qq Q") == 0);

    // 3. 3-state Shift: OFF -> ONCE -> LOCK -> OFF
    assert(o.shift == OSK_SHIFT_OFF);
    tap(&o, OSK_IN_Y, &t); assert(o.shift == OSK_SHIFT_ONCE);
    tap(&o, OSK_IN_Y, &t); assert(o.shift == OSK_SHIFT_LOCK);
    tap(&o, OSK_IN_A, &t); assert(o.shift == OSK_SHIFT_LOCK);
    assert(strcmp(o.text, "Qq QQ") == 0);
    tap(&o, OSK_IN_Y, &t); assert(o.shift == OSK_SHIFT_OFF);

    // 4. Movable caret (L / R) + mid-string insert & backspace
    tap(&o, OSK_IN_L, &t);                    // before final 'Q'
    tap(&o, OSK_IN_L, &t);                    // before second-to-last 'Q'
    tap(&o, OSK_IN_A, &t);                    // insert 'q' in the middle
    assert(strcmp(o.text, "Qq qQQ") == 0);
    tap(&o, OSK_IN_B, &t);                    // delete 'q' before caret
    assert(strcmp(o.text, "Qq QQ") == 0);
    tap(&o, OSK_IN_R, &t);
    tap(&o, OSK_IN_R, &t);
    assert(o.caret == (int)strlen(o.text));

    // 5. Hold-B repeat delete
    osk_step(&o, OSK_IN_B, t);                // immediate delete (len 4)
    assert(strlen(o.text) == 4);
    t += 0.10; osk_step(&o, OSK_IN_B, t);     // before delay
    assert(strlen(o.text) == 4);
    t += 0.30; osk_step(&o, OSK_IN_B, t);     // after delay (len 3)
    assert(strlen(o.text) == 3);
    t += 0.08; osk_step(&o, OSK_IN_B, t);     // repeat (len 2)
    assert(strlen(o.text) == 2);
    osk_step(&o, 0, t); t += 0.02;

    // 6. ZL clear + auto-cap re-armed
    tap(&o, OSK_IN_ZL, &t);
    assert(o.text[0] == '\0' && o.caret == 0);
    assert(o.shift == OSK_SHIFT_ONCE);

    // 7. Symbols page toggle (123# -> ABC)
    osk_toggle_sym(&o);
    assert(o.layout == OSK_LAYOUT_SYM);
    osk_toggle_sym(&o);
    assert(o.layout == OSK_LAYOUT_EN_UPPER);

    // 8. Hiragana/Katakana + live osk_can_mod_kana + mid-string dakuten cycling
    tap(&o, OSK_IN_MINUS, &t);
    assert(o.layout == OSK_LAYOUT_HIRA);
    assert(!osk_can_mod_kana(&o));            // empty buffer
    o.row = 0; o.col = 1;                     // か
    tap(&o, OSK_IN_A, &t);
    assert(osk_can_mod_kana(&o));
    o.row = 2; o.col = 9;                     // ん (cannot cycle)
    tap(&o, OSK_IN_A, &t);
    assert(!osk_can_mod_kana(&o));
    tap(&o, OSK_IN_L, &t);                    // caret right after か
    assert(osk_can_mod_kana(&o));
    tap(&o, OSK_IN_Y, &t);                    // か -> が (middle of がん)
    assert(strcmp(o.text, "\xE3\x81\x8C\xE3\x82\x93") == 0);

    // Handakuten cycle in Katakana via +0x60 mapping
    tap(&o, OSK_IN_MINUS, &t);
    assert(o.layout == OSK_LAYOUT_KATA);
    tap(&o, OSK_IN_ZL, &t);
    o.row = 2; o.col = 3;                     // ツ
    tap(&o, OSK_IN_A, &t);
    tap(&o, OSK_IN_Y, &t);
    assert(strcmp(o.text, "\xE3\x83\x85") == 0); // ヅ
    tap(&o, OSK_IN_Y, &t);
    assert(strcmp(o.text, "\xE3\x83\x83") == 0); // ッ
    tap(&o, OSK_IN_Y, &t);
    assert(strcmp(o.text, "\xE3\x83\x84") == 0); // ツ

    // 9. preferred_x column memory across action row
    osk_open(&o, "", 0, 10, 0);
    o.row = 4; o.col = 9;                     // far right ')'
    o.preferred_x = osk_key_center_x(&osk_rows(o.layout)[4], 9);
    osk_move(&o, 1, 0);                       // down to action row -> OK (rightmost)
    assert(o.row == 5 && o.col == 6);
    osk_move(&o, -1, 0);                      // back up -> returns to right side (col 9)
    assert(o.row == 4 && o.col == 9);

    // 10. min_chars / max_chars + OSK_EV_BLOCKED + settle guard
    osk_open(&o, "", 2, 2, 0);
    o.events = OSK_EV_NONE;
    tap(&o, OSK_IN_PLUS, &t);                 // 0 < 2: blocked
    assert(o.phase == OSK_OPEN && (o.events & OSK_EV_BLOCKED));
    tap(&o, OSK_IN_A, &t);
    tap(&o, OSK_IN_A, &t);
    o.events = OSK_EV_NONE;
    tap(&o, OSK_IN_A, &t);                    // clamped at max_chars=2
    assert(osk_utf16_len(o.text) == 2 && (o.events & OSK_EV_BLOCKED));
    assert(osk_step(&o, OSK_IN_PLUS, t) == OSK_SETTLE);
    assert(o.ok == 1);
    t += 0.02; assert(osk_step(&o, OSK_IN_PLUS, t) == OSK_SETTLE);
    t += 0.02; assert(osk_step(&o, 0, t) == OSK_IDLE);

    printf("t_swkbd_osk: ok\n");
    return 0;
}
