// DualShock 3 (pad_ds3.h): input report buttons, triggers (analog threshold + digital fallback without bounce), sticks (including post-operational top-left), zeroed pre-op report, and output report lights/rumble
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
    r[6] = r[7] = r[8] = r[9] = 0x80;                                         // at rest
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 1 && g.heard && g.buttons == 0); // first operational report counts as a change
    CHECK(!g.s[0] && !g.s[1] && !g.s[2] && !g.s[3]);
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 0);                              // identical report
    CHECK(pad_ds3_decode(&g, r, 10) == 0);                                    // too short
    r[0] = 0x02; CHECK(pad_ds3_decode(&g, r, sizeof r) == 0); r[0] = PAD_DS3_REPORT;

    // Face buttons by position: Cross bottom B, Circle right A, Triangle top X, Square left Y
    r[3] = 1 << 6; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_B);
    r[3] = 1 << 5; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_A);
    r[3] = 1 << 4; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_X);
    r[3] = 1 << 7; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_Y);
    // DM_PAD_LETTERS leaves DualShock 3 positions unchanged (it has no letters)
    setenv("DM_PAD_LETTERS", "1", 1); dm_pad_letters_reset();
    r[3] = 1 << 5; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_A);
    unsetenv("DM_PAD_LETTERS"); dm_pad_letters_reset();

    r[3] = 1 << 2 | 1 << 3; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == (DM_BTN_L | DM_BTN_R));
    r[3] = 0; r[2] = 0xff; pad_ds3_decode(&g, r, sizeof r);
    CHECK(g.buttons == (DM_BTN_MINUS | DM_BTN_LS | DM_BTN_RS | DM_BTN_PLUS | DM_BTN_UP | DM_BTN_RIGHT | DM_BTN_DOWN | DM_BTN_LEFT));
    r[2] = 0; r[4] = 1; CHECK(pad_ds3_decode(&g, r, sizeof r) == 1 && g.ps && g.buttons == 0);   // PS: not a Switch button
    r[4] = 0; pad_ds3_decode(&g, r, sizeof r);

    // Clone digital trigger fallback (before any analog pressure has ever been seen)
    r[3] = 3; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == (DM_BTN_ZL | DM_BTN_ZR) && !g.analog_seen);
    r[3] = 0; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == 0);

    // Analog triggers past 25%: once analog pressure is seen, digital bits at pressure 0 do not bounce
    r[18] = 63; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == 0 && g.l2 == 63 && g.analog_seen);
    r[18] = 64; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_ZL);
    r[18] = 0; r[3] = 1; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == 0);                // digital bit alone does not bounce after analog seen
    r[3] = 0; r[19] = 255; pad_ds3_decode(&g, r, sizeof r); CHECK(g.buttons == DM_BTN_ZR && g.r2 == 255);
    r[19] = 0; pad_ds3_decode(&g, r, sizeof r);

    // Sticks: full left and up is -32767 / +32767 (Switch Y up), full right and down the opposite
    r[6] = 0; r[7] = 0; r[8] = 255; r[9] = 255; pad_ds3_decode(&g, r, sizeof r);
    CHECK(g.s[0] < -32000 && g.s[1] > 32000 && g.s[2] > 32000 && g.s[3] < -32000);
    // Once operational (g.heard == 1), holding both sticks full top-left (all zeros in bytes 2..9) must not be dropped
    r[6] = 0; r[7] = 0; r[8] = 0; r[9] = 0;
    CHECK(pad_ds3_decode(&g, r, sizeof r) == 1 && g.s[0] < -32000 && g.s[1] > 32000 && g.s[2] < -32000 && g.s[3] > 32000);
    r[6] = 0x84; r[7] = 0x7c; r[8] = r[9] = 0x80; pad_ds3_decode(&g, r, sizeof r);              // inside dead zone
    CHECK(!g.s[0] && !g.s[1] && !g.s[2] && !g.s[3]);

    // Output: lights of players 1, 5, 8, all off, LED parameter slots 4..1 (bytes 31..35 zero), and rumble
    uint8_t out[PAD_DS3_OUT_LEN];
    CHECK(pad_ds3_output(out, 0, 0, 0) == PAD_DS3_OUT_LEN && out[0] == 0x01 && out[10] == 0x02 && out[11] == 0xff && out[30] == 0x32 && out[31] == 0 && out[3] == 0 && out[5] == 0);
    pad_ds3_output(out, 4, 0, 0); CHECK(out[10] == 0x12);
    pad_ds3_output(out, 7, 0, 0); CHECK(out[10] == 0x1e);
    pad_ds3_output(out, -1, 0, 0); CHECK(out[10] == 0);
    pad_ds3_output(out, 1, 1, 200); CHECK(out[10] == 0x04 && out[2] == 0xff && out[3] == 1 && out[4] == 0xff && out[5] == 200);

    printf("%d checks, %d failed\n", checks, fails);
    return fails != 0;
}
