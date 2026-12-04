// Radial stick deadzone (stick_deadzone.h) and decoder-boundary integration across raw HID, GIP, XUSB, Switch 1 Pro/Joy-Con,
// and Switch 2 controllers: verifies parsing, radial rescaling, monotonicity, explicit 0% off, replacement (no double deadzoning),
// and Joy-Con per-device stick coverage.
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../stick_deadzone.h"
#include "../pad_hid.h"
#include "../pad_gip.h"
#include "../pad_xusb.h"
#include "../pad_pro.h"
#include "../pad_jc1.h"
#include "../switch2_proto.h"

static void set_dz_env(const char *l, const char *r) {
    if (l) setenv("DM_STICK_DEADZONE_L", l, 1); else unsetenv("DM_STICK_DEADZONE_L");
    if (r) setenv("DM_STICK_DEADZONE_R", r, 1); else unsetenv("DM_STICK_DEADZONE_R");
    stick_deadzone_env_reset();
}

static void t_percent(void) {
    assert(stick_deadzone_percent(NULL) == -1 && stick_deadzone_percent("") == -1 && stick_deadzone_percent("default") == -1);
    assert(stick_deadzone_percent("0") == 0 && stick_deadzone_percent("1") == 1 && stick_deadzone_percent("25") == 25 && stick_deadzone_percent("50") == 50);
    assert(stick_deadzone_percent("51") == -1 && stick_deadzone_percent("-3") == -1 && stick_deadzone_percent("+5") == -1);
    assert(stick_deadzone_percent(" 5") == -1 && stick_deadzone_percent("12x") == -1 && stick_deadzone_percent("1.5") == -1);
    assert(stick_deadzone_percent("9999999999999999999999") == -1);
}

static void t_env_and_fallback(void) {
    set_dz_env(NULL, NULL);
    assert(stick_deadzone_env(0) == -1 && stick_deadzone_env(1) == -1);
    assert(fabsf(stick_deadzone_for(0, STICK_DEADZONE_GC_DEFAULT) - 0.10f) < 1e-6f);
    assert(fabsf(stick_deadzone_for(1, PAD_HID_DEAD) - 0.12f) < 1e-6f);

    set_dz_env("default", "0");
    assert(stick_deadzone_env(0) == -1 && stick_deadzone_env(1) == 0);
    assert(fabsf(stick_deadzone_for(0, STICK_DEADZONE_GC_DEFAULT) - 0.10f) < 1e-6f);
    assert(stick_deadzone_for(1, PAD_HID_DEAD) == 0.f);

    set_dz_env("20", "35");
    assert(fabsf(stick_deadzone_for(0, PAD_HID_DEAD) - 0.20f) < 1e-6f);
    assert(fabsf(stick_deadzone_for(1, STICK_DEADZONE_GC_DEFAULT) - 0.35f) < 1e-6f);
    set_dz_env(NULL, NULL);
}

static void t_math(void) {
    int32_t x = 0, y = 0;
    // 0% deadzone: passes small inputs through unchanged and clamps out-of-range inputs
    stick_deadzone_stick_f(0.05f, -0.08f, 0.f, &x, &y);
    assert(abs(x - (int32_t)lrintf(0.05f * DM_STICK_MAX)) <= 1);
    assert(abs(y + (int32_t)lrintf(0.08f * DM_STICK_MAX)) <= 1);
    stick_deadzone_stick_f(1.5f, -1.5f, 0.f, &x, &y);
    assert(x == DM_STICK_MAX && y == -DM_STICK_MAX);

    // Inside deadzone reads centered
    stick_deadzone_stick_f(0.10f, 0.10f, 0.20f, &x, &y);   // radius ~0.141 inside 0.20
    assert(x == 0 && y == 0);

    // Outside deadzone rescales smoothly and preserves diagonal angle
    stick_deadzone_stick_f(0.50f, 0.f, 0.20f, &x, &y);     // (0.5 - 0.2) / 0.8 = 0.375
    assert(abs(x - (int32_t)lrintf(0.375f * DM_STICK_MAX)) <= 1 && y == 0);
    stick_deadzone_stick_f(0.60f, 0.60f, 0.20f, &x, &y);
    assert(x == y && x > 0);

    // Full travel and square corners stay full
    stick_deadzone_stick_f(1.f, 0.f, 0.50f, &x, &y);
    assert(x == DM_STICK_MAX && y == 0);
    stick_deadzone_stick_f(-1.f, 0.f, 0.10f, &x, &y);
    assert(x == -DM_STICK_MAX && y == 0);
    stick_deadzone_stick_f(1.f, -1.f, 0.30f, &x, &y);
    assert(x == DM_STICK_MAX && y == -DM_STICK_MAX);

    // Monotonic output
    int32_t last = -1;
    for (int v = 0; v <= DM_STICK_MAX; v += 97) {
        stick_deadzone_stick_f(v / (float)DM_STICK_MAX, 0.f, 0.35f, &x, &y);
        assert(x >= last && y == 0);
        last = x;
    }
}

static void t_pad_hid_gip_xusb_replace(void) {
    // Raw HID: override replaces PAD_HID_DEAD (0.12), never compounds it
    pad_hid h; int32_t s[4];
    pad_hid_init(&h, NULL, PAD_HID_DEFAULT);
    h.has[PH_X] = h.has[PH_Y] = h.has[PH_Z] = h.has[PH_RZ] = 1;
    set_dz_env("20", "0");
    h.axis[PH_X] = 0.19f; h.axis[PH_Y] = 0.f; h.axis[PH_Z] = 0.05f; h.axis[PH_RZ] = 0.f;
    pad_hid_sticks(&h, s);
    assert(s[0] == 0 && s[1] == 0);                                       // 0.19 inside 20%
    assert(abs(s[2] - (int32_t)lrintf(0.05f * DM_STICK_MAX)) <= 1);       // R=0% passes 0.05 through (no 12% default)
    h.axis[PH_X] = 0.60f;
    pad_hid_sticks(&h, s);
    assert(abs(s[0] - DM_STICK_MAX / 2) <= 1);                            // (0.60 - 0.20) / 0.80 = 0.50 (not compounded with 12%)

    // GIP Xbox One: 0.60 on L with 20% override -> 0.50, small value on R with 0% -> passthrough
    pad_gip g = {0}; uint8_t pkt[18] = {GIP_CMD_INPUT, 0, 0, 14}; uint8_t ack[GIP_PACKET_MAX]; size_t ack_len = 0;
    int16_t lx = (int16_t)lrintf(0.60f * 32767.f), rx = (int16_t)lrintf(0.05f * 32767.f);
    pkt[10] = (uint8_t)(lx & 0xff); pkt[11] = (uint8_t)((lx >> 8) & 0xff);
    pkt[14] = (uint8_t)(rx & 0xff); pkt[15] = (uint8_t)((rx >> 8) & 0xff);
    assert(pad_gip_decode(&g, pkt, sizeof pkt, ack, &ack_len) == 1);
    assert(abs(g.s[0] - DM_STICK_MAX / 2) <= 2);
    assert(abs(g.s[2] - (int32_t)lrintf(0.05f * DM_STICK_MAX)) <= 2);

    // XUSB Xbox 360: same replacement contract
    pad_xusb xu = {0}; uint8_t xpkt[20] = {0x00, 0x14};
    xpkt[6] = (uint8_t)(lx & 0xff); xpkt[7] = (uint8_t)((lx >> 8) & 0xff);
    xpkt[10] = (uint8_t)(rx & 0xff); xpkt[11] = (uint8_t)((rx >> 8) & 0xff);
    assert(pad_xusb_decode(&xu, xpkt, sizeof xpkt) == 1);
    assert(abs(xu.s[0] - DM_STICK_MAX / 2) <= 2);
    assert(abs(xu.s[2] - (int32_t)lrintf(0.05f * DM_STICK_MAX)) <= 2);
    set_dz_env(NULL, NULL);
}

static void pro_report(uint8_t r[49], int lx, int ly, int rx, int ry) {
    memset(r, 0, 49); r[0] = 0x30;
    r[6] = lx & 0xff; r[7] = (lx >> 8 & 0x0f) | (ly & 0x0f) << 4; r[8] = ly >> 4;
    r[9] = rx & 0xff; r[10] = (rx >> 8 & 0x0f) | (ry & 0x0f) << 4; r[11] = ry >> 4;
}

static void t_pad_pro_and_jc1_replace(void) {
    pad_pro s = {0}; uint8_t r[49]; uint64_t m = 0; int32_t st[4] = {0};
    pro_report(r, 2048, 2048, 2048, 2048);
    assert(pad_pro_decode(&s, r, sizeof r, &m, st) == 1);   // establishes rest=2048, reach=1200

    set_dz_env("20", "0");
    pro_report(r, 2048 + 200, 2048, 2048 + 48, 2048);       // L=16.7% inside 20%, R=4% passes through with 0%
    assert(pad_pro_decode(&s, r, sizeof r, &m, st) == 1);
    assert(st[0] == 0 && st[1] == 0);
    assert(abs(st[2] - (int32_t)lrintf((48.f / 1200.f) * DM_STICK_MAX)) <= 1);

    pro_report(r, 2048 + 600, 2048, 2048 + 600, 2048);      // L=50% with 20% -> 37.5%, R=50% with 0% -> 50%
    assert(pad_pro_decode(&s, r, sizeof r, &m, st) == 1);
    assert(abs(st[0] - (int32_t)lrintf(0.375f * DM_STICK_MAX)) <= 1);
    assert(abs(st[2] - (int32_t)lrintf(0.50f * DM_STICK_MAX)) <= 1);

    // Switch 1 Joy-Con per-device path (jc1_joy_stick -> dm_joy_set): right Joy-Con uses DM_STICK_DEADZONE_R
    int32_t jst[2] = {0};
    set_dz_env("0", "30");
    pro_report(r, 2048, 2048, 2048 + 300, 2048);            // R=25% inside 30%
    assert(jc1_joy_stick(&s, r, sizeof r, 1, jst) == 1 && jst[0] == 0 && jst[1] == 0);
    pro_report(r, 2048, 2048, 2048 + 780, 2048);            // R=65% with 30% -> (0.65 - 0.30) / 0.70 = 0.50
    assert(jc1_joy_stick(&s, r, sizeof r, 1, jst) == 1 && abs(jst[0] - DM_STICK_MAX / 2) <= 1);
    set_dz_env(NULL, NULL);
}

static void t_switch2_replace(void) {
    s2_pad_state pad; uint64_t m = 0; int32_t st[4] = {0};
    memset(&pad, 0, sizeof pad);
    pad.pro.have = 1; pad.pro.pid = S2_PID_PRO;
    s2_cal_default(&pad.pro.cal[0]); s2_cal_default(&pad.pro.cal[1]);

    // Pro Controller 2: L=20% replaces S2_DEAD_SHARE (10%), R=0% disables it
    set_dz_env("20", "0");
    pad.pro.r.lx = 2048 + 720; pad.pro.r.ly = 2048;         // 60% -> (0.60 - 0.20) / 0.80 = 0.50
    pad.pro.r.rx = 2048 + 60;  pad.pro.r.ry = 2048;         // 5% -> passthrough
    assert(s2_pad_input(&pad, &m, st) == 1);
    assert(abs(st[0] - DM_STICK_MAX / 2) <= 1 && st[1] == 0);
    assert(abs(st[2] - (int32_t)lrintf(0.05f * DM_STICK_MAX)) <= 1 && st[3] == 0);

    // Joy-Con 2 per-device stick (dm_joy_set) and lone right Joy-Con 2 (FullKey fallback) both use DM_STICK_DEADZONE_R
    memset(&pad, 0, sizeof pad);
    pad.right.have = 1; pad.right.pid = S2_PID_JOYCON_R;
    s2_cal_default(&pad.right.cal[0]);
    set_dz_env("0", "30");
    pad.right.r.rx = 2048 + 300; pad.right.r.ry = 2048;     // 25% inside 30%
    int32_t jst[2] = {0};
    s2_joy_stick(&pad.right, 1, jst);
    assert(jst[0] == 0 && jst[1] == 0);
    assert(s2_pad_input(&pad, &m, st) == 1 && st[0] == 0 && st[1] == 0);

    pad.right.r.rx = 2048 + 780;                            // 65% -> (0.65 - 0.30) / 0.70 = 0.50
    s2_joy_stick(&pad.right, 1, jst);
    assert(abs(jst[0] - DM_STICK_MAX / 2) <= 1 && jst[1] == 0);
    assert(s2_pad_input(&pad, &m, st) == 1 && abs(st[0] - DM_STICK_MAX / 2) <= 1 && st[1] == 0);
    set_dz_env(NULL, NULL);
}

int main(void) {
    t_percent();
    t_env_and_fallback();
    t_math();
    t_pad_hid_gip_xusb_replace();
    t_pad_pro_and_jc1_replace();
    t_switch2_replace();
    puts("t_stick_deadzone: ok");
    return 0;
}
