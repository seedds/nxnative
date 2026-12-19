// DualShock 3 (pad_ds3.h): the input report's buttons, triggers and sticks, the zeroed report before operational mode, and the output report's lights and rumble
#include <stdio.h>
#include "../pad_ds3.h"

static int checks, fails;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); } } while (0)

int main(void) {
    unsetenv("DM_PAD_LETTERS"); dm_pad_letters_reset();
    CHECK(pad_ds3_is(0x054c, 0x0268) && !pad_ds3_is(0x054c, 0x05c4));

    pad_ds3 g = {0};
    uint8_t r[PAD_DS3_REPORT_LEN] = {0};
    r[0] = PAD_DS3_REPORT;
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 0 && !g.heard);                  // all zero: not operational yet
    r[6] = r[7] = r[8] = r[9] = 0x80;                                          // at rest
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 1 && g.heard && g.buttons == 0);   // the first report counts as a change
    CHECK(!g.s[0] && !g.s[1] && !g.s[2] && !g.s[3]);
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 0);                               // the same again
    CHECK(pad_ds3_decode(&g, r, 10) == 0);                                     // too short
    r[0] = 0x02; CHECK(pad_ds3_decode(&g, r, sizeof r) == 0); r[0] = PAD_DS3_REPORT;   // another report

    // Face buttons by position: Cross bottom B, Circle right A, Triangle top X, Square left Y
    r[3] = 1 << 6; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_B);
    r[3] = 1 << 5; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_A);
    r[3] = 1 << 4; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_X);
    r[3] = 1 << 7; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_Y);
    r[3] = 1 << 2 | 1 << 3; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == (DM_BTN_L | DM_BTN_R));
    r[3] = 0; r[2] = 0xff; pad_ds3_decode(&g, r, sizeof r);
    CHECK(g.buttons == (DM_BTN_MINUS | DM_BTN_LS | DM_BTN_RS | DM_BTN_PLUS | DM_BTN_UP | DM_BTN_RIGHT | DM_BTN_DOWN | DM_BTN_LEFT));
    r[2] = 0; r[4] = 1; CHECK(pad_ds3_decode(&g, r, sizeof r) == 1 && g.ps && g.buttons == 0);   // PS: no Switch button
    r[4] = 0; pad_ds3_decode(&g, r, sizeof r);

    // Triggers: analog past 25%, or the digital bit of a clone with no pressure
    r[18] = 63; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == 0 && g.l2 == 63);
    r[18] = 64; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_ZL);
    r[18] = 0; r[19] = 255; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_ZR && g.r2 == 255);
    r[19] = 0; r[3] = 3; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == (DM_BTN_ZL | DM_BTN_ZR));
    r[3] = 0;

    // Sticks: full left and up is -32767 / +32767 (Switch Y up), full right and down the opposite
    r[6] = 0; r[7] = 0; r[8] = 255; r[9] = 255; pad_ds3_decode(&g, r, sizeof r);
    CHECK(g.s[0] < -32000 && g.s[1] > 32000 && g.s[2] > 32000 && g.s[3] < -32000);
    r[6] = 0x84; r[7] = 0x7c; r[8] = r[9] = 0x80; pad_ds3_decode(&g, r, sizeof r);   // a few counts off rest: inside the dead zone
    CHECK(!g.s[0] && !g.s[1] && !g.s[2] && !g.s[3]);

    // Output: lights of players 1 and 5, all off, and rumble
    uint8_t out[PAD_DS3_OUT_LEN];
    CHECK(pad_ds3_output(out, 0, 0, 0) == PAD_DS3_OUT_LEN && out[0] == 0x01 && out[10] == 0x02 && out[11] == 0xff && out[15] == 0x32 && out[3] == 0 && out[5] == 0);
    pad_ds3_output(out, 4, 0, 0); CHECK(out[10] == 0x12);
    pad_ds3_output(out, -1, 0, 0); CHECK(out[10] == 0);
    pad_ds3_output(out, 1, 1, 200); CHECK(out[10] == 0x04 && out[2] == 0xff && out[3] == 1 && out[4] == 0xff && out[5] == 200);

    printf("%d checks, %d failed\n", checks, fails);
    return fails != 0;
}
